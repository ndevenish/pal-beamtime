"""The JSON API the frontend uses."""

import json
import os
import pickle
import subprocess
import sys
import time
from base64 import b64decode
from pathlib import Path

import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient

from pal.jobs import CondorBackend
from pal.web.app import create_app


@pytest.fixture
def app_client(factory, clock):
    factory.add_run(1, jungfrau=True)
    factory.add_run(2)
    factory.add_run(3, writing=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(20)
    engine.watcher.scan()
    with TestClient(app) as client:
        yield client, engine


def _base(engine) -> str:
    return engine.editor.read()[1]


def test_status_and_runs(app_client):
    client, _ = app_client
    status = client.get("/api/status").json()
    assert status["ready"] == 2 and status["visit"] == "ue_test_SFX"
    runs = client.get("/api/runs").json()
    assert [r["run"] for r in runs] == [3, 2, 1]
    first = runs[-1]
    assert first["detectors"] == {"rayonix": 1, "jungfrau": 1}
    assert first["detectors_ready"] == {"rayonix": 1, "jungfrau": 1}
    # Run 3's file is still being written
    assert runs[0]["detectors"] == {"rayonix": 1} and runs[0]["detectors_ready"] == {}
    assert first["tags"] == [] and first["bad"] is False and first["job"] is None


def test_run_detail_can_queue_an_explicit_integrate_approach(app_client):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "1", "sample": "cld"})
    client.post("/api/confirm", json={"runs": [1]})

    detail = client.get("/api/runs/1").json()
    assert [item["approach"] for item in detail["integrations"]] == ["default-v1"]
    assert "pedestal-v1" in detail["integrate_approaches"]

    target = "run:1@pedestal-v1"
    body = {"stage": "integrate", "targets": [target], "force": True, "who": "tester"}
    result = client.post("/api/resubmit", json=body)
    assert result.json()["outcome"][target].startswith("queued (job ")
    result = client.post("/api/resubmit", json=body)
    assert result.json()["outcome"][target].startswith("already queued (job ")

    jobs = engine.db.jobs(stage="integrate", target="run:1")
    assert [(job["approach"], job["requested_by"]) for job in jobs] == [
        ("pedestal-v1", "tester")
    ]
    assert engine.config.approaches["integrate"].current == "default-v1"


def test_annotated_run_before_files_arrive(app_client, factory, clock):
    client, engine = app_client
    response = client.post("/api/annotate", json={"runs": "4-5", "chip": "future"})
    assert response.json()["runs"] == [4, 5]

    runs = client.get("/api/runs").json()
    assert [row["run"] for row in runs] == [5, 4, 3, 2, 1]
    for row in runs[:2]:
        assert row["chip"] == "future"
        assert row["first_seen"] is None
        assert row["n_frames"] is None
        assert row["detectors"] == {}
        assert row["detectors_ready"] == {}
        assert engine.db.run(row["run"]) is None
    detail = client.get("/api/runs/4").json()
    assert detail["run"]["chip"] == "future"
    assert detail["files"] == []

    client.post("/api/annotate", json={"runs": "5", "clear": ["chip"]})
    assert client.get("/api/runs/5").status_code == 404
    factory.add_run(4)
    engine.watcher.scan()
    clock.advance(20)
    engine.watcher.scan()

    runs = client.get("/api/runs").json()
    assert [row["run"] for row in runs] == [4, 3, 2, 1]
    assert runs[0]["chip"] == "future"
    assert runs[0]["first_seen"] is not None
    assert runs[0]["n_frames"] is not None
    assert runs[0]["detectors"] == {"rayonix": 1}


def test_annotate_and_confirm(app_client):
    client, engine = app_client
    pending = client.get("/api/pending").json()
    assert [i["run"]["run"] for i in pending["items"]] == [1, 2]
    assert "no sample assigned" in pending["items"][0]["problems"][0]
    assert pending["arriving"] == [3]
    # As the Runs page folds them: only run 1 has a Jungfrau file
    assert [(g["first"], g["last"]) for g in pending["groups"]] == [(1, 1), (2, 2)]

    # Confirming without a sample is refused
    r = client.post("/api/confirm", json={"runs": [1, 2]}).json()
    assert r == {"confirmed": [], "refused": [1, 2]}

    r = client.post(
        "/api/annotate",
        json={
            "runs": "1-2",
            "sample": "cld",
            "tags": ["x", " "],
            "who": "tester",
        },
    )
    assert r.json() == {"runs": [1, 2], "auto": False}
    assert engine.db.run(1)["tags"] == ["x"]
    assert engine.db.annotation_log(1)[0]["who"] == "tester"
    item = client.get("/api/pending").json()["items"][0]
    assert item["plan"]["sample"]["key"] == "cld" and item["plan"]["n_images"] == 1

    r = client.post("/api/confirm", json={"range": "1-2", "who": "tester"}).json()
    assert r["confirmed"] == [1, 2]
    assert engine.db.run(1)["confirmed_by"] == "tester"

    client.post("/api/annotate", json={"runs": "1", "clear": ["tags", "chip"]})
    assert engine.db.run(1)["tags"] == [] and engine.db.run(1)["chip"] is None
    client.post("/api/unconfirm", json={"runs": "2"})
    assert engine.db.run(2)["confirmed_at"] is None
    client.post("/api/mark", json={"runs": "2", "mark": "non-diffracting", "who": "me"})
    run2 = engine.db.run(2)
    assert run2["bad"] and run2["mark"] == "non-diffracting"
    assert (
        client.post("/api/mark", json={"runs": "2", "mark": "nope"}).status_code == 400
    )
    entry = engine.db.annotation_log(2)[0]  # newest first
    assert (entry["field"], entry["new"], entry["who"]) == (
        "mark",
        "non-diffracting",
        "me",
    )
    assert client.get("/api/pending").json()["items"] == []
    # Frozen and hidden are always available, whatever run_marks says
    assert client.get("/api/config").json()["run_marks"][-2:] == ["frozen", "hidden"]
    client.post("/api/mark", json={"runs": "2", "mark": "frozen"})
    assert engine.db.run(2)["mark"] == "frozen"


def test_hidden_run_counts_as_bad_and_is_off_the_list(app_client):
    client, engine = app_client
    # Run 1 is ready, run 3 is still arriving.
    client.post("/api/mark", json={"runs": "1", "mark": "hidden", "who": "me"})
    row = engine.db.run(1)
    assert row["bad"] and row["mark"] == "hidden"
    # Off /api/runs by default, present when asked for hidden
    runs = client.get("/api/runs").json()
    assert [r["run"] for r in runs] == [3, 2]
    runs = client.get("/api/runs?include_hidden=true").json()
    assert [r["run"] for r in runs] == [3, 2, 1]
    assert runs[-1]["bad"] and runs[-1]["mark"] == "hidden"
    # A marked run is not pending and, still arriving or not, off "arriving"
    pending = client.get("/api/pending").json()
    assert [i["run"]["run"] for i in pending["items"]] == [2]
    assert pending["arriving"] == [3]
    client.post("/api/mark", json={"runs": "3", "mark": "hidden"})
    assert client.get("/api/pending").json()["arriving"] == []
    # A hidden run drops out of the dataset it would otherwise match
    client.post("/api/annotate", json={"runs": "2", "sample": "cld", "tags": ["A"]})
    client.post("/api/confirm", json={"runs": "2"})
    client.post("/api/mark", json={"runs": "2", "mark": "hidden"})
    match = client.post(
        "/api/config/datasets/match",
        json={"sample": "cld", "tags": "A"},
    ).json()
    assert match["match"]["n"] == 0 and match["match"]["runs"] == ""
    # Unmarking brings the run back
    client.post("/api/mark", json={"runs": "1, 2, 3", "mark": None})
    assert [r["run"] for r in client.get("/api/runs").json()] == [3, 2, 1]


def test_annotate_add_remove_tags(app_client):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "1", "tags": ["a", "b"]})
    client.post("/api/annotate", json={"runs": "2", "tags": ["b", "c"]})
    r = client.post(
        "/api/annotate",
        json={"runs": "1-2", "add_tags": ["d"], "remove_tags": ["b", "zz"]},
    )
    assert r.status_code == 200
    assert engine.db.run(1)["tags"] == ["a", "d"]
    assert engine.db.run(2)["tags"] == ["c", "d"]
    assert engine.db.annotation_log(1)[0]["new"] == '["a", "d"]'

    # Nothing changes, so nothing is logged
    n_log = len(engine.db.annotation_log(1))
    client.post("/api/annotate", json={"runs": "1", "remove_tags": ["zz"]})
    assert len(engine.db.annotation_log(1)) == n_log

    r = client.post(
        "/api/annotate", json={"runs": "1", "add_tags": ["a"], "remove_tags": ["a"]}
    )
    assert r.status_code == 400


def test_annotate_errors(app_client):
    client, _ = app_client
    r = client.post("/api/annotate", json={"runs": "1", "sample": "zzz"})
    assert r.status_code == 400 and "Unknown sample" in r.json()["detail"][0]
    assert (
        client.post("/api/annotate", json={"runs": "x", "chip": "a"}).status_code == 400
    )
    assert client.post("/api/annotate", json={"runs": "1"}).status_code == 400


