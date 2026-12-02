import json
import sqlite3
import subprocess
import time

import pytest
from conftest import FakeBackend

from pal.db import STARTED_FILE, Database
from pal.jobs import EXIT_FILE, CondorBackend
from pal.pipeline import dataset_status, reduce_result, target_state
from pal.scheduler import Scheduler
from pal.watcher import Watcher


def setup(factory, db, clock, runs, backend=None, updates=None):
    if updates:
        factory.write(**updates)
    config = factory.load()
    for run in runs:
        factory.add_run(run)
    factory.add_run(max(runs) + 1, writing=True)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    backend = backend or FakeBackend()
    return config, Scheduler(config, db, backend), backend


def run_until_idle(scheduler, limit=10):
    for _ in range(limit):
        result = scheduler.tick()
        if not any(result.values()):
            return
    raise AssertionError("scheduler did not settle")


def test_unconfirmed_runs_are_not_processed(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld"})
    run_until_idle(scheduler)
    assert backend.submitted == []


def test_confirm_refuses_missing_metadata_via_scheduler(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.confirm([1], "test")  # bypassing the UI check: the run still has no sample
    run_until_idle(scheduler)
    assert backend.submitted == []  # never runs with missing metadata


def test_confirmed_run_integrates_once(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    assert [j["target"] for j in backend.submitted] == ["run:1"]
    job = db.jobs(stage="integrate")[0]
    assert job["state"] == "done"
    assert job["stats"]["n_hits"] == 2
    run_until_idle(scheduler)
    assert len(backend.submitted) == 1


def test_reduce_waits_for_every_member(factory, db, clock):
    backend = FakeBackend(fail_targets={"run:2"})
    config, scheduler, backend = setup(factory, db, clock, [1, 2], backend=backend)
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    status = dataset_status(config, db, "cld_a")
    assert not status.complete
    assert "failed" in status.missing[2]
    assert status.failed == ["run:2"]
    assert status.stale == []
    assert db.jobs(stage="reduce") == []

    # Retry run 2 successfully: the dataset completes and reduces by itself
    backend.fail_targets.clear()
    scheduler.request("integrate", status.failed, "test")
    run_until_idle(scheduler)
    reduce_jobs = db.jobs(stage="reduce")
    assert len(reduce_jobs) == 1 and reduce_jobs[0]["state"] == "done"
    assert sorted(reduce_jobs[0]["inputs"]["integrate_jobs"])  # recorded membership
    # ...and dimple runs on its product
    downstream = db.jobs(stage="downstream")
    assert len(downstream) == 1 and downstream[0]["stats"]["r_free"] == 0.2412
    # The finished reduce posted one green notice, linking to its dataset
    (notice,) = db.notifications()
    assert notice["severity"] == "success" and notice["job_id"] == reduce_jobs[0]["id"]
    assert notice["title"] == "Reduce done: cld_a"
    assert "from 2 runs" in notice["text"] and notice["link"] == "/datasets/cld_a"


def test_automatic_reduce_waits_for_pending_matching_run(factory, db, clock):
    _, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    assert db.jobs(stage="reduce") == []  # run 2 is pending

    # Once run 2 is confirmed and integrated, the dataset completes and reduces by itself
    db.confirm([2], "test")
    run_until_idle(scheduler)
    (reduce_job,) = db.jobs(stage="reduce")
    assert reduce_job["state"] == "done"
    assert len(reduce_job["inputs"]["integrate_jobs"]) == 2


def test_automatic_reduce_waits_for_an_active_member_integrate(factory, db, clock):
    _, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1], "test")
    scheduler.tick()  # Submit run 1.
    db.confirm([2], "test")
    scheduler.tick()  # Finish run 1 and submit run 2.
    assert db.jobs(stage="reduce") == []


def test_automatic_reduce_ignores_other_runs_integrating(factory, db, clock):
    _, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1], {"sample": "cld", "tags": ["A"]})
    db.annotate([2], {"sample": "cld"})  # not in cld_a
    db.confirm([1], "test")
    db.confirm([2], "test")
    run_until_idle(scheduler)
    (reduce_job,) = db.jobs(stage="reduce")
    assert reduce_job["state"] == "done"
    assert reduce_job["inputs"]["integrate_jobs"] == [
        j["id"] for j in db.jobs(stage="integrate") if j["target"] == "run:1"
    ]


