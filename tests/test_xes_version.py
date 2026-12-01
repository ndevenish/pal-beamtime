"""XES results go stale when xes's version number changes (not its build)."""

import os
import time

from conftest import FakeBackend
from fastapi.testclient import TestClient
from test_xes import run_until_idle, xes_config

from pal.binaries import program_version, version_number
from pal.pipeline import target_state
from pal.scheduler import Scheduler
from pal.watcher import Watcher
from pal.web.api import calibration_copy
from pal.web.app import create_app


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


def test_calibration_made_with_an_older_xes(factory, clock, tmp_path):
    """A calibration never goes stale, but one made with an older xes is
    flagged, and the newer xes may make it again."""
    xes = tmp_path / "xes"
    fake_xes(xes, "0.1.1 (c109080 2026-11-28)")
    xes_config(factory)
    factory.write(xes={**factory.data["xes"], "program": str(xes)})
    factory.add_run(1, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    with TestClient(app) as client:
        job_id = client.post("/api/xes/calibrate", json={"run": 1}).json()["job_id"]
        for _ in range(3):
            engine.scheduler.tick()
        assert engine.db.job(job_id)["state"] == "done"
        # Applied: the copy pal makes when one is applied
        copy = calibration_copy(engine.config, engine.db.job(job_id))
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text("merge_step_ev = 0.25\n")
        # From run 2, so run 1 still starts from the same previous calibration
        calibration = {"1": str(factory.root / "xes156.toml"), "2-": str(copy)}
        factory.write(xes={**factory.data["xes"], "calibration": calibration})
        engine.maybe_reload(force=True)

        def check(older, now):
            assert client.get("/api/status").json()["xes_calibrations_older"] == older
            page = client.get("/api/xes/calibrations").json()
            assert page["xes_version"] == now
            assert page["made_with"] == {str(job_id): "0.1.1"}
            _, row = page["table"]
            assert (row["xes_version"], row["older_xes"]) == ("0.1.1", bool(older))
            detail = client.get(f"/api/xes/calibrations/{job_id}").json()
            assert (detail["xes_version"], detail["older_xes"]) == (
                "0.1.1",
                bool(older),
            )

        check(0, "0.1.1")
        again = client.post("/api/xes/calibrate", json={"run": 1}).json()
        assert again["outcome"] == f"already done (job {job_id})"
        # A rebuild with the same number is the same xes
        fake_xes(xes, "0.1.1 (d000000 2026-12-01)")
        check(0, "0.1.1")

        fake_xes(xes, "0.1.3 (a038831 2026-12-01)")
        check(1, "0.1.3")
        # Never stale, so never on the Stale page...
        assert not client.get("/api/stale").json()["stages"].get("xes_calibrate")
        # ...but the newer xes can make it again
        again = client.post("/api/xes/calibrate", json={"run": 1}).json()
        assert again["job_id"] != job_id and again["outcome"].startswith("queued")
