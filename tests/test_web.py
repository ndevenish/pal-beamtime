import json
import logging
import os

import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient

from pal.publish import Publisher, recipe_wrapper
from pal.version import reformat
from pal.version import version as pal_version
from pal.web.app import QuietPolling, create_app


@pytest.fixture
def app_client(factory, clock):
    factory.add_run(1, jungfrau=True)
    factory.add_run(2)
    factory.add_run(3)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(20)
    engine.watcher.scan()
    with TestClient(app) as client:
        yield client, engine


def test_frontend_served(factory, tmp_path):
    dist = tmp_path / "dist"
    app = create_app(
        factory.path, backend=FakeBackend(), background=False, frontend_dist=dist
    )
    with TestClient(app) as client:
        # Not built yet: say how to build it, while the API keeps working
        r = client.get("/")
        assert r.status_code == 503 and "npm run build" in r.text
        assert client.get("/api/status").status_code == 200

        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("<div id=root></div>")
        (dist / "assets" / "app-123.js").write_text("console.log(1)")
        (dist / "moorhen.html").write_text("<title>Moorhen</title>")
        wasm = dist / "MoorhenAssets" / "wasm"
        wasm.mkdir(parents=True)
        (wasm / "CootWorker.js").write_text("onmessage = () => {}")
        (tmp_path / "secret").write_text("no")
        for route in ["/", "/runs/12", "/config/samples"]:
            r = client.get(route)
            assert r.status_code == 200 and "root" in r.text, route
        r = client.get("/assets/app-123.js")
        assert "immutable" in r.headers["cache-control"]
        for route in [
            "/datasets",
            "/moorhen.html",
            "/MoorhenAssets/wasm/CootWorker.js",
        ]:
            r = client.get(route)
            assert r.headers["cross-origin-opener-policy"] == "same-origin", route
            assert r.headers["cross-origin-embedder-policy"] == "require-corp", route
        assert "root" in client.get("/..%2Fsecret").text
        assert client.get("/api/nope").status_code == 404
        assert client.get("/dcserver/nope").status_code == 404


def test_frontend_build_id(factory, tmp_path):
    dist = tmp_path / "dist"
    app = create_app(
        factory.path, backend=FakeBackend(), background=False, frontend_dist=dist
    )
    index = dist / "index.html"
    with TestClient(app) as client:
        assert client.get("/api/version").json()["build"] is None
        dist.mkdir()
        index.write_text('<head><meta name="pal-build" content="abc" /></head>')
        assert client.get("/api/version").json()["build"] == "abc"
        # A rebuild is noticed without a restart
        index.write_text(
            '<head><meta name="pal-build" content="defg" />'
            '<meta name="pal-version" content="v1.4.3-gabc1234" /></head>'
        )
        os.utime(index, ns=(index.stat().st_mtime_ns + 10**9,) * 2)
        version = client.get("/api/version").json()
        assert version["build"] == "defg"
        assert version["build_version"] == "v1.4.3-gabc1234"
        assert version["server_version"] == pal_version()
        # A dev-server index.html (no build id) never asks pages to reload
        index.write_text("<div id=root></div>")
        assert client.get("/api/version").json()["build"] is None


def test_version_scheme(monkeypatch):
    # ssx-live's: commits since the tag as a fourth number
    assert reformat("v1.4-3-gabc1234") == "v1.4.3-gabc1234"
    assert reformat("v1.4-3-gabc1234-dirty") == "v1.4.3-gabc1234-dirty"
    assert reformat("abc1234-dirty") == "abc1234-dirty"  # no tag yet
    pal_version.cache_clear()
    monkeypatch.setenv("APP_VERSION", "v2.0")
    try:
        assert pal_version() == "v2.0"
    finally:
        pal_version.cache_clear()


def test_polling_kept_out_of_access_log():
    def record(path: str) -> logging.LogRecord:
        args = ("127.0.0.1:5000", "GET", path, "1.1", 200)
        return logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', args, None
        )

    quiet = QuietPolling()
    assert not quiet.filter(record("/api/version"))
    assert not quiet.filter(record("/api/stale?x=1"))
    assert quiet.filter(record("/api/runs"))
    assert not quiet.filter(record("/ue_a_SFX/api/version"))
    assert quiet.filter(record("/ue_a_SFX/api/runs"))
    assert any(
        isinstance(f, QuietPolling) for f in logging.getLogger("uvicorn.access").filters
    )