def test_reduce_now_bypasses_the_wait(factory, db, clock):
    _, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1], "test")
    scheduler.tick()  # Submit run 1.
    db.confirm([2], "test")
    scheduler.tick()  # Finish run 1 and submit run 2.
    assert db.jobs(stage="reduce") == []

    # The user can request the ready dataset while run 2 is still active.
    assert "queued" in scheduler.reduce_now("cld_a", "test")["dataset:cld_a"]
    scheduler.submit_queued()
    assert backend.submitted[-1]["stage"] == "reduce"


def test_reduce_now_on_an_incomplete_dataset(factory, db, clock):
    backend = FakeBackend(fail_targets={"run:2"})
    config, scheduler, backend = setup(factory, db, clock, [1, 2], backend=backend)
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    assert db.jobs(stage="reduce") == []

    # An early reduce over run 1, the only one integrated
    assert "queued" in scheduler.reduce_now("cld_a", "test")["dataset:cld_a"]
    run_until_idle(scheduler)
    (early,) = db.jobs(stage="reduce")
    assert early["state"] == "done", early["message"]
    assert early["inputs"]["partial_of"] == 2
    assert len(early["inputs"]["integrate_jobs"]) == 1
    assert "already done" in scheduler.reduce_now("cld_a", "test")["dataset:cld_a"]
    assert target_state(config, db, "reduce", "dataset:cld_a").status == "unresolvable"

    # Once complete, the full reduce runs by itself
    backend.fail_targets.clear()
    scheduler.request("integrate", ["run:2"], "test")
    run_until_idle(scheduler)
    full = db.jobs(stage="reduce")[0]
    assert full["state"] == "done" and "partial_of" not in full["inputs"]
    assert len(full["inputs"]["integrate_jobs"]) == 2


def test_downstream_runs_for_an_early_reduce(factory, db, clock):
    backend = FakeBackend(fail_targets={"run:2"})
    config, scheduler, backend = setup(factory, db, clock, [1, 2], backend=backend)
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    assert db.jobs(stage="downstream") == []

    # An early reduce over run 1: downstream runs for its product too, even
    # though the dataset is not complete
    assert "queued" in scheduler.reduce_now("cld_a", "test")["dataset:cld_a"]
    run_until_idle(scheduler)
    (early,) = db.jobs(stage="reduce")
    (downstream,) = db.jobs(stage="downstream")
    assert downstream["state"] == "done", downstream["message"]
    assert downstream["target"] == "product:cld_a/all"
    assert downstream["inputs"]["reduce_job"] == early["id"]
    assert downstream["stats"]["r_free"] == 0.2412
    assert (
        target_state(config, db, "downstream", "product:cld_a/all").status == "current"
    )

    # The full reduce supersedes it: a fresh downstream on the full result
    backend.fail_targets.clear()
    scheduler.request("integrate", ["run:2"], "test")
    run_until_idle(scheduler)
    (full,) = [j for j in db.jobs(stage="reduce") if "partial_of" not in j["inputs"]]
    downstreams = db.jobs(stage="downstream")
    assert len(downstreams) == 2
    newest = next(d for d in downstreams if d["inputs"]["reduce_job"] == full["id"])
    assert newest["state"] == "done", newest["message"]
    assert (
        target_state(config, db, "downstream", "product:cld_a/all").status == "current"
    )

    # The dataset changes so the full reduce is out of date, but it is still
    # the newest reduce shown, so it keeps driving downstream
    db.set_mark([1], "bad", "test")
    assert target_state(config, db, "reduce", "dataset:cld_a").status != "current"
    driving = reduce_result(config, db, "cld_a")
    assert driving is not None and driving["id"] == full["id"]


