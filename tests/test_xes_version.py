"""XES results go stale when xes's version number changes (not its build)."""

import os
import time

from conftest import FakeBackend
from test_xes import run_until_idle, xes_config

from pal.binaries import program_version, version_number
from pal.pipeline import target_state
from pal.scheduler import Scheduler
from pal.watcher import Watcher


def fake_xes(path, version):
    path.write_text(f'#!/bin/sh\necho "xes {version}"\n')
    path.chmod(0o755)
    past = time.time() - 60  # settled: not being built
    os.utime(path, (past, past))


def setup(factory, db, clock, xes, runs):
    xes_config(factory)
    factory.write(xes={**factory.data["xes"], "program": str(xes)})
    config = factory.load()
    for run in runs:
        factory.add_run(run, jungfrau=True)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(200)
    watcher.scan()
    return config, Scheduler(config, db, FakeBackend())


def test_version_text_and_number(tmp_path):
    xes = tmp_path / "xes"
    fake_xes(xes, "0.1.1 (c109080 2026-11-28)")
    assert program_version(str(xes)) == "xes 0.1.1 (c109080 2026-11-28)"
    assert version_number("xes 0.1.1 (c109080 2026-11-28)") == "0.1.1"
    assert version_number("xes") is None
    assert program_version(str(tmp_path / "missing")) is None
    # Being rebuilt: the version of the build before
    xes.write_text('#!/bin/sh\necho "xes 9.9.9"\n')
    assert program_version(str(xes)) == "xes 0.1.1 (c109080 2026-11-28)"


def test_version_number_makes_stale(factory, db, clock, tmp_path):
    xes = tmp_path / "xes"
    fake_xes(xes, "0.1.0 (a3af100 2026-11-28)")
    config, scheduler = setup(factory, db, clock, xes, [1])
    run_until_idle(scheduler)
    (job,) = db.jobs(stage="xes")
    assert job["inputs"]["xes_version"] == "xes 0.1.0 (a3af100 2026-11-28)"
    assert target_state(config, db, "xes", "run:1").status == "current"

    # A rebuild with the same number changes nothing
    fake_xes(xes, "0.1.0 (b000000 2026-11-29)")
    assert target_state(config, db, "xes", "run:1").status == "current"

    # A new number does
    fake_xes(xes, "0.1.1 (c109080 2026-11-29)")
    state = target_state(config, db, "xes", "run:1")
    assert (state.status, state.detail) == (
        "stale",
        "xes version changed (0.1.0 -> 0.1.1)",
    )


def test_queued_job_goes_with_new_inputs(factory, db, clock, tmp_path):
    xes = tmp_path / "xes"
    fake_xes(xes, "0.1.0")
    config, scheduler = setup(factory, db, clock, xes, [1])
    scheduler.auto_create()
    (queued,) = db.jobs(stage="xes", states=("queued",))
    fake_xes(xes, "0.2.0")  # bumped while it waited
    scheduler.submit_queued()
    job = db.job(queued["id"])
    assert job["state"] == "submitted", job["message"]
    assert job["inputs"]["xes_version"] == "xes 0.2.0"
    assert target_state(config, db, "xes", "run:1").status == "running"
