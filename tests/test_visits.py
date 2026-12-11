"""Several visits in one server, and a visit's file watching switched off."""

import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from conftest import ConfigFactory, FakeBackend
from fastapi.testclient import TestClient

from pal.cli import main
from pal.db import Database
from pal.scheduler import Scheduler, SharedLimit
from pal.visits import VisitsFile, load_visits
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


def two_visits(tmp_path, **spec) -> tuple[VisitsFile, ConfigFactory, ConfigFactory]:
    a = visit_factory(tmp_path, "ue_a_SFX")
    b = visit_factory(tmp_path, "ue_b_SFX")
    a.add_run(1)
    b.add_run(1)
    b.add_run(2)
    return VisitsFile(visits=[a.path, b.path], **spec), a, b


def scanned(app, clock):
    for engine in app.state.visits:
        engine.watcher.clock = clock
        engine.watcher.scan()
    clock.advance(20)
    for engine in app.state.visits:
        engine.watcher.scan()


def test_each_visit_has_its_own_api(tmp_path, clock):
    spec, a, b = two_visits(tmp_path, default="ue_b_SFX", max_in_flight=5)
    app = create_app(spec, backend=FakeBackend(), background=False)
    scanned(app, clock)
    with TestClient(app) as client:
        assert [r["run"] for r in client.get("/ue_a_SFX/api/runs").json()] == [1]
        assert sorted(r["run"] for r in client.get("/ue_b_SFX/api/runs").json()) == [
            1,
            2,
        ]
        assert client.get("/ue_a_SFX/api/status").json()["visit"] == "ue_a_SFX"
        # The unprefixed API is the default visit's
        assert client.get("/api/status").json()["visit"] == "ue_b_SFX"
        assert client.get("/ue_a_SFX/api/nope").status_code == 404
        assert client.get("/ue_c_SFX/api/status").status_code == 404

        # A change through one visit's API stays in that visit
        r = client.post("/ue_a_SFX/api/annotate", json={"runs": "1", "sample": "cld"})
        assert r.status_code == 200, r.text
        assert app.state.visits.engines["ue_a_SFX"].db.run(1)["sample"] == "cld"
        assert app.state.visits.engines["ue_b_SFX"].db.run(1)["sample"] is None

        out = client.get("/api/visits").json()
        assert [(v["name"], v["default"], v["runs"]) for v in out["visits"]] == [
            ("ue_a_SFX", False, 1),
            ("ue_b_SFX", True, 2),
        ]
        assert out["max_in_flight"] == 5 and out["unavailable"] == []
        overview = client.get("/ue_a_SFX/api/config").json()
        assert overview["features"]["shared_max_in_flight"] == 5


def test_pages_are_under_their_visit(tmp_path):
    spec, a, b = two_visits(tmp_path, default="ue_b_SFX")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<div id=root></div>")
    app = create_app(spec, backend=FakeBackend(), background=False, frontend_dist=dist)
    with TestClient(app, follow_redirects=False) as client:
        for route in ["/ue_a_SFX/runs/3", "/ue_b_SFX/", "/"]:
            r = client.get(route)
            assert r.status_code == 200 and "root" in r.text, route
        # Old links, from before visits, go to the default visit
        r = client.get("/runs/12?x=1")
        assert r.status_code == 307
        assert r.headers["location"] == "/ue_b_SFX/runs/12?x=1"