@pytest.mark.parametrize("sequence", [None, "ACDEFGHIKLMNPQRSTVWY"])
def test_full_cycle(app_client, factory, sequence):
    client, engine = app_client
    if sequence:
        factory.data["samples"]["cld"]["sequence"] = sequence
        factory.write()
        engine.maybe_reload(force=True)
    client.post("/api/annotate", json={"runs": "1-2", "sample": "cld", "tags": ["A"]})
    client.post("/api/confirm", json={"runs": [1, 2]})
    for _ in range(5):
        engine.scheduler.tick()

    run = client.get("/api/runs/1").json()
    assert run["integrate"]["status"] == "current"
    assert run["plan"]["approach"] and run["context"]["sample"]["key"] == "cld"
    assert run["jobs"][0]["state"] == "done" and run["files"]
    assert client.get("/api/runs/99").status_code == 404

    datasets = {d["name"]: d for d in client.get("/api/datasets").json()}
    cld_a = datasets["cld_a"]
    assert cld_a["complete"] and cld_a["members"] == [1, 2]
    assert cld_a["n_images"] == 6  # 3 frames per run
    assert cld_a["samples"] == ["cld"]
    downstream = cld_a["products"][0]["downstream"]
    assert downstream["status"] == "current"
    assert downstream["latest_job"]["stats"]["r_free"] == pytest.approx(0.2412)

    dimple_id = downstream["latest_job"]["id"]
    dimple = client.get(f"/api/jobs/{dimple_id}/dimple").json()
    assert dimple["blobs"][0] == {"xyz": [-36.4, -49.77, -14.29], "score": 58.82}
    assert dimple["files"] == ["final.pdb"]
    assert dimple["sequence"] == sequence
    fasta = Path(downstream["latest_job"]["workdir"]) / "sample.fasta"
    if sequence:
        assert fasta.read_text() == f">cld\n{sequence}\n"
    else:
        assert not fasta.exists()
    pdb = client.get(f"/api/jobs/{dimple_id}/dimple/final.pdb")
    assert pdb.status_code == 200 and pdb.text == "END\n"
    assert client.get(f"/api/jobs/{dimple_id}/dimple/final.mtz").status_code == 404
    assert client.get(f"/api/jobs/{dimple_id}/dimple/ini.pdb").status_code == 422
    preview = f"/api/jobs/{dimple_id}/dimple/previews/dark.png"
    assert client.get(preview).status_code == 404
    png = b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
        "/x8AAwMCAO+aR90AAAAASUVORK5CYII="
    )
    headers = {"Content-Type": "image/png"}
    assert client.put(preview, content=png, headers=headers).status_code == 409
    (fasta.parent / "out" / "final.mtz").touch()
    assert client.put(preview, content=b"invalid", headers=headers).status_code == 422
    assert client.put(preview, content=png, headers=headers).status_code == 204
    saved = client.get(preview)
    assert saved.status_code == 200
    assert saved.headers["content-type"] == "image/png"
    assert saved.content == png
    assert (
        fasta.parent / "out" / f"preview-{dimple_id}-dark-v1.png"
    ).read_bytes() == png
    light = f"/api/jobs/{dimple_id}/dimple/previews/light.png"
    assert client.get(light).status_code == 404
    assert client.put(light, content=png, headers=headers).status_code == 204
    assert client.get(light).content == png
    assert (
        fasta.parent / "out" / f"preview-{dimple_id}-light-v1.png"
    ).read_bytes() == png
    reduce_id = cld_a["latest_done"]["id"]
    assert client.get(f"/api/jobs/{reduce_id}/dimple").status_code == 400

    jobs = client.get("/api/jobs").json()
    assert {j["stage"] for j in jobs} >= {"integrate", "reduce"}
    assert client.get("/api/jobs?state=active").json() == []
    assert client.get("/api/jobs?stage=reduce").json()[0]["stage"] == "reduce"
    job_id = jobs[-1]["id"]
    log = client.get(f"/api/jobs/{job_id}/log")
    assert log.status_code == 200 and log.headers["content-type"].startswith("text/")

    # Already current: resubmit and reduce do nothing new
    out = client.post(
        "/api/resubmit", json={"stage": "integrate", "targets": ["run:1"]}
    ).json()
    assert out["stage"] == "integrate" and "run:1" in out["outcome"]
    assert client.post("/api/datasets/cld_a/reduce", json={}).status_code == 200
    assert client.post("/api/datasets/nope/reduce", json={}).status_code == 404


def test_reduce_products(app_client):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "1-2", "sample": "cld", "tags": ["A"]})
    client.post("/api/confirm", json={"runs": [1, 2]})
    for _ in range(5):
        engine.scheduler.tick()
    cld_a = {d["name"]: d for d in client.get("/api/datasets").json()}["cld_a"]
    product = cld_a["products"][0]
    assert product["stats"]["d_min"] == 2.0 and product["stats"]["d_max"] == 10.0
    assert product["files"] == ["merged.mtz", "merged_full.mtz", "dials.merge.html"]
    base = f"/api/jobs/{cld_a['latest_done']['id']}/products/all"

    mtz = client.get(f"{base}/files/merged_full.mtz")
    assert mtz.content == b"full"
    assert 'filename="cld_a_merged_full.mtz"' in mtz.headers["content-disposition"]
    report = client.get(f"{base}/files/dials.merge.html").text
    assert "<title>cld_a Merge Report</title>" in report
    assert "<h1>cld_a Merge Report</h1>" in report
    assert client.get(f"{base}/files/dials.merge_full.html").status_code == 404
    assert client.get(f"{base}/files/job.sh").status_code == 422

    merging = product["merging"]
    assert (merging["low"]["d_max"], merging["low"]["d_min"]) == (10.0, 5.0)
    assert (merging["high"]["d_max"], merging["high"]["d_min"]) == (5.0, 2.0)
    assert merging["high"]["cc_one_half"] == 0.5
    assert merging["overall"]["cc_one_half"] == 0.98
    assert "merging" not in product["stats"]


def test_stale_and_reprocess(app_client):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "1-2", "sample": "cld", "tags": ["A"]})
    client.post("/api/confirm", json={"runs": [1, 2]})
    for _ in range(5):
        engine.scheduler.tick()
    assert client.get("/api/stale").json()["stages"]["integrate"] == []

    client.post("/api/annotate", json={"runs": "1-2", "chip": "c2"})
    engine.db.annotate([1, 2], {"sample": "ctxm"})
    engine.invalidate()
    stale = client.get("/api/stale").json()
    assert [s["target"] for s in stale["stages"]["integrate"]] == ["run:1", "run:2"]
    assert stale["approaches"][0]["current"]
    # Grouped as the Runs page folds them: same chip, consecutive
    assert stale["groups"] == [
        {"first": 1, "last": 2, "chip": "c2", "sample": "ctxm", "tags": ["A"]}
    ]

    r = client.post("/api/reprocess", json={"stage": "integrate", "targets": []})
    assert r.json()["outcome"] == {}
    r = client.post(
        "/api/reprocess", json={"stage": "integrate", "targets": ["run:1"], "who": "t"}
    )
    assert list(r.json()["outcome"]) == ["run:1"]
    queued = client.get("/api/jobs?state=active").json()
    assert [j["target"] for j in queued] == ["run:1"]
    assert queued[0]["requested_by"] == "t"
    cancelled = client.post(f"/api/jobs/{queued[0]['id']}/cancel").json()
    assert cancelled["state"] == "cancelled"
    # In bulk: ids no longer active are skipped
    client.post(
        "/api/reprocess", json={"stage": "integrate", "targets": ["run:1", "run:2"]}
    )
    both = [j["id"] for j in client.get("/api/jobs?state=active").json()]
    assert len(both) == 2
    r = client.post(
        "/api/jobs/cancel", json={"ids": [queued[0]["id"], *both], "who": "me"}
    )
    assert r.json() == {"changed": 2}
    for job_id in both:
        job = client.get(f"/api/jobs/{job_id}").json()
        assert (job["state"], job["message"]) == ("cancelled", "cancelled by me")
    assert client.post("/api/reprocess", json={"stage": "bogus"}).status_code == 400


def test_config_overview_and_pages(app_client):
    client, _ = app_client
    overview = client.get("/api/config").json()
    assert {s["key"] for s in overview["samples"]} == {"cld", "ctxm"}
    assert overview["features"]["backend"] == "dry-run"
    assert any(a["current"] for a in overview["approaches"])
    for page in [
        "/api/config/samples",
        "/api/config/datasets",
        "/api/config/ranges/geometry",
        "/api/config/ranges/mask",
        "/api/config/approaches",
        "/api/config/raw",
        "/api/config/history",
    ]:
        assert client.get(page).status_code == 200, page
    assert client.get("/api/config/ranges/other").status_code == 422


def test_add_sample_preview_and_commit(app_client):
    client, engine = app_client
    body = {
        "base_hash": _base(engine),
        "key": "lyso",
        "name": "Lysozyme",
        "space_group": "P43212",
        "unit_cell": "79.1 79.1 38.0 90 90 90",
        "sequence": ">lyso\nACDE fg\nhikl",
    }
    preview = client.post("/api/config/samples/preview", json=body).json()
    assert preview["message"] == "Add sample Lysozyme"
    assert any(line.startswith("+  lyso:") for line in preview["diff"])
    assert preview["impact"]["empty"]
    assert "lyso" not in engine.config.samples  # previewing writes nothing

    r = client.post(
        "/api/config/commit",
        json={
            "new_text": preview["new_text"],
            "base_hash": preview["base_hash"],
            "message": preview["message"],
            "who": "alice",
        },
    )
    assert r.status_code == 200 and r.json()["new_hash"] == _base(engine)
    assert engine.config.samples["lyso"].sequence == "ACDEFGHIKL"
    rows = client.get("/api/config/samples").json()["rows"]
    assert next(row["sequence"] for row in rows if row["key"] == "lyso") == "ACDEFGHIKL"
    history = client.get("/api/config/history").json()
    assert (
        history[0]["who"] == "alice" and history[0]["message"] == "Add sample Lysozyme"
    )

    bad = client.post(
        "/api/config/samples/preview",
        json={**body, "base_hash": _base(engine), "key": "l2", "unit_cell": "79 80 38"},
    )
    assert bad.status_code == 400 and "needs a = b" in " ".join(bad.json()["detail"])