def test_dcserver_shapes(app_client):
    client, engine = app_client
    engine.db.annotate([1], {"sample": "cld"})
    sessions = client.get("/dcserver/visit/current").json()
    assert sessions[0]["visitName"] == "ue_test_SFX"
    assert set(sessions[0]) == {
        "sessionId",
        "beamlineName",
        "visitName",
        "startDate",
        "endDate",
        "collectionCount",
        "lastCollectionTime",
    }
    assert client.get("/dcserver/visit/UE_TEST_SFX").status_code == 200
    assert client.get("/dcserver/visit/other").status_code == 404

    dcs = client.get("/dcserver/visit/ue_test_SFX/dc?include=sample").json()
    assert [d["dataCollectionId"] for d in dcs] == [1, 2, 3]
    first = dcs[0]
    assert first["group"]["experimentType"] == "Serial Fixed"
    assert first["sample"]["crystal"]["spaceGroup"] == "P1"
    assert first["sample"]["crystal"]["protein"]["crystals"] is None
    assert first["numberOfImages"] == 3
    assert dcs[1]["sample"] is None

    proteins = client.get("/dcserver/visit/ue_test_SFX/proteins").json()
    assert {p["acronym"] for p in proteins} == {"cld", "ctxm"}
    assert proteins[0]["crystals"][0]["protein"] is None

    assert client.get("/dcserver/dc/99").status_code == 404
    # ssx-live's sample picker writes back to pal's annotations
    ctxm_id = next(p["proteinId"] for p in proteins if p["acronym"] == "ctxm")
    assert (
        client.patch("/dcserver/dc/2", json={"blSampleId": ctxm_id}).status_code == 200
    )
    assert engine.db.run(2)["sample"] == "ctxm"
    assert engine.db.annotation_log(2)[0]["who"] == "ssx-live"


def test_dcserver_can_be_disabled(factory):
    factory.write(features={"dcserver_api": False})
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    with TestClient(app) as client:
        assert client.get("/dcserver/visit/current").status_code == 404
        assert client.get("/api/status").status_code == 200


def test_config_reload_keeps_old_on_error(app_client, factory):
    client, engine = app_client
    import os
    import time

    factory.path.write_text("visit: [this is not valid")
    os.utime(factory.path, (time.time() + 5, time.time() + 5))
    engine.maybe_reload()
    assert engine.config_error
    assert engine.config.visit.name == "ue_test_SFX"
    assert "Config not reloaded" in client.get("/api/status").json()["config_error"]


def test_publisher_messages(factory, db, tmp_path):
    config = factory.load()
    publisher = Publisher(config, db)
    assert not publisher.enabled  # off by default: nothing is sent
    publisher.run_ready(1)
    hitfind = tmp_path / "hf"
    hitfind.mkdir()
    (hitfind / "pia.json").write_text(
        json.dumps(
            {
                "file": "/x.nxs",
                "file-number": 0,
                "n_spots_total": 5,
                "num_strong_pixels": 9,
            }
        )
        + "\n{bad\n"
    )
    (hitfind / "index.json").write_text(
        json.dumps({"file-number": 0, "n_unindexed": 1, "lattices": []}) + "\n"
    )
    messages = publisher.messages_for_results(1, hitfind)
    keys = [k for k, _ in messages]
    assert keys == ["beamlines.pal", "beamlines.pal.pia", "beamlines.pal.index"]
    wrapper = messages[1][1]
    node = wrapper["recipe"][str(wrapper["recipe-pointer"])]
    assert node["parameters"] == {
        "session": "ue_test_SFX",
        "dcid": "1",
        "experiment-type": "Serial Fixed",
    }
    assert wrapper["payload"]["n_spots_total"] == 5


def test_recipe_wrapper_shape():
    w = recipe_wrapper({"a": 1}, {"b": 2})
    assert w["recipe"]["start"] == [[1, {}]]
    assert w["recipe"]["1"]["queue"]


def test_ssx_live_sample_picker_flow(app_client):
    """ssx-live: create a sample for a crystal (Expeye), then link it (DCServer)."""
    client, engine = app_client
    proteins = client.get("/dcserver/visit/ue_test_SFX/proteins").json()
    crystal = next(p for p in proteins if p["acronym"] == "cld")["crystals"][0]
    sample = client.post(
        "/expeye/samples", json={"name": "x", "crystalId": crystal["crystalId"]}
    ).json()
    assert (
        client.patch(
            "/dcserver/dcg/3", json={"blSampleId": sample["blSampleId"]}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            "/dcserver/dc/3", json={"blSampleId": sample["blSampleId"]}
        ).status_code
        == 200
    )
    assert engine.db.run(3)["sample"] == "cld"
    assert client.post("/expeye/samples", json={"crystalId": 999}).status_code == 400
    assert client.post("/expeye/proposals/x/proteins", json={}).status_code == 501


def test_config_reload_reaches_the_condor_backend(factory):
    import time

    from pal.jobs import CondorBackend

    factory.write(backend={"kind": "condor"})
    app = create_app(
        factory.path, backend=CondorBackend(factory.load()), background=False
    )
    engine = app.state.engine
    assert engine.scheduler.backend.config.avoid_hosts == []
    factory.write(backend={"kind": "condor", "condor": {"avoid_hosts": ["wn5"]}})
    os.utime(factory.path, (time.time() + 5, time.time() + 5))
    engine.maybe_reload()
    assert engine.scheduler.backend.config.avoid_hosts == ["wn5"]
