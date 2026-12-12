import json

import httpx
import pytest
import yaml
from conftest import Clock
from pydantic import ValidationError

from pal.jobs import SLURM_EXIT_GRACE, SlurmBackend, SlurmError, make_backend
from pal.visits import apply_central, load_visits


class FakeSlurm:
    """A slurmrestd that knows `jobs` (id -> state list) and serves the API
    versions given."""

    def __init__(self, versions=("v0.0.42", "v0.0.43", "v0.0.44")):
        self.versions = versions
        self.jobs: dict[str, list[str]] = {}
        self.requests: list[httpx.Request] = []
        self.next_id = 100
        self.submit_errors: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/openapi/v3":
            return httpx.Response(
                200,
                json={
                    "paths": {
                        **{f"/slurm/{v}/job/submit": {} for v in self.versions},
                        **{f"/slurm/{v}/ping/": {} for v in self.versions},
                        "/slurmdb/v0.0.99/jobs/": {},
                    }
                },
            )
        version = path.split("/")[2]
        assert version in self.versions
        rest = path.split("/", 3)[3]
        if rest == "job/submit":
            if self.submit_errors:
                return httpx.Response(500, json={"errors": self.submit_errors})
            self.next_id += 1
            self.jobs[str(self.next_id)] = ["PENDING"]
            return httpx.Response(200, json={"job_id": self.next_id, "errors": []})
        if rest == "jobs/state/":
            ids = request.url.params["job_id"].split(",")
            if len(ids) > 1 and any(i not in self.jobs for i in ids):
                # What slurmrestd really does
                return httpx.Response(500, text="Unspecified error")
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {"job_id": i, "state": self.jobs[i]}
                        for i in ids
                        if i in self.jobs
                    ],
                    "errors": [],
                },
            )
        if rest.startswith("job/") and request.method == "DELETE":
            self.jobs[rest.split("/")[1]] = ["CANCELLED"]
            return httpx.Response(200, json={"status": [], "errors": []})
        return httpx.Response(404, text="not found")


@pytest.fixture
def fake() -> FakeSlurm:
    return FakeSlurm()


def _with_slurm(factory, tmp_path, **slurm):
    token = tmp_path / "slurm.tkn"
    token.write_text("secret-token\n")
    settings = {
        "url": "https://slurm.example:8443/",
        "user": "pal",
        "token_file": str(token),
        **slurm,
    }
    factory.write(backend={"kind": "slurm", "slurm": settings})
    return factory.load()


def _backend(factory, tmp_path, fake, clock=None, **slurm) -> SlurmBackend:
    config = _with_slurm(factory, tmp_path, **slurm)
    return SlurmBackend(
        config, transport=httpx.MockTransport(fake), clock=clock or Clock()
    )


def test_kind_slurm_needs_its_section(factory):
    factory.write(backend={"kind": "slurm"})
    with pytest.raises(ValidationError, match="backend.slurm"):
        factory.load()


def test_make_backend(factory, tmp_path):
    config = _with_slurm(factory, tmp_path)
    assert isinstance(make_backend(config), SlurmBackend)


def test_api_version_is_the_newest_offered(factory, tmp_path, fake):
    fake.versions = ("v0.0.9", "v0.0.10", "v0.0.44")
    backend = _backend(factory, tmp_path, fake)
    assert backend.api_version() == "v0.0.44"
    backend.api_version()
    assert [r.url.path for r in fake.requests] == ["/openapi/v3"]


def test_api_version_can_be_pinned(factory, tmp_path, fake):
    backend = _backend(factory, tmp_path, fake, api_version="v0.0.43")
    backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    assert [r.url.path for r in fake.requests] == ["/slurm/v0.0.43/job/submit"]


def test_api_version_is_checked(factory, tmp_path):
    with pytest.raises(ValidationError, match="api_version"):
        _with_slurm(factory, tmp_path, api_version="0.0.44")


def test_submit(factory, tmp_path, fake):
    backend = _backend(
        factory,
        tmp_path,
        fake,
        partition="cs05r",
        request_memory={"reduce": "64G"},
        time_limit={"reduce": 600},
        avoid_hosts=["bad-node1"],
        extra={"comment": "pal"},
    )
    workdir = tmp_path / "work dir"
    workdir.mkdir()
    backend_id = backend.submit({"stage": "reduce", "target": "dataset:a b"}, workdir)
    assert backend_id == "101"
    request = fake.requests[-1]
    assert request.headers["X-SLURM-USER-NAME"] == "pal"
    assert request.headers["X-SLURM-USER-TOKEN"] == "secret-token"
    body = json.loads(request.content)
    assert body["script"] == f"#!/bin/bash\nexec '{workdir}/run.sh'\n"
    job = body["job"]
    assert job["name"] == "pal-reduce-a_b"
    assert job["current_working_directory"] == str(workdir)
    assert job["standard_output"] == job["standard_error"] == f"{workdir}/job.log"
    assert job["cpus_per_task"] == 40
    assert job["memory_per_node"] == {"set": True, "number": 65536}
    assert job["time_limit"] == {"set": True, "number": 600}
    assert job["partition"] == "cs05r"
    assert job["excluded_nodes"] == ["bad-node1"]
    assert job["comment"] == "pal"
    # The server's environment isn't passed on
    assert job["environment"] == ["PATH=/usr/local/bin:/usr/bin:/bin"]
    assert json.loads((workdir / "slurm.json").read_text()) == body


def test_default_memory_and_no_time_limit(factory, tmp_path, fake):
    backend = _backend(factory, tmp_path, fake)
    backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    job = json.loads(fake.requests[-1].content)["job"]
    assert job["memory_per_node"] == {"set": True, "number": 20000}
    assert "time_limit" not in job and "partition" not in job