def test_sample_pdb_in_reduce_toggle(app_client):
    client, engine = app_client
    sample = engine.config.samples["cld"]
    body = {
        "base_hash": _base(engine),
        "original": "cld",
        "key": "cld",
        "name": sample.name,
        "space_group": sample.space_group,
        "unit_cell": " ".join(str(x) for x in sample.unit_cell),
        "pdb": str(sample.pdb),
    }
    # Off: the toggle is written into the YAML
    preview = client.post(
        "/api/config/samples/preview", json={**body, "pdb_in_reduce": False}
    ).json()
    assert "pdb_in_reduce: false" in preview["new_text"]
    client.post(
        "/api/config/commit",
        json={
            "new_text": preview["new_text"],
            "base_hash": preview["base_hash"],
            "message": preview["message"],
            "who": "alice",
        },
    )
    assert engine.config.samples["cld"].pdb_in_reduce is False
    rows = client.get("/api/config/samples").json()["rows"]
    assert next(r["pdb_in_reduce"] for r in rows if r["key"] == "cld") is False

    # On again: the default goes back out of the YAML
    preview = client.post(
        "/api/config/samples/preview",
        json={**body, "base_hash": _base(engine), "pdb_in_reduce": True},
    ).json()
    assert "pdb_in_reduce:" not in preview["new_text"]
    client.post(
        "/api/config/commit",
        json={
            "new_text": preview["new_text"],
            "base_hash": preview["base_hash"],
            "message": preview["message"],
            "who": "alice",
        },
    )
    assert engine.config.samples["cld"].pdb_in_reduce is True


def test_sample_display_names_use_symmetry_then_cell(factory):
    def sample(group, cell, name="TDO"):
        return {"name": name, "space_group": group, "unit_cell": cell}

    factory.write(
        samples={
            "tri": sample("P 31 2 1", [116.2, 116.2, 99.9, 90, 90, 120]),
            "ortho-a": sample("19", [110, 116.2, 90]),
            "ortho-b": sample("P212121", [110, 117.2, 90]),
            "ortho-copy": sample("P 21 21 21", [110, 117.2, 90]),
            "unique-key": sample("P 1 21 1", [40, 50, 60, 90, 95, 90], "Control"),
        },
        datasets={},
    )
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    with TestClient(app) as client:
        response = client.get("/api/samples")
    assert response.json() == {
        "tri": {"label": "TDO (P3₁21)", "space_group": "P3₁21"},
        "ortho-a": {"label": "TDO (P2₁2₁2₁, b=116.2)", "space_group": "P2₁2₁2₁"},
        "ortho-b": {
            "label": "TDO (P2₁2₁2₁, b=117.2, variant 1)",
            "space_group": "P2₁2₁2₁",
        },
        "ortho-copy": {
            "label": "TDO (P2₁2₁2₁, b=117.2, variant 2)",
            "space_group": "P2₁2₁2₁",
        },
        "unique-key": {"label": "Control", "space_group": "P2₁"},
    }


def test_sample_in_use_cannot_be_deleted_or_renamed(app_client):
    client, engine = app_client
    engine.db.annotate([1], {"sample": "ctxm"})
    r = client.post(
        "/api/config/samples/delete/preview",
        json={"base_hash": _base(engine), "key": "ctxm"},
    )
    assert r.status_code == 400 and "in use" in r.json()["detail"][0]
    r = client.post(
        "/api/config/samples/preview",
        json={
            "base_hash": _base(engine),
            "original": "ctxm",
            "key": "ctxm2",
            "name": "x",
            "space_group": "P212121",
            "unit_cell": "44.9 45.4 117.6",
        },
    )
    assert r.status_code == 400 and "be renamed" in r.json()["detail"][0]


def test_dataset_match_and_preview(app_client):
    client, engine = app_client
    engine.db.annotate([1, 2], {"sample": "cld", "tags": ["B"]})
    engine.db.annotate([3], {"sample": "cld", "tags": ["C", "B"]})
    engine.db.confirm([1], "t")
    m = client.post(
        "/api/config/datasets/match", json={"sample": "cld", "tags": "B"}
    ).json()
    assert m["match"] == {"n": 2, "n_confirmed": 1, "runs": "1-2", "unconfirmed": "2"}
    m = client.post(
        "/api/config/datasets/match", json={"sample": "cld", "tags": "B, C"}
    ).json()
    assert m["match"]["runs"] == "3"
    m = client.post("/api/config/datasets/match", json={"sample": "cld"}).json()
    assert m["match"]["runs"] == "1-3"
    assert client.post("/api/config/datasets/match", json={}).json()["everything"]
    assert client.post("/api/config/datasets/match", json={"runs": "x"}).json()["error"]

    preview = client.post(
        "/api/config/datasets/preview",
        json={
            "base_hash": _base(engine),
            "name": "cld_b2",
            "sample": "cld",
            "tags": "B",
            "runs": "1-",
        },
    ).json()
    assert preview["impact"]["added"]["reduce"] == ["dataset:cld_b2"]
    page = client.get("/api/config/datasets").json()
    assert page["known"]["tags"] == ["B", "C"]
    delete = client.post(
        "/api/config/datasets/delete/preview",
        json={"base_hash": _base(engine), "key": "cld_a"},
    ).json()
    assert delete["impact"]["removed"]["reduce"] == ["dataset:cld_a"]


def test_dataset_runs_fold_only_members(app_client, factory):
    client, engine = app_client
    factory.add_run(4)
    factory.add_run(5)
    engine.watcher.scan()
    engine.db.annotate([1, 2, 4], {"sample": "cld", "chip": "a", "tags": ["A"]})
    engine.db.annotate([3], {"sample": "cld", "chip": "a", "tags": ["A", "extra"]})
    engine.db.annotate([5], {"sample": "cld", "chip": "b", "tags": ["A"]})
    engine.db.confirm([1, 2, 3, 4, 5], "t")

    response = client.get("/api/datasets/cld_a/runs")
    assert response.status_code == 200
    assert response.json() == [
        {"first": 1, "last": 2, "chip": "a", "sample": "cld", "tags": ["A"]},
        {"first": 4, "last": 4, "chip": "a", "sample": "cld", "tags": ["A"]},
        {"first": 5, "last": 5, "chip": "b", "sample": "cld", "tags": ["A"]},
    ]
    assert client.get("/api/datasets/cld_split/runs").json() == []
    assert client.get("/api/datasets/unknown/runs").status_code == 404


def test_geometry_split_and_conflict(app_client, factory):
    client, engine = app_client
    geom = factory.root / "g.expt"
    geom.write_text("{}")
    preview = client.post(
        "/api/config/ranges/geometry/preview",
        json={"base_hash": _base(engine), "rows": [], "added": [["1-", str(geom)]]},
    ).json()
    assert preview["message"] == f"Use {geom} as geometry for runs 1 onwards"
    assert any(line.startswith("+") and "1-:" in line for line in preview["diff"])
    # Someone edits the file by hand before the save
    factory.path.write_text(factory.path.read_text() + "\n")
    r = client.post(
        "/api/config/commit",
        json={"new_text": preview["new_text"], "base_hash": preview["base_hash"]},
    )
    assert r.status_code == 409 and "changed since the preview" in r.json()["detail"][0]
    assert engine.config.geometry == {}
    # A stale base hash is refused when previewing too
    r = client.post(
        "/api/config/ranges/geometry/preview",
        json={"base_hash": preview["base_hash"], "rows": [["1-", str(geom)]]},
    )
    assert r.status_code == 409
    r = client.post(
        "/api/config/ranges/geometry/preview",
        json={"base_hash": _base(engine), "rows": [["1-", str(geom)], ["", ""]]},
    )
    assert r.status_code == 200
    page = client.get("/api/config/ranges/geometry").json()
    assert page["last_run"] == 3 and page["rows"] == []


def test_approach_new_and_current(app_client):
    client, engine = app_client
    preview = client.post(
        "/api/config/approaches/preview",
        json={
            "base_hash": _base(engine),
            "stage": "integrate",
            "name": "tuned-v2",
            "extends": "default-v1",
            "params": "extra_args: [min_spot_size=3]",
            "make_current": True,
        },
    ).json()
    client.post(
        "/api/config/commit",
        json={"new_text": preview["new_text"], "base_hash": preview["base_hash"]},
    )
    assert engine.config.approaches["integrate"].current == "tuned-v2"
    stages = {
        s["stage"]: s for s in client.get("/api/config/approaches").json()["stages"]
    }
    tuned = next(i for i in stages["integrate"]["items"] if i["name"] == "tuned-v2")
    assert tuned["in_file"] and tuned["extends"] == "default-v1"

    # Extending it, the edit form gets only what the file sets for it
    preview = client.post(
        "/api/config/approaches/preview",
        json={
            "base_hash": _base(engine),
            "stage": "integrate",
            "name": "child-v1",
            "extends": "tuned-v2",
            "params": "extra_args: [z=3]",
        },
    ).json()
    client.post(
        "/api/config/commit",
        json={"new_text": preview["new_text"], "base_hash": preview["base_hash"]},
    )
    stages = {
        s["stage"]: s for s in client.get("/api/config/approaches").json()["stages"]
    }
    child = next(i for i in stages["integrate"]["items"] if i["name"] == "child-v1")
    assert child["own_params_yaml"] == "extra_args:\n- z=3"
    assert child["params_yaml"] == "extra_args:\n- min_spot_size=3\n- z=3"

    bad = client.post(
        "/api/config/approaches/preview",
        json={
            "base_hash": _base(engine),
            "stage": "integrate",
            "name": "x",
            "extends": "default-v1",
            "params": "- a",
        },
    )
    assert bad.status_code == 400 and "mapping" in bad.json()["detail"][0]
    r = client.post(
        "/api/config/approaches/current/preview",
        json={"base_hash": _base(engine), "stage": "integrate", "name": "default-v1"},
    )
    assert r.status_code == 200
    r = client.post(
        "/api/config/approaches/delete/preview",
        json={"base_hash": _base(engine), "stage": "integrate", "name": "tuned-v2"},
    )
    assert r.status_code == 400 and "current" in r.json()["detail"][0]