def test_new_member_triggers_rereduce(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2, 3])
    db.annotate([1, 2, 3], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    # Run 3 is pending, so the reduce waits instead of reducing a partial dataset
    assert db.jobs(stage="reduce") == []

    db.confirm([3], "test")
    run_until_idle(scheduler)
    (reduce_job,) = db.jobs(stage="reduce")
    assert reduce_job["state"] == "done"
    assert len(reduce_job["inputs"]["integrate_jobs"]) == 3


def test_series_repeat_products(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld", "tags": ["B"]})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    reduce_job = db.jobs(stage="reduce", target="dataset:cld_split")[0]
    labels = [p["label"] for p in db.products(reduce_job["id"])]
    assert labels == ["all", "odd", "even"]
    script = (__import__("pathlib").Path(reduce_job["workdir"]) / "job.sh").read_text()
    assert "series_repeat=2" in script
    targets = sorted(j["target"] for j in db.jobs(stage="downstream"))
    assert targets == [
        "product:cld_split/all",
        "product:cld_split/even",
        "product:cld_split/odd",
    ]


def test_approach_change_makes_stale_but_never_auto_runs(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    n_before = len(backend.submitted)

    _, approach = config.approach("integrate")
    factory.write(
        approaches={
            "integrate": {
                "current": "v2",
                "available": {
                    "v2": {"script": approach.script, "params": {"extra_args": ["x=1"]}}
                },
            }
        }
    )
    config = factory.load()
    scheduler.config = config
    run_until_idle(scheduler)
    assert len(backend.submitted) == n_before  # nothing automatic

    state = target_state(config, db, "integrate", "run:1")
    assert state.status == "stale" and "approach changed" in state.detail
    assert not dataset_status(config, db, "cld_a").complete

    # A person reprocesses: then reduce and dimple follow automatically
    outcome = scheduler.reprocess_stale("integrate", "test")
    assert all(v.startswith("queued") for v in outcome.values())
    run_until_idle(scheduler)
    assert target_state(config, db, "integrate", "run:1").status == "current"
    assert target_state(config, db, "reduce", "dataset:cld_a").status == "current"
    assert len(db.jobs(stage="reduce")) == 2


def test_metadata_change_needs_reprocess(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    db.annotate([1], {"sample": "ctxm"})
    run_until_idle(scheduler)
    assert len(backend.submitted) == 1
    assert target_state(config, db, "integrate", "run:1").status == "stale"


def test_max_in_flight(factory, db, clock):
    class SlowBackend(FakeBackend):
        def submit(self, job, workdir):
            self.submitted.append(job)
            return "slow"

    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1, 2, 3, 4],
        backend=SlowBackend(),
        updates={"backend": {"kind": "dry-run", "max_in_flight": 2}},
    )
    db.annotate([1, 2, 3, 4], {"sample": "cld"})
    db.confirm([1, 2, 3, 4], "test")
    scheduler.tick()
    scheduler.tick()
    assert len(backend.submitted) == 2
    assert len(db.jobs(states=("queued",))) == 2


def test_job_directory_contents(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    job = db.jobs(stage="integrate")[0]
    from pathlib import Path

    wd = Path(job["workdir"])
    assert (wd / "run.sh").is_file() and (wd / "ssx_results.py").is_file()
    meta = json.loads((wd / "job.json").read_text())
    assert meta["input_hash"] == job["input_hash"]


def test_noop_writes_leave_the_change_counter_alone(db):
    db.upsert_file("/r/1.h5", 1, "rayonix", 10, 1.0, 100.0)
    db.mark_file("/r/1.h5", ready_at=5.0, n_frames=3)
    db.set_run_ready(1, 5.0, 3)
    job = db.create_job(
        stage="integrate",
        target="run:1",
        approach="a",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir="/w",
    )
    db.update_job(job, state="running", message=None)
    before = db.version()
    db.upsert_file("/r/1.h5", 1, "rayonix", 10, 1.0, 200.0)
    db.mark_file("/r/1.h5", ready_at=5.0, n_frames=3)
    db.set_run_ready(1, 5.0, 3)
    db.update_job(job, state="running", message=None)
    db.set_mark([1], None)
    db.unconfirm([1])
    assert db.confirm([], "x") == 0
    db.annotate([1], {"chip": None})
    assert db.version() == before
    db.update_job(job, state="done")
    assert db.version() == before + 1


def test_retry_a_held_job(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    scheduler.auto_create()
    (job,) = db.jobs(stage="integrate")
    db.update_job(job["id"], state="held", message="Permission denied")
    cancelled = []
    backend.cancel = cancelled.append

    outcome = scheduler.retry(job["id"], "me")
    assert outcome.startswith("queued")
    assert [j["id"] for j in cancelled] == [job["id"]]
    old = db.job(job["id"])
    assert old["state"] == "cancelled" and "Permission denied" in old["message"]
    assert old["cleared_by"] == "me"
    assert [j["state"] for j in db.jobs(stage="integrate")].count("queued") == 1
    assert scheduler.retry(job["id"], "me") == "not retried: cancelled"


def test_hold_a_queued_job_keeps_it_back_until_released(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    scheduler.auto_create()
    (job,) = db.jobs(stage="integrate")
    assert job["state"] == "queued"

    scheduler.hold(job["id"], "me")
    held = db.job(job["id"])
    assert held["state"] == "held" and held["held_by"] == "me"
    assert held["held_at"] is not None

    # It is not submitted, and no replacement is made for its target
    run_until_idle(scheduler)
    assert backend.submitted == []
    assert [j["state"] for j in db.jobs(stage="integrate")] == ["held"]

    scheduler.unhold(job["id"], "me")
    run_until_idle(scheduler)
    assert len(backend.submitted) == 1
    assert db.jobs(stage="integrate")[0]["state"] == "done"


def test_hold_a_submitted_job_removes_it_from_the_backend(factory, db, clock):
    class IdleBackend(FakeBackend):
        """Stays in the queue (never runs); a removed one is gone."""

        def __init__(self):
            super().__init__()
            self.removed: list[str] = []
            self._n = 0

        def submit(self, job, workdir):
            self.submitted.append(job)
            self._n += 1
            return f"idle-{job['id']}-{self._n}"

        def poll(self, jobs):
            return {
                j["id"]: (
                    ("lost", "left the queue")
                    if j.get("backend_id") in self.removed
                    else ("submitted", None)
                )
                for j in jobs
            }

        def cancel(self, job):
            self.removed.append(job["backend_id"])

    backend = IdleBackend()
    config, scheduler, backend = setup(factory, db, clock, [1], backend=backend)
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    (job,) = db.jobs(stage="integrate")
    assert job["state"] == "submitted"

    scheduler.hold(job["id"], "me")
    assert backend.removed == [job["backend_id"]]
    held = db.job(job["id"])
    assert held["state"] == "held" and held["held_by"] == "me"

    # The backend no longer knows it; that must not fail or move the job
    scheduler.poll()
    assert db.job(job["id"])["state"] == "held"

    scheduler.unhold(job["id"], "me")
    run_until_idle(scheduler)
    assert len(backend.submitted) == 2
    again = db.job(job["id"])
    assert again["state"] == "submitted"
    assert again["backend_id"] != job["backend_id"] and again["held_by"] is None


def test_cannot_hold_a_running_job(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    scheduler.auto_create()
    (job,) = db.jobs(stage="integrate")
    db.update_job(job["id"], state="running", submitted_at=1.0)

    with pytest.raises(ValueError, match="running"):
        scheduler.hold(job["id"], "me")
    assert db.job(job["id"])["state"] == "running"


def test_hold_a_batch_held_job_releases_it_from_condor(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    scheduler.auto_create()
    (job,) = db.jobs(stage="integrate")
    db.update_job(job["id"], state="held", message="Permission denied")
    cancelled = []
    backend.cancel = cancelled.append

    scheduler.hold(job["id"], "me")
    assert [j["id"] for j in cancelled] == [job["id"]]
    held = db.job(job["id"])
    assert held["state"] == "held" and held["held_by"] == "me"
    # Holding it again is a no-op
    scheduler.hold(job["id"], "me")
    assert [j["id"] for j in cancelled] == [job["id"]]

    scheduler.unhold(job["id"], "me")
    released = db.job(job["id"])
    assert released["state"] == "queued" and released["held_by"] is None
    with pytest.raises(ValueError, match="not held"):
        scheduler.unhold(job["id"], "me")


def test_retry_a_failed_job_clears_it(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    scheduler.auto_create()
    (job,) = db.jobs(stage="integrate")
    db.update_job(job["id"], state="failed", message="boom")

    assert scheduler.retry(job["id"], "me").startswith("queued")
    assert db.job(job["id"])["cleared_by"] == "me"


def test_retry_that_cannot_queue_leaves_the_job(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    scheduler.auto_create()
    (job,) = db.jobs(stage="integrate")
    db.update_job(job["id"], state="failed", message="boom")
    db.annotate([1], {"sample": None})

    assert scheduler.retry(job["id"], "me").startswith("not queued")
    assert db.job(job["id"])["cleared_at"] is None


def test_frozen_runs_keep_their_result_in_reduce(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2, 3])
    db.annotate([1, 2, 3], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    old = {j["target"]: j["id"] for j in db.jobs(stage="integrate")}
    db.set_mark([1], "frozen", "test")
    db.confirm([3], "test")
    db.set_mark([3], "frozen", "test")  # never integrated: left out

    _, approach = config.approach("integrate")
    factory.write(
        approaches={
            "integrate": {
                "current": "v2",
                "available": {
                    "v2": {"script": approach.script, "params": {"extra_args": ["x=1"]}}
                },
            }
        }
    )
    config = factory.load()
    scheduler.config = config
    outcome = scheduler.reprocess_stale("integrate", "test")
    assert list(outcome) == ["run:2"]  # the frozen run isn't stale
    run_until_idle(scheduler)

    status = dataset_status(config, db, "cld_a")
    assert status.members == [1, 2] and status.complete
    assert status.integrate_jobs[1]["id"] == old["run:1"]
    assert status.integrate_jobs[2]["id"] != old["run:2"]
    (latest, *_) = db.jobs(stage="reduce")
    assert sorted(latest["inputs"]["integrate_jobs"]) == sorted(
        [old["run:1"], status.integrate_jobs[2]["id"]]
    )
    assert target_state(config, db, "reduce", "dataset:cld_a").status == "current"


def test_started_at_from_the_scripts_started_file(factory, db, clock):
    class StartingBackend(FakeBackend):
        def submit(self, job, workdir):
            (workdir / STARTED_FILE).write_text("1234.5\n")
            return super().submit(job, workdir)

    config, scheduler, backend = setup(
        factory, db, clock, [1], backend=StartingBackend()
    )
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    # Read in the same poll that sees the job finish
    job = db.jobs(stage="integrate")[0]
    assert job["state"] == "done"
    assert job["started_at"] == 1234.5


def test_started_at_backfilled_for_older_databases(tmp_path):
    workdir = tmp_path / "job"
    workdir.mkdir()
    (workdir / STARTED_FILE).write_text("99\n")
    path = tmp_path / "old.db"
    db = Database(path)
    db.create_job(
        stage="integrate",
        target="run:1",
        approach="a",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir=str(workdir),
    )
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE jobs DROP COLUMN started_at")
    assert Database(path).jobs()[0]["started_at"] == 99.0


def test_finished_condor_job_gets_usage_when_history_arrives(factory, db, monkeypatch):
    config = factory.load()
    scheduler = Scheduler(config, db, backend=CondorBackend(config))
    monkeypatch.setattr("pal.scheduler.CONDOR_HISTORY_INTERVAL", 0)
    workdir = factory.path.parent
    (workdir / EXIT_FILE).write_text("1\n")
    job_id = db.create_job(
        stage="integrate",
        target="run:1",
        approach="a",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir=str(workdir),
    )
    submitted = time.time()
    db.update_job(
        job_id,
        state="running",
        backend="condor",
        backend_id="701.0",
        submitted_at=submitted,
        stats={"keep": "processing results"},
    )
    samples = (
        "slot1@worker\t2048\t4096\t4\t4\t18.5\tundefined\t10\t1\t1\t"
        f"{int(submitted)}\t{int(submitted) + 10}\tundefined\n"
    )
    responses = iter(
        [
            f"701.0\t{int(submitted) - 10000}\t{samples}",
            f"701.0\t{int(submitted)}\t{samples}",
        ]
    )

    def history(args, **kwargs):
        assert args[0] == "condor_history"
        assert "MemoryUsage" in args and "-af:jt" in args
        assert '"701.0"' in args[2]
        return subprocess.CompletedProcess(args, 0, stdout=next(responses), stderr="")

    monkeypatch.setattr(subprocess, "run", history)
    assert scheduler.poll() == 1
    job = db.job(job_id) or {}
    assert job["state"] == "failed"
    assert job["condor_usage"] is None

    assert scheduler.poll() == 0
    job = db.job(job_id) or {}
    assert job["stats"] == {"keep": "processing results"}
    assert job["condor_usage"]["peak_memory_mib"] == 2048
    assert job["condor_usage"]["user_cpu_seconds"] == 18.5
    assert "system_cpu_seconds" not in job["condor_usage"]
    assert job["condor_usage"]["last_host"] == "slot1@worker"
    assert db.jobs()[0]["condor_usage"] == job["condor_usage"]
    version = db.version()
    assert scheduler.poll() == 0
    assert db.version() == version


def test_xes_and_reduce_jobs_go_before_others(factory, db, clock):
    config = factory.load()
    scheduler = Scheduler(config, db, FakeBackend())
    stages = ["integrate", "xes", "downstream", "reduce", "integrate", "xes_reduce"]
    queued = [{"id": i, "stage": s, "target": "x"} for i, s in enumerate(stages)]
    order = [j["stage"] for j in scheduler._queue_order(queued)]
    assert order == [
        "xes",
        "reduce",
        "xes_reduce",
        "integrate",
        "downstream",
        "integrate",
    ]


def test_a_persons_cancel_of_integrate_is_final(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld"})
    db.confirm([1, 2], "test")
    scheduler.auto_create()
    first, second = db.jobs(stage="integrate")
    scheduler.cancel(first["id"], "me")
    db.update_job(second["id"], state="cancelled", message="backend lost it")

    scheduler.auto_create()
    jobs = db.jobs(stage="integrate")
    # The run a person cancelled isn't made again; the other one is
    assert [j["target"] for j in jobs if j["state"] != "cancelled"] == [
        second["target"]
    ]
    assert len(jobs) == 3
