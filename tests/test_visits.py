"""Several visits in one server, and a visit's file watching switched off."""

from conftest import ConfigFactory, FakeBackend
from fastapi.testclient import TestClient

from pal.db import Database
from pal.scheduler import Scheduler, SharedLimit
from pal.watcher import Watcher
from pal.web.app import create_app


def test_unwatched_visit_scans_nothing(factory):
    factory.add_run(1)
    factory.write(server={**factory.data["server"], "watch": False})
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.step()
    assert engine.db.runs() == []
    assert engine.last_scan is None
    with TestClient(app) as client:
        assert client.get("/api/status").json()["watching"] is False

    # Watching again (a config edit, picked up on the next pass) finds it
    factory.write(server={**factory.data["server"], "watch": True})
    engine.maybe_reload(force=True)
    engine._last_scan_pass = None
    engine.step()
    assert [r["run"] for r in engine.db.runs()] == [1]


class SlowBackend(FakeBackend):
    """Jobs stay running: they never write an exit code."""

    def submit(self, job, workdir):
        self.submitted.append(job)
        return "slow"


def visit_factory(tmp_path, name: str) -> ConfigFactory:
    """A visit of its own, in its own directory with its own database."""
    root = tmp_path / name
    root.mkdir()
    f = ConfigFactory(root)
    f.write(visit={**f.data["visit"], "name": name})
    return f


def ready_confirmed(f: ConfigFactory, runs: list[int], clock) -> tuple:
    config = f.load()
    db = Database(config.db_path())
    for run in runs:
        f.add_run(run)
    f.add_run(max(runs) + 1, writing=True)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    db.annotate(runs, {"sample": "cld"})
    db.confirm(runs, "test")
    return config, db


def test_shared_limit_caps_visits_together(tmp_path, clock):
    shared = SharedLimit(3)
    schedulers, backends = [], []
    for name in ("ue_a_SFX", "ue_b_SFX"):
        config, db = ready_confirmed(visit_factory(tmp_path, name), [1, 2, 3], clock)
        backends.append(SlowBackend())
        schedulers.append(Scheduler(config, db, backends[-1], shared=shared))
    a, b = schedulers
    a.tick()
    b.tick()
    # a takes its three slots, all there are; b's own limit (10) doesn't help
    assert len(backends[0].submitted) == 3 and backends[1].submitted == []
    assert shared.active() == 3

    # One of a's finishes: the slot goes to whoever asks next
    job = a.db.jobs(states=("submitted",))[0]
    a.db.update_job(job["id"], state="done", finished_at=1.0)
    b.tick()
    assert len(backends[1].submitted) == 1 and shared.room() == 0