def test_retire_and_restore_builtin_approach(app_client):
    client, engine = app_client
    stage, name = "integrate", "pedestal-v1"
    fingerprint = engine.config.approach(stage, name)[1].fingerprint()

    dataset = {
        "name": "pinned",
        "sample": "cld",
        "runs": "2",
        "approaches": {stage: name},
    }

    def save(response):
        assert response.status_code == 200, response.text
        preview = response.json()
        result = client.post(
            "/api/config/commit",
            json={key: preview[key] for key in ("new_text", "base_hash", "renames")},
        )
        assert result.status_code == 200, result.text

    save(
        client.post(
            "/api/config/datasets/preview", json={**dataset, "base_hash": _base(engine)}
        )
    )
    save(
        client.post(
            "/api/config/approaches/preview",
            json={
                "stage": stage,
                "name": "derived",
                "extends": name,
                "base_hash": _base(engine),
            },
        )
    )

    def retire(retired):
        response = client.post(
            "/api/config/approaches/retire/preview",
            json={
                "stage": stage,
                "name": name,
                "retired": retired,
                "base_hash": _base(engine),
            },
        )
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["impact"]["empty"]
        save(response)

    retire(True)
    approach = engine.config.approach(stage, name)[1]
    assert approach.retired and approach.fingerprint() == fingerprint
    assert name not in client.get("/api/runs/1").json()["integrate_approaches"]
    stages = client.get("/api/config/datasets").json()["stages"]
    assert (
        name not in next(item for item in stages if item["stage"] == stage)["available"]
    )
    body = {"stage": stage, "name": name, "base_hash": _base(engine)}
    assert (
        client.post("/api/config/approaches/current/preview", json=body).status_code
        == 400
    )
    assert (
        client.post(
            "/api/config/approaches/preview",
            json={**body, "name": "derived", "extends": name},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/config/datasets/preview",
            json={
                "name": "uses-retired",
                "base_hash": _base(engine),
                "approaches": {stage: name},
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/resubmit",
            json={"stage": stage, "targets": [f"run:1@{name}"], "force": True},
        ).status_code
        == 400
    )

    assert not engine.config.approach(stage, "derived")[1].retired
    save(
        client.post(
            "/api/config/datasets/preview",
            json={
                **dataset,
                "original": "pinned",
                "name": "renamed",
                "base_hash": _base(engine),
            },
        )
    )
    assert engine.config.datasets["renamed"].approaches[stage] == name

    retire(False)
    restored = engine.config.approach(stage, name)[1]
    assert not restored.retired and restored.fingerprint() == fingerprint
    assert name in client.get("/api/runs/1").json()["integrate_approaches"]


@pytest.mark.parametrize("delete_jobs", [False, True])
def test_delete_approach_with_optional_job_outputs(app_client, delete_jobs):
    client, engine = app_client
    stage, name = "integrate", "tuned-v2"
    body = {"base_hash": _base(engine), "stage": stage, "name": name}
    response = client.post(
        "/api/config/approaches/preview", json={**body, "extends": "default-v1"}
    )
    assert response.status_code == 200, response.text
    assert (
        client.post(
            "/api/config/commit",
            json={key: response.json()[key] for key in ("new_text", "base_hash")},
        ).status_code
        == 200
    )

    proc = engine.config.visit.proc_path()
    workdir = proc / stage / name / "0000001-12345678"
    workdir.mkdir(parents=True)
    (workdir / "run.log").write_text("test result")
    job_id = engine.db.create_job(
        stage=stage,
        target="run:1",
        approach=name,
        fingerprint="test",
        input_hash="12345678",
        inputs={},
        workdir=str(workdir),
    )
    engine.db.update_job(job_id, state="done")
    response = client.post(
        "/api/config/approaches/delete/preview",
        json={**body, "base_hash": _base(engine)},
    )
    assert response.status_code == 200, response.text
    preview = response.json()
    assert "run:1" in preview["notes"][0]
    assert preview["delete_approach"]["job_ids"] == [job_id]
    assert preview["delete_outputs"] == [f"{stage}: {workdir.relative_to(proc)}"]
    options = {key: preview[key] for key in ("new_text", "base_hash")}
    if delete_jobs:
        options.update(
            {key: preview[key] for key in ("delete_approach", "delete_outputs")}
        )
        stale = {
            **options,
            "delete_approach": {**preview["delete_approach"], "job_ids": []},
        }
        assert client.post("/api/config/commit", json=stale).status_code == 409
        assert workdir.exists() and engine.db.job(job_id) is not None

    result = client.post("/api/config/commit", json=options)
    assert result.status_code == 200, result.text
    assert name not in engine.config.approaches[stage].available
    assert workdir.exists() is not delete_jobs
    assert (engine.db.job(job_id) is None) is delete_jobs


def test_raw_editor(app_client):
    client, engine = app_client
    raw = client.get("/api/config/raw").json()
    bad = client.post(
        "/api/config/raw/preview",
        json={
            "base_hash": raw["base_hash"],
            "text": raw["text"].replace("ue_test_SFX", ""),
        },
    )
    assert bad.status_code == 400
    preview = client.post(
        "/api/config/raw/preview",
        json={
            "base_hash": raw["base_hash"],
            "text": raw["text"] + "# note\n",
            "message": "note",
        },
    ).json()
    assert preview["impact"]["empty"] and not preview["unchanged"]


def test_version_changes_only_with_data(app_client, factory):
    import os

    client, engine = app_client
    v0 = client.get("/api/version").json()
    assert set(v0) == {
        "version",
        "build",
        "build_version",
        "server_version",
        "last_scan",
        "last_tick",
        "now",
    }

    # Scanning unchanged files and ticking an idle scheduler write nothing
    engine.watcher.scan()
    engine.scheduler.tick()
    assert client.get("/api/version").json()["version"] == v0["version"]
    # Nor does a write that changes nothing
    client.post("/api/mark", json={"runs": "1", "mark": None})
    assert client.get("/api/version").json()["version"] == v0["version"]

    client.post("/api/annotate", json={"runs": "1", "chip": "c1"})
    v1 = client.get("/api/version").json()["version"]
    assert v1 != v0["version"]
    client.post("/api/annotate", json={"runs": "1", "chip": "c1"})  # same again
    assert client.get("/api/version").json()["version"] == v1

    # A hand edit to the config file, once the server reloads it
    factory.path.write_text(factory.path.read_text() + "# hand edit\n")
    os.utime(factory.path, (time.time() + 5, time.time() + 5))
    engine.maybe_reload()
    v2 = client.get("/api/version").json()["version"]
    assert v2 != v1

    # A loop error appearing (or clearing) changes it too
    engine.loop_error = "boom"
    assert client.get("/api/version").json()["version"] != v2


def test_distance_table_blocks_uncovered_runs(app_client):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "1-3", "sample": "cld", "chip": "a"})
    preview = client.post(
        "/api/config/ranges/distance/preview",
        json={"base_hash": _base(engine), "rows": [], "added": [["3-", "147.5"]]},
    ).json()
    assert any("3-: 147.5" in line for line in preview["diff"])
    # Runs 1 and 2 are pending and no longer covered
    assert preview["impact"]["pending_blocked"] == [1, 2]
    r = client.post(
        "/api/config/commit",
        json={"new_text": preview["new_text"], "base_hash": preview["base_hash"]},
    )
    assert r.status_code == 200
    assert engine.config.nexus.distance == {"3-": 147.5}
    page = client.get("/api/config/ranges/distance").json()
    assert page["rows"] == [
        {"range": "3-", "path": "147.5", "exists": True, "covered": 1}
    ]
    assert page["n_uncovered"] == 2