def test_root_lists_even_one_visit(factory, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<div id=root></div>")
    app = create_app(
        factory.path, backend=FakeBackend(), background=False, frontend_dist=dist
    )
    with TestClient(app, follow_redirects=False) as client:
        r = client.get("/")
        assert r.status_code == 200 and "root" in r.text
        assert client.get("/datasets").headers["location"] == "/ue_test_SFX/datasets"


def test_visit_names(tmp_path):
    spec, a, b = two_visits(tmp_path)
    b.write(visit={**b.data["visit"], "name": "ue_a_SFX"})
    with pytest.raises(ValueError, match="same name"):
        create_app(spec, backend=FakeBackend(), background=False)
    b.write(visit={**b.data["visit"], "name": "runs"})
    with pytest.raises(ValueError, match="used by the server"):
        create_app(spec, backend=FakeBackend(), background=False)
    b.write(visit={**b.data["visit"], "name": "ue b"})
    with pytest.raises(ValueError, match="must start with a letter"):
        create_app(spec, backend=FakeBackend(), background=False)
    # Nor a file or directory of the frontend build
    b.write(visit={**b.data["visit"], "name": "MoorhenAssets"})
    dist = tmp_path / "dist"
    (dist / "MoorhenAssets").mkdir(parents=True)
    with pytest.raises(ValueError, match="used by the server"):
        create_app(spec, backend=FakeBackend(), background=False, frontend_dist=dist)


def test_a_visit_that_wont_load_is_listed(tmp_path):
    spec, a, b = two_visits(tmp_path)
    b.path.write_text("visit: [")
    app = create_app(spec, backend=FakeBackend(), background=False)
    with TestClient(app) as client:
        out = client.get("/api/visits").json()
        assert [v["name"] for v in out["visits"]] == ["ue_a_SFX"]
        assert out["unavailable"][0]["config"] == str(b.path)


def test_visits_file(tmp_path):
    (tmp_path / "v").mkdir()
    path = tmp_path / "v" / "visits.yaml"
    path.write_text("visits: [../a/pal.yaml, /x/pal.yaml]\nmax_in_flight: 3\n")
    spec = load_visits(path)
    assert spec.visits == [tmp_path / "a" / "pal.yaml", Path("/x/pal.yaml")]
    path.write_text("visits: []\n")
    with pytest.raises(ValueError, match="at least one"):
        load_visits(path)


def test_tick_visits(tmp_path, clock):
    spec, a, b = two_visits(tmp_path, max_in_flight=2)
    path = tmp_path / "visits.yaml"
    path.write_text(yaml.safe_dump({"visits": [str(a.path), str(b.path)]}))
    result = CliRunner().invoke(
        main, ["tick", "--visits", str(path), "--backend", "dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert set(json.loads(result.output)) == {"ue_a_SFX", "ue_b_SFX"}
    assert len(Database(b.load().db_path()).runs()) == 2


def test_watching_toggled_from_the_ui(factory):
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    with TestClient(app) as client:
        r = client.post("/api/config/watch", json={"watch": False, "who": "t"})
        assert r.status_code == 200, r.text
        assert "watch: false" in factory.path.read_text()
        assert client.get("/api/status").json()["watching"] is False
        client.post("/api/config/watch", json={"watch": True, "who": "t"})
        assert "watch:" not in factory.path.read_text()
        assert app.state.engine.config.server.watch is True


def test_server_file_backend_replaces_visits(tmp_path):
    spec, a, b = two_visits(tmp_path)
    # a sets its own backend (the factory's), b doesn't
    data = dict(b.data)
    del data["backend"]
    b.path.write_text(yaml.safe_dump(data))
    spec = VisitsFile(
        visits=spec.visits,
        backend={"kind": "dry-run", "max_in_flight": 7},
        frontend={"max_in_flight": 2, "nproc": 4},
    )
    app = create_app(spec, backend=FakeBackend(), background=False)
    ea, eb = app.state.visits
    for e in (ea, eb):
        assert e.config.backend.max_in_flight == 7
        assert e.config.frontend.nproc == 4
    assert app.state.visits.shared.limit == 7
    assert len(ea.banners()) == 1 and "backend: set centrally" in ea.banners()[0]
    assert eb.banners() == []
    with TestClient(app) as client:
        assert client.get("/ue_a_SFX/api/status").json()["warnings"] == ea.banners()
        assert client.get("/ue_b_SFX/api/status").json()["warnings"] == []
        # A reload of the visit's own config still takes the central settings
        a.write(backend={"kind": "dry-run", "max_in_flight": 99})
        ea.maybe_reload(force=True)
        assert ea.config.backend.max_in_flight == 7


def test_max_in_flight_alias():
    assert VisitsFile(visits=[Path("a")], max_in_flight=4).backend_limit == 4
    spec = VisitsFile(visits=[Path("a")], max_in_flight=4, backend={"kind": "condor"})
    assert spec.backend and spec.backend.max_in_flight == 4
    assert spec.max_in_flight is None
    with pytest.raises(ValueError, match="set twice"):
        VisitsFile(visits=[Path("a")], max_in_flight=4, backend={"max_in_flight": 5})


def test_frontend_limit_shared_across_visits(tmp_path, clock):
    from test_frontend_jobs import FRONTEND, HoldingBackend

    shared_frontend = SharedLimit(1)
    schedulers, frontends = [], []
    for name in ("ue_a_SFX", "ue_b_SFX"):
        f = visit_factory(tmp_path, name)
        f.write(**FRONTEND)
        config = f.load()
        db = Database(config.db_path())
        ready_confirmed(f, [1, 2], clock)
        frontends.append(HoldingBackend("frontend"))
        schedulers.append(
            Scheduler(
                config,
                db,
                FakeBackend(),
                frontend=frontends[-1],
                shared_frontend=shared_frontend,
            )
        )
    for s in schedulers:
        s.tick()
    # Each visit's own frontend.max_in_flight is 1, but only one runs in all
    assert len(frontends[0].submitted) + len(frontends[1].submitted) == 1
    assert shared_frontend.active() == 1


def test_server_file_reloads(tmp_path):
    a = visit_factory(tmp_path, "ue_a_SFX")
    path = tmp_path / "visits.yaml"
    data = {"visits": [str(a.path)], "backend": {"kind": "dry-run", "max_in_flight": 3}}
    path.write_text(yaml.safe_dump(data))
    app = create_app(
        load_visits(path), backend=FakeBackend(), background=False, visits_path=path
    )
    engine = app.state.engine
    central = app.state.visits.central
    assert central.shared.limit == 3

    def rewrite(new):
        path.write_text(yaml.safe_dump(new))
        central.mtime = None  # as if the mtime moved on

    rewrite({**data, "backend": {"kind": "dry-run", "max_in_flight": 8}})
    engine.maybe_reload()
    assert central.shared.limit == 8
    assert engine.config.backend.max_in_flight == 8
    assert central.banners() == []

    # A broken edit keeps the old settings
    rewrite({**data, "backend": {"max_in_flight": 0}})
    engine.maybe_reload()
    assert central.shared.limit == 8
    assert engine.banners()[0].startswith("Visits file not reloaded")
    assert engine.banners()[1:] == engine.central_warnings

    # A new visit needs a restart
    rewrite({**data, "visits": [str(a.path), "/x/pal.yaml"]})
    engine.maybe_reload()
    assert central.banners() == [central.restart]
    assert "restart" in (central.restart or "")


def test_tick_visits_skips_a_broken_one(tmp_path):
    spec, a, b = two_visits(tmp_path)
    b.path.write_text("visit: [")
    path = tmp_path / "visits.yaml"
    path.write_text(
        yaml.safe_dump(
            {"visits": [str(a.path), str(b.path)], "backend": {"kind": "dry-run"}}
        )
    )
    result = CliRunner().invoke(main, ["tick", "--visits", str(path)])
    assert result.exit_code == 0, result.output
    assert set(json.loads(result.stdout)) == {"ue_a_SFX"}
    assert "Unavailable" in result.stderr


def test_check_takes_central_settings(tmp_path):
    a = visit_factory(tmp_path, "ue_a_SFX")
    path = tmp_path / "visits.yaml"
    path.write_text(yaml.safe_dump({"visits": [str(a.path)], "frontend": {"nproc": 3}}))
    result = CliRunner().invoke(
        main, ["check", "-c", str(a.path), "--visits", str(path)]
    )
    assert result.exit_code == 0, result.output
    # The factory's config sets no frontend: nothing to warn about
    assert "set centrally" not in result.output