def test_submit_errors_are_raised(factory, tmp_path, fake):
    fake.submit_errors = [
        {
            "description": "Batch job submission failed",
            "error": "No partition specified or system default partition",
        }
    ]
    backend = _backend(factory, tmp_path, fake)
    with pytest.raises(SlurmError, match="failed: No partition specified"):
        backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)


def test_token_is_reread(factory, tmp_path, fake):
    backend = _backend(factory, tmp_path, fake)
    backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    (tmp_path / "slurm.tkn").write_text("renewed\n")
    backend.submit({"stage": "integrate", "target": "run:2"}, tmp_path)
    assert fake.requests[-1].headers["X-SLURM-USER-TOKEN"] == "renewed"
    assert fake.requests[-1].headers["Connection"] == "close"


def _jobs(*ids):
    return [{"id": n, "backend_id": i} for n, i in enumerate(ids, 1)]


def test_poll_states(factory, tmp_path, fake):
    backend = _backend(factory, tmp_path, fake)
    fake.jobs.update(
        {
            "1": ["PENDING"],
            "2": ["RUNNING"],
            "3": ["RUNNING", "COMPLETING"],
            "4": ["SUSPENDED"],
            "5": ["PENDING", "REQUEUE_HOLD"],
            "6": ["CANCELLED"],
        }
    )
    assert backend.poll(_jobs("1", "2", "3", "4", "5", "6")) == {
        1: ("submitted", None),
        2: ("running", None),
        3: ("running", None),
        4: ("running", "Slurm: suspended"),
        5: ("held", "Slurm: REQUEUE_HOLD"),
        6: ("cancelled", None),
    }


def test_poll_forgotten_job_is_lost(factory, tmp_path, fake):
    backend = _backend(factory, tmp_path, fake)
    fake.jobs["1"] = ["RUNNING"]
    # Asking for both fails in slurmrestd; each is then asked for alone
    assert backend.poll(_jobs("1", "2")) == {
        1: ("running", None),
        2: ("lost", "left the Slurm queue without writing an exit code"),
    }


def test_poll_ended_job_waits_for_exit_code(factory, tmp_path, fake):
    clock = Clock()
    backend = _backend(factory, tmp_path, fake, clock=clock)
    fake.jobs["1"] = ["TIMEOUT"]
    state, message = backend.poll(_jobs("1"))[1]
    assert state == "running"
    assert message is not None and "waiting for its exit code" in message
    clock.advance(SLURM_EXIT_GRACE + 1)
    assert backend.poll(_jobs("1"))[1] == (
        "lost",
        "ended in Slurm (TIMEOUT) without writing an exit code",
    )


def test_poll_unreachable_says_nothing(factory, tmp_path):
    def down(request):
        raise httpx.ConnectError("connection refused")

    config = _with_slurm(factory, tmp_path, api_version="v0.0.44")
    backend = SlurmBackend(config, transport=httpx.MockTransport(down))
    assert backend.poll(_jobs("1")) == {}


def test_cancel(factory, tmp_path, fake):
    backend = _backend(factory, tmp_path, fake)
    backend_id = backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    backend.cancel({"backend_id": backend_id})
    assert fake.requests[-1].method == "DELETE"
    assert fake.requests[-1].url.path == f"/slurm/v0.0.44/job/{backend_id}"
    assert backend.poll(_jobs(backend_id))[1] == ("cancelled", None)


def test_reconfigure_changes_url(factory, tmp_path, fake):
    backend = _backend(factory, tmp_path, fake)
    backend.api_version()
    config = _with_slurm(factory, tmp_path, url="https://other.example")
    backend.reconfigure(config)
    backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    assert fake.requests[-1].url.host == "other.example"
    # The version is looked up again on the new server
    assert fake.requests[-2].url.path == "/openapi/v3"


def test_partition_set_centrally(factory, tmp_path, fake):
    # The visits file's backend, partition and all, replaces each visit's;
    # a reload of it reaches the running backend through reconfigure
    (tmp_path / "slurm.tkn").write_text("central-token\n")
    server = tmp_path / "visits.yaml"

    def write(partition):
        settings = {"url": "https://slurm.example", "user": "pal"}
        server.write_text(
            yaml.safe_dump(
                {
                    "visits": [str(factory.path)],
                    "backend": {
                        "kind": "slurm",
                        "slurm": {
                            **settings,
                            "token_file": "slurm.tkn",
                            "partition": partition,
                        },
                    },
                }
            )
        )
        config = factory.load()
        apply_central(config, load_visits(server))
        return config

    config = write("cs05r")
    assert config.backend.slurm is not None
    assert config.backend.slurm.token_file == tmp_path / "slurm.tkn"
    backend = SlurmBackend(config, transport=httpx.MockTransport(fake))
    backend.submit({"stage": "integrate", "target": "run:1"}, tmp_path)
    assert json.loads(fake.requests[-1].content)["job"]["partition"] == "cs05r"
    assert fake.requests[-1].headers["X-SLURM-USER-TOKEN"] == "central-token"
    backend.reconfigure(write("cs04r"))
    backend.submit({"stage": "integrate", "target": "run:2"}, tmp_path)
    assert json.loads(fake.requests[-1].content)["job"]["partition"] == "cs04r"


def test_token_file_relative_to_config(factory, tmp_path):
    factory.write(
        backend={
            "kind": "slurm",
            "slurm": {"url": "https://s", "user": "u", "token_file": "t.tkn"},
        }
    )
    slurm = factory.load().backend.slurm
    assert slurm is not None and slurm.token_file == factory.path.parent / "t.tkn"