def test_images(app_client, factory):
    client, _ = app_client
    series = client.get("/api/runs/1/images").json()
    assert series["frame_count"] == 3 and series["name"] == "0000001.h5"

    meta = client.get("/api/runs/1/images/2/metadata").json()
    assert meta["panel_size_fast_slow"] == [64, 64]
    assert meta["beam_center"] == [32, 32]  # no pyFAI calibration: image centre
    # Made the .nxs where the integrate job would, and read it
    assert (factory.root / "visit/raw_data/0000001/0000001.nxs").exists()
    assert meta["panel_distance_mm"] == 120 and meta["distance_source"] == "0000001.nxs"
    assert meta["beam_center_source"] == "0000001.nxs"
    assert meta["beam_energy_kev"] == pytest.approx(12.3984 / 1.2, rel=1e-4)
    assert meta["trusted_range_max"] == 65534 and meta["image_depth"] == 16

    r = client.get("/api/runs/1/images/2", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    import h5py
    import numpy as np

    with h5py.File(factory.root / "visit/raw_data/0000001/0000001.h5") as f:
        expected = f["R0001/scan_dat/raymx_data"][1]
    # TestClient decodes the gzip
    assert np.array_equal(np.frombuffer(r.content, "<u2").reshape(64, 64), expected)
    r = client.get("/api/runs/1/images/2", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in r.headers and len(r.content) == 64 * 64 * 2

    assert client.get("/api/runs/1/images/4").status_code == 404
    assert client.get("/api/runs/1/images/0/metadata").status_code == 404
    assert client.get("/api/runs/99/images").status_code == 404
    # Flagged as still being written: readable
    assert client.get("/api/runs/3/images").json()["frame_count"] == 3
    # A truncated copy isn't
    path = factory.root / "visit/raw_data/0000003/0000003.h5"
    path.write_bytes(path.read_bytes()[:2000])
    assert client.get("/api/runs/3/images").status_code == 409


def test_image_geometry_sources(app_client, factory):
    client, engine = app_client
    from pal.rayonix2nxs import main as rayonix2nxs

    def meta(run=1):
        r = client.get(f"/api/runs/{run}/images/1/metadata")
        assert r.status_code == 200, r.text
        return r.json()

    # An existing .nxs is used as it is
    raw = factory.root / "visit/raw_data/0000001/0000001.h5"
    rayonix2nxs(
        [str(raw), "-o", str(raw.with_suffix(".nxs")), "-d", "130", "-b", "20,21"]
    )
    m = meta()
    assert m["beam_center"] == [20, 21] and m["panel_distance_mm"] == 130
    assert m["distance_source"] == "0000001.nxs"

    # Not ready: no .nxs is made, the h5's values stand in
    m = meta(3)
    assert m["distance_source"] == "file header"
    assert m["beam_center_source"] == "image centre"
    assert not (factory.root / "visit/raw_data/0000003/0000003.nxs").exists()

    # The measured distance overrides the .nxs's, which stays the one file
    factory.write(nexus={"distance": {"1-": 147.5}})
    engine.step()
    m = meta()
    assert m["panel_distance_mm"] == 147.5 and m["distance_source"] == "nexus.distance"
    assert m["beam_center"] == [20, 21]
    assert m["beam_center_source"] == "0000001.nxs"
    assert [p.name for p in raw.parent.glob("*.nxs")] == ["0000001.nxs"]
    m = meta(3)
    assert m["panel_distance_mm"] == 147.5 and m["beam_center"] == [32, 32]

    # A .nxs older than its h5 is remade
    old = raw.stat().st_mtime - 10
    nxs = raw.with_suffix(".nxs")
    os.utime(nxs, (old, old))
    assert meta()["beam_center"] == [32, 32]
    assert nxs.stat().st_mtime > raw.stat().st_mtime

    # A refined geometry overrides both
    expt = factory.root / "refined.expt"
    panel = {
        "fast_axis": [1, 0, 0],
        "slow_axis": [0, -1, 0],
        "origin": [-10, 12, -100],
        "pixel_size": [0.5, 0.5],
        "image_size": [64, 64],
    }
    expt.write_text(
        json.dumps(
            {"detector": [{"panels": [panel]}], "beam": [{"direction": [0, 0, 1]}]}
        )
    )
    factory.write(geometry={"1-": str(expt)})
    engine.step()
    m = meta()
    assert m["panel_distance_mm"] == pytest.approx(100)
    assert m["beam_center"] == pytest.approx([20, 24]) and m["pixel_size"] == 0.5
    assert m["distance_source"] == m["beam_center_source"] == "refined refined.expt"

    # ...but must match the images
    panel["image_size"] = [128, 64]
    expt.write_text(json.dumps({"detector": [{"panels": [panel]}]}))
    r = client.get("/api/runs/1/images/1/metadata")
    assert r.status_code == 409 and "128x64" in r.text


def test_image_nexus_disabled(app_client, factory):
    client, engine = app_client
    factory.write(nexus={"enabled": False})
    engine.step()
    m = client.get("/api/runs/1/images/1/metadata").json()
    assert m["distance_source"] == "file header"
    assert not (factory.root / "visit/raw_data/0000001/0000001.nxs").exists()


def _write_mask(path, good, monkeypatch):
    """A DIALS .mask: a pickled 1-tuple of flex.bool, pickled here through
    stand-ins for scitbx's classes, as cctbx isn't installed."""
    import types

    module = types.ModuleType("scitbx_array_family_flex_ext")

    class grid:  # noqa: N801 - scitbx's name
        def __init__(self, *args):
            self.args = args

        def __reduce__(self):
            return (grid, self.args)

    class bool:  # noqa: A001, N801
        def __init__(self, state=None):
            self.state = state

        def __reduce__(self):
            return (bool, (), self.state)

    for cls in (grid, bool):
        cls.__module__ = module.__name__
        cls.__qualname__ = cls.__name__
        setattr(module, cls.__name__, cls)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    slow, fast = good.shape
    data = b"\x04\x00\xa4\x1f" + b"".join(b"1" if g else b"0" for g in good.flat)
    flags = bool((grid((0, 0), (slow, fast), True), data))
    path.write_bytes(pickle.dumps((flags,), protocol=5))


def test_image_mask(app_client, factory, monkeypatch):
    import numpy as np

    client, engine = app_client
    good = np.ones((64, 64), dtype=np.bool_)
    good[:4, :] = False
    good[10, 20] = False
    mask = factory.root / "test.mask"
    _write_mask(mask, good, monkeypatch)
    plain = np.frombuffer(client.get("/api/runs/1/images/1").content, "<u2")
    factory.write(mask={"1-": str(mask)})
    engine.step()

    assert client.get("/api/runs/1/images/1/metadata").json()["mask"] == str(mask)
    r = client.get("/api/runs/1/images/1")
    assert r.status_code == 200, r.text
    pixels = np.frombuffer(r.content, "<u2")
    masked = ~good.ravel()
    assert (pixels[masked] == 65535).all()
    assert np.array_equal(pixels[~masked], plain[~masked])

    # A mask for other images is refused
    _write_mask(mask, np.ones((32, 32), dtype=np.bool_), monkeypatch)
    r = client.get("/api/runs/1/images/1")
    assert r.status_code == 409 and "32x32" in r.text
    # As is anything but a flex.bool pickle
    mask.write_bytes(pickle.dumps(os.system, protocol=5))
    assert client.get("/api/runs/1/images/1").status_code == 409


def test_clear_failed_jobs(app_client):
    client, engine = app_client
    engine.scheduler.backend.fail_targets = {"run:1"}
    client.post("/api/annotate", json={"runs": "1", "sample": "cld"})
    client.post("/api/confirm", json={"runs": [1]})
    for _ in range(3):
        engine.scheduler.tick()
    (failed,) = client.get("/api/jobs?state=failed").json()
    assert failed["cleared_at"] is None

    r = client.post("/api/jobs/clear", json={"ids": [failed["id"]], "who": "me"})
    assert r.json() == {"changed": 1}
    assert client.get("/api/jobs?state=failed").json() == []
    (shown,) = client.get("/api/jobs?state=failed&include_cleared=true").json()
    assert shown["cleared_by"] == "me"

    client.post("/api/jobs/clear", json={"ids": [failed["id"]], "cleared": False})
    assert len(client.get("/api/jobs?state=failed").json()) == 1


def test_hold_and_release_a_job(app_client):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "1-2", "sample": "cld"})
    client.post("/api/confirm", json={"runs": [1, 2]})
    engine.scheduler.auto_create()
    first, second = engine.db.jobs(stage="integrate")

    # A running job can't be held
    engine.db.update_job(first["id"], state="running")
    r = client.post(f"/api/jobs/{first['id']}/hold", json={"who": "me"})
    assert r.status_code == 409 and "running" in r.json()["detail"]
    engine.db.update_job(first["id"], state="queued")

    # Hold it: it won't be submitted while held
    r = client.post(f"/api/jobs/{first['id']}/hold", json={"who": "me"})
    assert r.status_code == 200
    held = r.json()
    assert held["state"] == "held" and held["held_by"] == "me"
    assert held["held_at"] is not None
    engine.scheduler.tick()
    engine.scheduler.tick()
    (still,) = engine.db.jobs(stage="integrate", target=first["target"])
    assert still["state"] == "held"
    # It stays in the active list, as held, while the other run goes ahead
    active = {j["id"]: j["state"] for j in client.get("/api/jobs").json()}
    assert active[first["id"]] == "held"
    assert active[second["id"]] == "done"
    assert [j["id"] for j in client.get("/api/jobs?state=active").json()] == [
        first["id"]
    ]

    # Release it: it goes back to the queue and runs
    r = client.post(f"/api/jobs/{first['id']}/unhold", json={"who": "me"})
    assert r.status_code == 200 and r.json()["state"] == "queued"
    for _ in range(3):
        engine.scheduler.tick()
    assert engine.db.job(first["id"])["state"] == "done"

    # A terminal job can't be held or released; neither can a missing one
    assert client.post(f"/api/jobs/{first['id']}/hold", json={}).status_code == 409
    assert client.post(f"/api/jobs/{first['id']}/unhold", json={}).status_code == 409
    assert client.post("/api/jobs/9999/hold", json={}).status_code == 404

    # Bulk: holds the queued one, skips the running one, releases the held one
    engine.db.update_job(second["id"], state="running")
    r = client.post(
        "/api/jobs/hold", json={"ids": [first["id"], second["id"]], "who": "me"}
    )
    assert r.json() == {"changed": 0}  # done and running: nothing to hold
    engine.db.update_job(second["id"], state="queued")
    assert client.post(
        "/api/jobs/hold", json={"ids": [second["id"]], "who": "me"}
    ).json() == {"changed": 1}
    assert client.post(
        "/api/jobs/hold",
        json={"ids": [first["id"], second["id"]], "held": False, "who": "me"},
    ).json() == {"changed": 1}
    assert engine.db.job(second["id"])["state"] == "queued"
    assert engine.db.job(second["id"])["held_by"] is None


