"""Several visits in one server, and a visit's file watching switched off."""

from conftest import FakeBackend
from fastapi.testclient import TestClient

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
