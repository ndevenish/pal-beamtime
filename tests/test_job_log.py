import json
import threading
import time

import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient

from pal.jobs import LogFollower, log_tail
from pal.web.app import create_app


def test_follower_tails_then_appends(tmp_path):
    log = tmp_path / "job.log"
    follower = LogFollower(tmp_path, lines=2)
    assert follower.poll() == [] and follower.caught_up  # no log yet
    log.write_text("a\nb\nc\n")
    assert follower.poll() == [("reset", "b\nc\n")]
    assert follower.poll() == []
    with log.open("ab") as f:
        f.write("d\né".encode()[:-1])  # stops part way through a character
    assert follower.poll() == [("append", "d\n")]
    assert follower.caught_up  # the partial character is held, not re-read
    with log.open("ab") as f:
        f.write("é".encode()[-1:] + b"\n")
    assert follower.poll() == [("append", "é\n")]
    # Truncated or replaced: start again from the tail
    log.write_text("new\n")
    assert follower.poll() == [("reset", "new\n")]


def test_tail_of_a_large_log(tmp_path):
    (tmp_path / "job.log").write_text("".join(f"line {i}\n" for i in range(200_000)))
    assert log_tail({"workdir": str(tmp_path)}, 2) == "line 199998\nline 199999\n"


@pytest.fixture
def client_and_job(factory, monkeypatch):
    monkeypatch.setattr("pal.web.api.LOG_POLL_SECONDS", 0.05)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    workdir = factory.root / "job1"
    workdir.mkdir()
    job_id = engine.db.create_job(
        stage="integrate",
        target="run:1",
        approach="default-v1",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir=str(workdir),
    )
    with TestClient(app) as client:
        yield client, engine, job_id, workdir / "job.log"


def _events(response) -> list[tuple[str, object]]:
    out = []
    for block in response.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((fields["event"], json.loads(fields["data"])))
    return out


def test_stream_of_a_finished_job(client_and_job):
    client, engine, job_id, log = client_and_job
    log.write_text("done here\n")
    engine.db.update_job(job_id, state="done", exit_code=0)
    assert client.get(f"/api/jobs/{job_id}").json()["state"] == "done"
    response = client.get(f"/api/jobs/{job_id}/log/stream")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert _events(response) == [
        ("reset", "done here\n"),
        ("state", {"state": "done", "exit_code": 0}),
        ("end", None),
    ]
    assert client.get("/api/jobs/999/log/stream").status_code == 404


def test_stream_follows_a_running_job(client_and_job):
    client, engine, job_id, log = client_and_job
    engine.db.update_job(job_id, state="running")
    log.write_text("start\n")

    def job():
        for i in range(3):
            time.sleep(0.1)
            with log.open("a") as f:
                f.write(f"step {i}\n")
        time.sleep(0.1)
        engine.db.update_job(job_id, state="failed", exit_code=2)

    thread = threading.Thread(target=job)
    thread.start()
    events = _events(client.get(f"/api/jobs/{job_id}/log/stream"))
    thread.join()
    assert events[0] == ("reset", "start\n")
    assert events[1] == ("state", {"state": "running", "exit_code": None})
    text = "".join(str(data) for event, data in events if event in ("reset", "append"))
    assert text == "start\nstep 0\nstep 1\nstep 2\n"
    assert ("state", {"state": "failed", "exit_code": 2}) in events
    assert events[-1] == ("end", None)