def test_promote_and_move_queued_jobs(app_client, monkeypatch):
    client, engine = app_client
    scheduler = engine.scheduler
    frontend = FakeBackend()
    monkeypatch.setattr(frontend, "name", "frontend")
    scheduler.frontend = frontend
    scheduler.config.backend.max_in_flight = 1
    client.post("/api/annotate", json={"runs": "1-2", "sample": "cld"})
    client.post("/api/confirm", json={"runs": [1, 2]})
    scheduler.auto_create()
    jobs = client.get("/api/jobs?stage=integrate").json()
    newest, oldest = sorted(jobs, key=lambda j: j["id"], reverse=True)
    queue = f"/api/jobs/{newest['id']}/queue"

    assert newest["queue_actions"] == ["promote", "move_to_frontend"]
    moved = client.post(queue, json={"action": "move_to_frontend"})
    assert moved.json()["queued_backend"] == "frontend"
    assert moved.json()["queue_actions"] == ["promote", "move_to_backend"]
    moved_back = client.post(queue, json={"action": "move_to_backend"})
    assert moved_back.json()["queued_backend"] == "fake"
    assert moved_back.json()["promoted_at"] is not None

    # A later promotion takes precedence, even if the other job was moved.
    promoted = client.post(
        f"/api/jobs/{oldest['id']}/queue", json={"action": "promote"}
    )
    assert promoted.status_code == 200
    assert scheduler.submit_queued() == 1
    assert engine.db.job(oldest["id"])["state"] == "submitted"
    assert engine.db.job(newest["id"])["state"] == "queued"

    # The default backend is full, but PAL can still take the moved job.
    assert client.post(queue, json={"action": "move_to_frontend"}).status_code == 200
    assert scheduler.submit_queued() == 1
    assert frontend.submitted[0]["id"] == newest["id"]
    assert engine.db.job(newest["id"])["backend"] == "frontend"
    assert client.post(queue, json={"action": "promote"}).status_code == 409


def test_boost_and_move_condor_job(app_client, monkeypatch):
    client, engine = app_client
    scheduler = engine.scheduler
    client.post("/api/annotate", json={"runs": "1", "sample": "cld"})
    client.post("/api/confirm", json={"runs": [1]})
    scheduler.auto_create()
    (job,) = client.get("/api/jobs?stage=integrate").json()
    jid = job["id"]
    queue = f"/api/jobs/{jid}/queue"
    scheduler.backend = CondorBackend(scheduler.config)
    frontend = FakeBackend()
    monkeypatch.setattr(frontend, "name", "frontend")
    scheduler.frontend = frontend
    engine.db.update_job(jid, state="submitted", backend="condor", backend_id="123.0")

    calls = []
    removal_confirmed = False
    priority_error = ""

    def command(args, **kwargs):
        calls.append(args)
        out = "Jobs matching constraint marked for removal" if removal_confirmed else ""
        error = priority_error if args[0] == "condor_prio" else ""
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr=error)

    monkeypatch.setattr("pal.jobs.subprocess.run", command)
    boost = client.post(queue, json={"action": "boost_condor"})
    assert boost.status_code == 200
    assert calls[-1] == ["condor_prio", "+10", "123.0"]
    priority_error = "Couldn't retrieve current priority for 123.0."
    assert client.post(queue, json={"action": "boost_condor"}).status_code == 502

    move = client.post(queue, json={"action": "move_to_frontend"})
    assert move.status_code == 502
    assert calls[-1][:2] == ["condor_rm", "-constraint"]
    assert "ClusterId == 123 && ProcId == 0 && JobStatus == 1" in calls[-1][2]
    assert "NumJobStarts == 0" in calls[-1][2]
    assert engine.db.job(jid)["state"] == "submitted"
    assert engine.db.job(jid)["backend_id"] == "123.0"

    removal_confirmed = True
    moved = client.post(queue, json={"action": "move_to_frontend"}).json()
    assert moved["id"] == jid and moved["input_hash"] == job["input_hash"]
    assert moved["state"] == "queued" and moved["queued_backend"] == "frontend"
    assert moved["backend_id"] is None and moved["promoted_at"] is not None


def _write_indexed(path, frames):
    """A minimal dials indexed.expt: one still per entry of `frames`, the first
    found by its scan (as for a .nxs), the rest by their imageset (as for CBF)."""
    path.parent.mkdir(parents=True)
    crystal = {
        "real_space_a": [80.0, 0.0, 0.0],
        "real_space_b": [0.0, 80.0, 0.0],
        "real_space_c": [0.0, 0.0, 40.0],
        "space_group_hall_symbol": " P 4nw 2abw",
    }
    experiments, imagesets, scans = [], [], []
    for i, frame in enumerate(frames):
        if i == 0:
            scans.append({"image_range": [frame, frame]})
            imagesets.append({"single_file_indices": list(range(1000))})
            experiments.append({"scan": 0, "imageset": 0, "crystal": i})
        else:
            imagesets.append({"single_file_indices": [frame - 1]})
            experiments.append({"imageset": len(imagesets) - 1, "crystal": i})
    path.write_text(
        json.dumps(
            {
                "experiment": experiments,
                "imageset": imagesets,
                "scan": scans,
                "crystal": [crystal] * len(frames),
            }
        )
    )


def test_indexed_frames(app_client, factory):
    client, engine = app_client
    assert client.get("/api/runs/1/images/indexed").json() == {
        "run": 1,
        "job_id": None,
        "frames": [],
    }
    assert client.get("/api/runs/99/images/indexed").status_code == 404

    workdir = factory.root / "job1"
    _write_indexed(workdir / "batch_1/indexed.expt", [877, 3, 3])
    _write_indexed(workdir / "batch_2/indexed.expt", [12])
    job_id = engine.db.create_job(
        stage="integrate",
        target="run:1",
        approach="default-v1",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir=str(workdir),
    )
    # Not finished yet
    assert client.get("/api/runs/1/images/indexed").json()["job_id"] is None
    engine.db.update_job(job_id, state="done", exit_code=0)
    result = client.get("/api/runs/1/images/indexed").json()
    assert result["job_id"] == job_id
    assert [(f["frame"], len(f["lattices"])) for f in result["frames"]] == [
        (3, 2),
        (12, 1),
        (877, 1),
    ]
    lattice = result["frames"][0]["lattices"][0]
    assert lattice["unit_cell"] == [80.0, 80.0, 40.0, 90.0, 90.0, 90.0]
    assert lattice["space_group"] == "P 43 21 2"


def test_open_ended_runs(app_client):
    client, engine = app_client
    r = client.post("/api/mark", json={"runs": "1, 3-", "mark": "bad"})
    assert r.json()["runs"] == [1, 3]
    r = client.post("/api/unconfirm", json={"runs": "9-"})
    assert r.status_code == 400 and "No runs seen from 9" in r.text
    assert (
        client.post("/api/annotate", json={"runs": "", "chip": "c"}).status_code == 400
    )


def test_annotating_an_open_range_annotates_new_runs(app_client):
    client, engine = app_client
    assert client.get("/api/auto-annotation").json()["active"] is None
    # A closed range doesn't
    client.post("/api/annotate", json={"runs": "1-3", "chip": "a"})
    assert client.get("/api/auto-annotation").json()["active"] is None

    r = client.post(
        "/api/annotate",
        json={
            "runs": "2-",
            "sample": "cld",
            "add_tags": ["t"],
            "clear": ["chip"],
            "who": "me",
        },
    )
    assert r.json() == {"runs": [2, 3], "auto": True}
    assert engine.db.run(1)["chip"] == "a" and engine.db.run(2)["chip"] is None
    status = client.get("/api/auto-annotation").json()
    active = status["active"]
    assert active["from_run"] == 2 and active["sample"] == "cld"
    assert active["add_tags"] == ["t"] and active["clear"] == ["chip"]
    assert active["created_by"] == "me" and active["runs"] == []
    assert status["expiry"]["deadline"] > time.time()

    with engine.db.connect() as conn:
        conn.execute("INSERT INTO runs(run, first_seen) VALUES (4, ?)", (time.time(),))
    engine.step()
    assert engine.db.run(4)["sample"] == "cld"
    assert client.get("/api/auto-annotation").json()["active"]["runs"] == [4]

    # A second open range adds to it, not replaces it
    client.post("/api/annotate", json={"runs": "3-", "remove_tags": ["u"]})
    active = client.get("/api/auto-annotation").json()["active"]
    assert active["from_run"] == 3 and active["sample"] == "cld"
    assert active["add_tags"] == ["t"] and active["remove_tags"] == ["u"]

    status = client.post("/api/auto-annotation/stop", json={"who": "you"}).json()
    assert status["active"] is None
    assert status["last"]["end_reason"] == "stopped"
    assert status["last"]["ended_by"] == "you"

    # Ahead of the runs: nothing yet, but new ones from 50 on will be
    r = client.post("/api/annotate", json={"runs": "50-", "chip": "z"})
    assert r.json() == {"runs": [], "auto": True}


