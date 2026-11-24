import json

import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient

from pal.publish import Publisher, recipe_wrapper
from pal.web.app import create_app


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


def test_pages_render(app_client):
    client, engine = app_client
    for page in [
        "/",
        "/partials/runs",
        "/pending",
        "/datasets",
        "/stale",
        "/jobs",
        "/config",
        "/runs/1",
    ]:
        response = client.get(page)
        assert response.status_code == 200, page
    assert "jungfrau" in client.get("/").text
    assert client.get("/api/status").json()["ready"] == 2


def test_pending_blocks_missing_metadata(app_client):
    client, engine = app_client
    text = client.get("/pending").text
    assert "no sample assigned" in text

    # Confirming without a sample is refused
    client.post("/confirm", data={"run": ["1", "2"]})
    assert engine.db.run(1)["confirmed_at"] is None

    client.post(
        "/annotate",
        data={"runs": "1-2", "sample": "cld", "condition": "A", "who": "tester"},
    )
    assert engine.db.run(1)["sample"] == "cld"
    assert engine.db.annotation_log(1)[0]["who"] == "tester"
    client.post("/confirm", data={"run": ["1", "2"]})
    assert engine.db.run(1)["confirmed_at"] is not None


def test_unknown_sample_rejected(app_client):
    client, _ = app_client
    assert (
        client.post("/annotate", data={"runs": "1", "sample": "zzz"}).status_code == 400
    )


def test_full_cycle_through_ui(app_client):
    client, engine = app_client
    client.post("/annotate", data={"runs": "1-2", "sample": "cld", "condition": "A"})
    client.post("/confirm", data={"range": "1-2"})
    for _ in range(5):
        engine.scheduler.tick()
    text = client.get("/datasets").text
    assert "complete" in text and "0.2412" in text
    assert client.get("/jobs").status_code == 200
    job = engine.db.jobs(stage="integrate")[0]
    assert client.get(f"/jobs/{job['id']}/log").status_code == 200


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
        assert client.get("/").status_code == 200


def test_config_reload_keeps_old_on_error(app_client, factory):
    client, engine = app_client
    import os
    import time

    factory.path.write_text("visit: [this is not valid")
    os.utime(factory.path, (time.time() + 5, time.time() + 5))
    engine.maybe_reload()
    assert engine.config_error
    assert engine.config.visit.name == "ue_test_SFX"
    assert "Config not reloaded" in client.get("/").text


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
