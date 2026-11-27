import json
import threading
import time

import h5py
import pytest
from conftest import FakeBackend

from pal import nexus
from pal.pipeline import nexus_target
from pal.scheduler import MAKING_NXS, Scheduler
from pal.watcher import Watcher


def ready_runs(factory, db, clock, runs, **updates):
    if updates:
        factory.write(**updates)
    config = factory.load()
    for run in runs:
        factory.add_run(run)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    return config


def write_expt(path):
    panel = {
        "fast_axis": [1, 0, 0],
        "slow_axis": [0, -1, 0],
        "origin": [-10, 12, -100],
        "pixel_size": [0.5, 0.5],
        "image_size": [64, 64],
    }
    path.write_text(
        json.dumps(
            {"detector": [{"panels": [panel]}], "beam": [{"direction": [0, 0, 1]}]}
        )
    )
    return path


def test_nxs_made_with_the_best_geometry_known(factory, db, clock):
    expt = write_expt(factory.root / "refined.expt")
    config = ready_runs(
        factory,
        db,
        clock,
        [1, 2],
        geometry={"1": "/missing.expt", "2-": str(expt)},
        nexus={"distance": {"1-": 147.5}},
    )
    # Refined geometry unreadable: the measured distance
    one = nexus_target(config, db, 1)
    assert one.args() == ["--distance=147.5"] and one.source == "nexus.distance"
    # Refined geometry: its distance and beam centre
    two = nexus_target(config, db, 2)
    assert two.source == "refined refined.expt"
    assert two.distance == pytest.approx(100)
    assert two.beam_centre == pytest.approx((20, 24))

    nexus.ensure(two)
    with h5py.File(two.nxs, "r") as f:
        det = f["entry/instrument/detector"]
        assert det["distance"][()] == pytest.approx(100)
        assert det["beam_center_x"][()] == pytest.approx(20)
        assert det["beam_center_y"][()] == pytest.approx(24)


def test_no_corrections_keeps_the_file_header(factory, db, clock):
    config = ready_runs(factory, db, clock, [1], nexus={"distance": {}})
    target = nexus_target(config, db, 1)
    assert target.args() == [] and target.source == "file header"


def test_job_waits_for_its_nxs(factory, db, clock, monkeypatch):
    config = ready_runs(factory, db, clock, [1])
    release = threading.Event()
    write = nexus.write_nexus

    def slow_write(target):
        assert release.wait(10)
        write(target)

    monkeypatch.setattr(nexus, "write_nexus", slow_write)
    backend = FakeBackend()
    scheduler = Scheduler(config, db, backend, nexus="background")
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")

    scheduler.tick()
    (job,) = db.jobs(stage="integrate")
    assert job["state"] == "queued" and job["message"] == MAKING_NXS
    assert backend.submitted == []
    scheduler.tick()  # asked once, not again
    assert backend.submitted == []

    release.set()
    target = nexus_target(config, db, 1)
    deadline = time.time() + 10
    while not target.current() and time.time() < deadline:
        time.sleep(0.05)
    scheduler.tick()
    (job,) = db.jobs(stage="integrate")
    assert [j["target"] for j in backend.submitted] == ["run:1"]
    assert job["state"] != "queued" and job["message"] != MAKING_NXS


def wait_until(condition):
    deadline = time.time() + 10
    while not condition() and time.time() < deadline:
        time.sleep(0.05)
    return condition()


def test_server_makes_the_nxs_once_a_run_is_ready(factory, db, clock):
    config = ready_runs(factory, db, clock, [1, 2])
    db.set_mark([2], "bad", "test")
    scheduler = Scheduler(config, db, FakeBackend(), nexus="background")
    scheduler.tick()
    assert wait_until(nexus_target(config, db, 1).current)
    assert not nexus_target(config, db, 2).current()
    assert db.jobs() == []
    # One-off commands leave it to the job that needs it
    factory.add_run(3)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    Scheduler(config, db, FakeBackend()).tick()
    assert not nexus_target(config, db, 3).current()


def test_failed_nxs_fails_the_job(factory, db, clock, monkeypatch):
    config = ready_runs(factory, db, clock, [1])

    def broken(target):
        raise RuntimeError("bad h5")

    monkeypatch.setattr(nexus, "write_nexus", broken)
    backend = FakeBackend()
    scheduler = Scheduler(config, db, backend)
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    scheduler.tick()
    assert backend.submitted == []
    (job,) = db.jobs(stage="integrate")
    assert job["state"] == "failed" and "bad h5" in job["message"]