def test_stopping_an_auto_annotation_at_closes_its_range(app_client):
    client, engine = app_client
    client.post(
        "/api/annotate",
        json={"runs": "2-", "sample": "cld", "add_tags": ["t"], "who": "me"},
    )
    with engine.db.connect() as conn:
        conn.execute("INSERT INTO runs(run, first_seen) VALUES (4, ?)", (time.time(),))
    engine.step()
    assert client.get("/api/auto-annotation").json()["active"]["runs"] == [4]

    # Stop at 4: the rule applies to the runs 2-4, and the autolabel is dropped
    status = client.post(
        "/api/auto-annotation/stop-at", json={"who": "you", "at": 4}
    ).json()
    assert status["active"] is None
    assert status["last"]["end_reason"] == "stopped"
    assert status["last"]["ended_by"] == "you"
    for run in (2, 3, 4):
        assert engine.db.run(run)["sample"] == "cld"
        assert "t" in (engine.db.run(run)["tags"] or [])

    # A run after the closed end gets nothing
    with engine.db.connect() as conn:
        conn.execute("INSERT INTO runs(run, first_seen) VALUES (5, ?)", (time.time(),))
    engine.step()
    assert engine.db.run(5)["sample"] is None

    # Refused before the rule's start, and with nothing active
    client.post("/api/annotate", json={"runs": "6-", "chip": "z"})
    assert (
        client.post("/api/auto-annotation/stop-at", json={"at": 5}).status_code == 400
    )
    assert client.get("/api/auto-annotation").json()["active"] is not None
    client.post("/api/auto-annotation/stop", json={})
    assert (
        client.post("/api/auto-annotation/stop-at", json={"at": 99}).status_code == 409
    )


def test_annotating_runs_not_seen_yet(app_client):
    """A single annotation can cover both observed runs and future runs."""
    client, engine = app_client
    r = client.post("/api/annotate", json={"runs": "2-6", "sample": "cld", "chip": "x"})
    assert r.json()["runs"] == [2, 3, 4, 5, 6] and not r.json()["auto"]
    assert engine.db.run(5) is None
    with engine.db.connect() as conn:
        conn.execute("INSERT INTO runs(run, first_seen) VALUES (5, ?)", (time.time(),))
    run = engine.db.run(5)
    assert run["sample"] == "cld" and run["chip"] == "x"
    assert [r["run"] for r in client.get("/api/runs").json() if r["chip"] == "x"] == [
        6,
        5,
        4,
        3,
        2,
    ]


def test_api_shows_each_integration_and_pins(app_client, factory):
    client, engine = app_client
    # A trial dataset with another approach, added after run 1 is integrated
    client.post("/api/annotate", json={"runs": "1", "sample": "cld", "tags": ["A"]})
    client.post("/api/confirm", json={"runs": [1]})
    for _ in range(5):
        engine.scheduler.tick()

    page = client.get("/api/config/datasets").json()
    stages = {c["stage"]: c for c in page["stages"]}
    assert list(stages) == ["integrate", "reduce"]  # xes isn't enabled
    assert stages["integrate"]["current"] == "default-v1"
    assert "default-v1" in stages["integrate"]["available"]
    commit = lambda p: client.post(  # noqa: E731
        "/api/config/commit",
        json={"new_text": p["new_text"], "base_hash": p["base_hash"]},
    )
    p = client.post(
        "/api/config/approaches/preview",
        json={
            "base_hash": _base(engine),
            "stage": "integrate",
            "name": "v2",
            "extends": "default-v1",
            "params": "extra_args: [x=1]",
        },
    ).json()
    assert commit(p).status_code == 200
    p = client.post(
        "/api/config/datasets/preview",
        json={
            "base_hash": _base(engine),
            "name": "trial",
            "sample": "cld",
            "runs": "1",
            "approaches": {"integrate": "v2", "reduce": ""},
        },
    ).json()
    assert "approaches: {integrate: v2}" in p["new_text"]
    assert [c["target"] for c in p["impact"]["rerun"]["integrate"]] == ["run:1@v2"]
    assert commit(p).status_code == 200
    engine.step()  # reloads the config

    (run1,) = [r for r in client.get("/api/runs").json() if r["run"] == 1]
    assert [(i["approach"], i["status"]) for i in run1["integrations"]] == [
        ("default-v1", "done"),
        ("v2", "stale"),
    ]
    first, second = run1["integrations"]
    assert first["latest_done"]["stats"] and second["latest_done"] is None
    trial = next(d for d in client.get("/api/datasets").json() if d["name"] == "trial")
    assert trial["stale"] == ["run:1@v2"]
    detail = client.get("/api/runs/1").json()
    assert [i["state"]["target"] for i in detail["integrations"]] == [
        "run:1",
        "run:1@v2",
    ]
    out = client.post(
        "/api/resubmit", json={"stage": "integrate", "runs": "1", "who": "t"}
    ).json()["outcome"]
    assert out["run:1"].startswith("already done")
    assert out["run:1@v2"].startswith("queued")


def test_dataset_primary_target(app_client):
    client, engine = app_client
    url = "/api/config/datasets/preview"
    dataset = {"original": "cld_a", "name": "cld_a", "sample": "cld", "tags": "A"}

    def primary():
        cards = client.get("/api/datasets").json()
        return next(d["rule"]["primary"] for d in cards if d["name"] == "cld_a")

    assert primary() is False
    for fields, expected in [
        ({"primary": True}, True),
        ({}, True),
        ({"primary": False}, False),
    ]:
        response = client.post(
            url, json={**dataset, **fields, "base_hash": _base(engine)}
        )
        assert response.status_code == 200
        preview = response.json()
        assert preview["impact"]["empty"]
        assert ("primary: true" in preview["new_text"]) is expected
        response = client.post(
            "/api/config/commit",
            json={k: preview[k] for k in ("new_text", "base_hash", "message")},
        )
        assert response.status_code == 200
        assert primary() is expected
        rows = client.get("/api/config/datasets").json()["rows"]
        assert (
            next(d["rule"]["primary"] for d in rows if d["name"] == "cld_a") is expected
        )

    response = client.post(
        url, json={"name": "all", "primary": True, "base_hash": _base(engine)}
    )
    assert response.status_code == 400


def test_dataset_favorites_sync_by_name(app_client):
    client, engine = app_client
    endpoint = "/api/datasets/favorites"
    config_hash = _base(engine)

    def read(who):
        response = client.get(endpoint, params={"who": who})
        assert response.status_code == 200, response.text
        return response.json()["names"]

    def update(who, **body):
        response = client.put(endpoint, json={"who": who, **body})
        assert response.status_code == 200, response.text
        return response.json()["names"]

    assert read("Alice") == []
    assert update(" Alice ", imported=["cld_a", "removed"]) == ["cld_a"]
    assert read("Alice") == ["cld_a"]
    assert read("Bob") == []
    assert read("alice") == []
    version = engine.db.version()
    assert update("Alice", imported=["cld_a"]) == ["cld_a"]
    assert engine.db.version() == version
    assert update("Alice", changes={"cld_a": False}) == []
    assert update("Alice", imported=["cld_a"]) == []
    assert update("Alice", changes={"cld_a": True}) == ["cld_a"]
    assert _base(engine) == config_hash
    assert client.get(endpoint, params={"who": " "}).status_code == 400

    preview = client.post(
        "/api/config/datasets/preview",
        json={
            "base_hash": config_hash,
            "original": "cld_a",
            "name": "renamed",
            "sample": "cld",
            "tags": "A",
        },
    )
    assert preview.status_code == 200, preview.text
    response = client.post(
        "/api/config/commit", json={**preview.json(), "who": "Alice"}
    )
    assert response.status_code == 200, response.text
    assert read("Alice") == ["renamed"]


def test_dataset_note(app_client):
    client, engine = app_client
    r = client.post(
        "/api/datasets/cld_a/note", json={"note": "first chip was dry", "who": "me"}
    )
    assert r.status_code == 200
    assert engine.config.datasets["cld_a"].note == "first chip was dry"
    (dataset,) = [d for d in client.get("/api/datasets").json() if d["name"] == "cld_a"]
    assert dataset["rule"]["note"] == "first chip was dry"
    assert engine.db.config_edits()[0]["message"] == "Note on dataset cld_a"
    # Several lines are a YAML block; the rule is untouched
    client.post("/api/datasets/cld_a/note", json={"note": "line one\nline two"})
    text = engine.editor.read()[0]
    assert "note: |-\n      line one\n      line two" in text
    assert engine.config.datasets["cld_a"].tags == ["A"]
    # Editing the rule keeps it; empty removes it
    preview = client.post(
        "/api/config/datasets/preview",
        json={
            "base_hash": _base(engine),
            "original": "cld_a",
            "name": "cld_a",
            "sample": "cld",
            "tags": "A",
            "note": "line one\nline two",
        },
    ).json()
    assert "note: |-\n      line one\n      line two" in preview["new_text"]
    assert not any("note" in line for line in preview["diff"])
    client.post("/api/datasets/cld_a/note", json={"note": "  "})
    assert engine.config.datasets["cld_a"].note is None
    assert client.post("/api/datasets/nope/note", json={"note": "x"}).status_code == 400


def test_approach_note(app_client):
    client, engine = app_client
    preview = client.post(
        "/api/config/approaches/preview",
        json={
            "base_hash": _base(engine),
            "stage": "integrate",
            "name": "tuned-v2",
            "extends": "default-v1",
            "note": "smaller spots",
            "params": "extra_args: [min_spot_size=3]",
        },
    ).json()
    client.post(
        "/api/config/commit",
        json={"new_text": preview["new_text"], "base_hash": preview["base_hash"]},
    )
    _, tuned = engine.config.approach("integrate", "tuned-v2")
    assert tuned.note == "smaller spots"
    fingerprint = tuned.fingerprint()

    def item(name: str) -> dict:
        stages = client.get("/api/config/approaches").json()["stages"]
        (integrate,) = [s for s in stages if s["stage"] == "integrate"]
        return next(i for i in integrate["items"] if i["name"] == name)

    # Built-in notes aren't inherited
    assert item("tuned-v2")["note"] == "smaller spots"
    assert item("default-v1")["note"]
    # A note is saved straight away and changes no fingerprint
    r = client.post(
        "/api/config/approaches/note",
        json={"stage": "integrate", "name": "tuned-v2", "note": "a\nb", "who": "me"},
    )
    assert r.status_code == 200
    assert "note: |-\n" in engine.editor.read()[0]
    assert item("tuned-v2")["note"] == "a\nb"
    assert item("tuned-v2")["fingerprint"] == fingerprint
    assert (
        engine.db.config_edits()[0]["message"] == "Note on integrate approach tuned-v2"
    )
    # Editing the approach without a note keeps it
    preview = client.post(
        "/api/config/approaches/preview",
        json={
            "base_hash": _base(engine),
            "stage": "integrate",
            "original": "tuned-v2",
            "name": "tuned-v2",
            "params": "extra_args: [min_spot_size=4]",
        },
    ).json()
    assert "note: |-" in preview["new_text"]
    client.post(
        "/api/config/approaches/note",
        json={"stage": "integrate", "name": "tuned-v2", "note": ""},
    )
    assert item("tuned-v2")["note"] is None
    r = client.post(
        "/api/config/approaches/note",
        json={"stage": "integrate", "name": "default-v1", "note": "x"},
    )
    assert r.status_code == 400


def test_range_table_new_row_cuts_back(app_client):
    client, engine = app_client

    def save(rows, added=()):
        preview = client.post(
            "/api/config/ranges/distance/preview",
            json={"base_hash": _base(engine), "rows": rows, "added": list(added)},
        )
        if preview.status_code != 200:
            return preview
        p = preview.json()
        client.post(
            "/api/config/commit",
            json={"new_text": p["new_text"], "base_hash": p["base_hash"]},
        )
        return preview

    save([], [["1-", "150"]])
    # A new open range cuts back the one before it; a closed one splits it
    r = save([["1-", "150"]], [["5-", "147.5"]]).json()
    assert r["message"] == "Use 147.5 mm as distance for runs 5 onwards"
    assert engine.config.nexus.distance == {"1-4": 150, "5-": 147.5}
    save([["1-4", "150"], ["5-", "147.5"]], [["7-8", "149"]])
    assert engine.config.nexus.distance == {
        "1-4": 150,
        "5-6": 147.5,
        "7-8": 149,
        "9-": 147.5,
    }
    # Several new open ranges go in by first run, whatever the table order
    # (new rows are added on top), each ending where the next starts
    save([["1-", "150"]], [["100-", "147"], ["10-", "148"]])
    assert engine.config.nexus.distance == {"1-9": 150, "10-99": 148, "100-": 147}
    # Overlaps among the edited rows themselves are still refused
    r = save([["1-4", "150"], ["3-", "147.5"]])
    assert r.status_code == 400
    r = save([["1-", "150"]], [["5-", ""]])
    assert r.status_code == 400 and "needs both" in r.json()["detail"][0]


def test_quiet_running_job_is_suspect(app_client, tmp_path):
    client, engine = app_client
    workdirs = []
    for n in (1, 2):
        workdir = tmp_path / f"job{n}"
        workdir.mkdir()
        (workdir / "job.log").write_text("working\n")
        workdirs.append(workdir)
        job_id = engine.db.create_job(
            stage="reduce",
            target=f"dataset:d{n}",
            approach="default-v1",
            fingerprint="f",
            input_hash=f"h{n}",
            inputs={},
            workdir=str(workdir),
        )
        engine.db.update_job(job_id, state="running", started_at=time.time())
    # Job 1's log was last written two hours ago, job 2's just now
    old = time.time() - 7200
    os.utime(workdirs[0] / "job.log", (old, old))

    jobs = {j["target"]: j for j in client.get("/api/jobs?state=running").json()}
    assert jobs["dataset:d1"]["suspect"] is True
    assert jobs["dataset:d1"]["last_output"] == pytest.approx(old)
    assert jobs["dataset:d2"]["suspect"] is False

    notes = client.get("/api/notifications").json()
    assert [n["job_id"] for n in notes] == [jobs["dataset:d1"]["id"]]
    assert "may be stuck" in notes[0]["title"] and "2.0 h" in notes[0]["text"]

    # Output again: no longer suspect, and the notification goes
    os.utime(workdirs[0] / "job.log")
    assert client.get("/api/notifications").json() == []
    # Only running jobs are judged
    engine.db.update_job(jobs["dataset:d1"]["id"], state="failed")
    os.utime(workdirs[0] / "job.log", (old, old))
    job = client.get(f"/api/jobs/{jobs['dataset:d1']['id']}").json()
    assert job["suspect"] is False and job["last_output"] is None


def test_notifications_held_jobs_and_events(app_client, tmp_path):
    client, engine = app_client
    job_id = engine.db.create_job(
        stage="integrate",
        target="run:1",
        approach="default-v1",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir=str(tmp_path / "job"),
    )
    engine.db.update_job(
        job_id, state="held", submitted_at=time.time(), message="memory exceeded"
    )
    # An event, posted twice under one key: kept once
    assert engine.db.notify(
        "success", "Reduce done: x/y", "fine", key="k", link="/datasets/x%2Fy"
    )
    assert not engine.db.notify("success", "again", key="k")

    notes = client.get("/api/notifications").json()
    by_id = {n["id"]: n for n in notes}
    held = by_id[f"held:{job_id}"]
    assert held["severity"] == "warning" and "memory exceeded" in held["text"]
    assert held["job_id"] == job_id and held["link"] == "/jobs?state=held"
    (event,) = [n for n in notes if n["id"].startswith("event:")]
    assert event["title"] == "Reduce done: x/y" and event["link"] == "/datasets/x%2Fy"

    # A condition goes when it stops applying; an event stays
    engine.db.update_job(job_id, state="queued")
    assert [n["id"] for n in client.get("/api/notifications").json()] == [event["id"]]


def test_dataset_space_group_override_warns_before_save(app_client):
    client, engine = app_client
    engine.db.annotate([1, 2], {"sample": "ctxm"})
    engine.db.confirm([1, 2], "test")
    body = {"sample": "ctxm", "space_group": "P222"}
    match = client.post("/api/config/datasets/match", json=body)
    assert match.status_code == 200
    (warning,) = match.json()["reintegration"]
    assert "Reintegration required for 1-2" in warning
    assert "allows reflections excluded" in warning

    response = client.post(
        "/api/config/datasets/preview",
        json={**body, "base_hash": _base(engine), "name": "trial"},
    )
    assert response.status_code == 200
    preview = response.json()
    assert "space_group: P222" in preview["new_text"]
    assert len(preview["impact"]["rerun"]["integrate"]) == 2
    assert all("P222" in c["target"] for c in preview["impact"]["rerun"]["integrate"])

    invalid = client.post(
        "/api/config/datasets/preview",
        json={
            **body,
            "unit_cell": "40, 41, 42, 80, 90, 90",
            "base_hash": _base(engine),
            "name": "trial",
        },
    )
    assert invalid.status_code == 400
    assert "angles 90" in str(invalid.json()["detail"])


def test_locked_runs_refuse_metadata_changes(app_client, factory):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "5-", "chip": "z"})
    assert client.get("/api/auto-annotation").json()["active"] is not None

    r = client.post("/api/config/runs-locked", json={"locked": True, "who": "me"})
    assert r.status_code == 200, r.text
    assert "runs_locked: true" in factory.path.read_text()
    assert client.get("/api/status").json()["runs_locked"] is True
    assert client.get("/api/config").json()["features"]["runs_locked"] is True
    # Locking ends the auto-annotation
    last = client.get("/api/auto-annotation").json()["last"]
    assert last["end_reason"] == "runs locked" and last["ended_by"] == "me"

    for path, body in [
        ("/api/annotate", {"runs": "2", "chip": "a"}),
        ("/api/mark", {"runs": "2", "mark": "bad"}),
        ("/api/confirm", {"runs": [2]}),
        ("/api/unconfirm", {"runs": "2"}),
        ("/api/pending/apply-suggestions", {}),
        ("/api/auto-annotation/stop-at", {"at": 5}),
    ]:
        r = client.post(path, json=body)
        assert r.status_code == 409, (path, r.text)
    row = engine.db.run(2)
    assert row["chip"] is None and not row["bad"] and row["confirmed_at"] is None

    client.post("/api/config/runs-locked", json={"locked": False})
    assert "runs_locked" not in factory.path.read_text()
    assert (
        client.post("/api/annotate", json={"runs": "2", "chip": "a"}).status_code == 200
    )


def test_locked_runs_end_an_auto_annotation_on_the_next_pass(app_client, factory):
    client, engine = app_client
    client.post("/api/annotate", json={"runs": "5-", "chip": "z"})
    factory.write(server={**factory.data["server"], "runs_locked": True})
    engine.maybe_reload(force=True)
    with engine.db.connect() as conn:
        conn.execute("INSERT INTO runs(run, first_seen) VALUES (5, ?)", (time.time(),))
    engine._last_scan_pass = None
    engine.step()
    assert engine.db.run(5)["chip"] is None
    last = client.get("/api/auto-annotation").json()["last"]
    assert last["end_reason"] == "runs locked"
