"""XES calibration: made from a foil run on request, applied from a run on."""

import pytest
from conftest import CALIBRATED_TOML, FakeBackend
from fastapi.testclient import TestClient
from test_xes import run_until_idle, setup, xes_config

from pal.jobs import render_script
from pal.pipeline import Unresolvable, plan_xes_calibrate, previous_xes_calibration
from pal.web.app import create_app
from pal.xes import (
    CalibrationRoi,
    lost_crystals,
    match_previous,
    row_offset,
    row_shift,
)

PREVIOUS_TOML = """merge_step_ev = 0.25

[[roi]]
name = "FeKa_y61"
element = "Fe"
emission = "Ka"
y = [52, 70]
x = [138, 561]
enabled = true

[roi.calibration]
reflection = "Si(333)"

[[roi]]
name = "FeKb_y111"
element = "Fe"
emission = "Kb"
y = [109, 115]
x = [480, 1024]
enabled = true
"""


def test_script(factory, db, clock):
    config, _, _ = setup(factory, db, clock, [1])
    plan = plan_xes_calibrate(config, db, 1, {"find_rois": True, "element": "Mn"})
    script = render_script(config, plan)
    assert '"/opt/xes/bin/xes" find-rois' in script
    assert "--element Mn -o xes.toml --out out" in script
    assert "sum " in script and "-c previous.toml -o out/previous" in script
    assert "-c xes.toml --out out" in script
    # Without finding them, the previous calibration's crystals are refitted
    plan = plan_xes_calibrate(config, db, 1, {"find_rois": False})
    script = render_script(config, plan)
    assert "find-rois" not in script and "cp previous.toml xes.toml" in script
    assert plan.inputs == {
        "calibrate": {"find_rois": False, "element": "Fe"},
        "xes_version": None,
    }


def test_needs_a_start(factory, db, clock):
    config, _, _ = setup(factory, db, clock, [1], calibration={"5-": "x.toml"})
    # The first range after the run is the nearest there is
    assert str(previous_xes_calibration(config, 1)) == "x.toml"
    config.xes.calibration = {}
    with pytest.raises(Unresolvable, match="no previous calibration"):
        plan_xes_calibrate(config, db, 1)
    plan_xes_calibrate(config, db, 1, {"find_rois": True})
    with pytest.raises(Unresolvable, match="not an element"):
        plan_xes_calibrate(config, db, 1, {"find_rois": True, "element": "fe;rm"})


def test_previous_is_the_nearest_before(factory, db, clock):
    root = factory.root
    calibration = {"1-3": str(root / "a.toml"), "8-": str(root / "b.toml")}
    config, _, _ = setup(factory, db, clock, [1], calibration=calibration)
    assert previous_xes_calibration(config, 2) == root / "a.toml"
    assert previous_xes_calibration(config, 5) == root / "a.toml"
    assert previous_xes_calibration(config, 9) == root / "b.toml"


def test_never_automatic(factory, db, clock):
    _, scheduler, _ = setup(factory, db, clock, [1, 2])
    run_until_idle(scheduler)
    assert db.jobs(stage="xes_calibrate") == []


def test_calibrate_and_apply(factory, clock):
    xes_config(factory)
    (factory.root / "xes156.toml").write_text(PREVIOUS_TOML)
    for run in (1, 2, 3):
        factory.add_run(run, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    with TestClient(app) as client:
        r = client.post("/api/xes/calibrate", json={"run": 3, "who": "alice"}).json()
        job_id = r["job_id"]
        assert r["outcome"] == f"queued (job {job_id})"
        for _ in range(3):
            engine.scheduler.tick()
        job = engine.db.job(job_id)
        assert job["state"] == "done", job["message"]
        assert job["requested_by"] == "alice"
        assert job["stats"]["calibrated"] == 1 and job["stats"]["lines"] == {"FeKa": 1}
        # The same request again is the same calibration
        again = client.post("/api/xes/calibrate", json={"run": 3}).json()
        assert again == {"job_id": job_id, "outcome": f"already done (job {job_id})"}

        detail = client.get(f"/api/xes/calibrations/{job_id}").json()
        assert detail["run"] == 3 and not detail["find_rois"]
        assert detail["previous"] == str(factory.root / "xes156.toml")
        assert detail["images"] == ["calibration", "spectra", "previous"]
        ka, kb = detail["rois"]
        assert ka["previous"] == "FeKa_y61" and ka["calibrated"]
        # Refitted crystals are where they were: no drift to report
        assert ka["shift_y"] is None and detail["offset_rows"] is None
        assert kb["previous"] is None and not kb["enabled"]
        # FeKb_y111 wasn't calibrated before either, so isn't lost
        assert detail["lost"] == []
        assert detail["applied"] == []

        image = client.get(f"/api/xes/calibrations/{job_id}/images/spectra")
        assert image.status_code == 200 and image.headers["content-type"] == (
            "image/png"
        )
        assert (
            client.get(f"/api/xes/calibrations/{job_id}/images/rois").status_code == 404
        )

        page = client.get("/api/xes/calibrations").json()
        assert [j["id"] for j in page["jobs"]] == [job_id]
        assert [(t["range"], t["job_id"]) for t in page["table"]] == [("1-", None)]

        base = client.get("/api/config/ranges/xes_calibration").json()["base_hash"]
        preview = client.post(
            f"/api/xes/calibrations/{job_id}/apply/preview",
            json={"base_hash": base, "start": 3},
        ).json()
        assert preview["message"] == (
            f"Use the XES calibration from run 3 (job {job_id}) for runs 3 onwards"
        )
        copy = engine.config.visit.proc_path() / "calibration"
        copy = copy / f"xes_0000003_job{job_id}.toml"
        assert copy.read_text() == CALIBRATED_TOML
        assert any(line.startswith("+    1-2:") for line in preview["diff"])
        assert any(line.startswith("+    3-:") for line in preview["diff"])
        stale = {c["target"] for c in preview["impact"]["rerun"]["xes"]}
        assert stale == {"run:3"}
        r = client.post(
            "/api/config/commit",
            json={
                "new_text": preview["new_text"],
                "base_hash": preview["base_hash"],
                "message": preview["message"],
                "who": "alice",
            },
        )
        assert r.status_code == 200
        engine.maybe_reload(force=True)
        assert engine.config.xes_calibration_for(3) == copy
        detail = client.get(f"/api/xes/calibrations/{job_id}").json()
        assert detail["applied"] == ["3-"]
        page = client.get("/api/xes/calibrations").json()
        assert [(t["range"], t["job_id"]) for t in page["table"]] == [
            ("1-2", None),
            ("3-", job_id),
        ]


def test_apply_needs_a_done_job(factory, clock):
    xes_config(factory)
    factory.add_run(1, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    with TestClient(app) as client:
        r = client.post(
            "/api/xes/calibrations/99/apply/preview",
            json={"base_hash": "x", "start": 1},
        )
        assert r.status_code == 404


def roi(name, y, calibrated=True, enabled=True):
    element, line = name[:2], name[2:4]
    return CalibrationRoi(name, element, line, y, (0, 100), enabled, calibrated)


def test_drift_is_one_offset():
    """As run 365 against xes156.toml: every crystal 15-20 rows lower,
    further than a crystal is tall, so overlap alone would pair FeKb_y96 with
    the FeKb_y96 before it, not the FeKb_y111 it is."""
    previous = [
        roi("FeKa_y61", (52, 70)),
        roi("FeKb_y96", (91, 99), calibrated=False, enabled=False),
        roi("FeKb_y111", (109, 115)),
        roi("FeKb_y152", (142, 155)),
        roi("FeKb_y186", (182, 196)),
        roi("FeKa_y218", (209, 227)),
    ]
    found = [
        roi("FeKa_y46", (37, 56)),
        roi("FeKb_y77", (71, 81), calibrated=False, enabled=False),
        roi("FeKb_y96", (94, 101)),
        roi("FeKb_y132", (122, 134)),
        roi("FeKb_y168", (164, 181)),
        roi("FeKa_y205", (193, 212), calibrated=False),
    ]
    offset = row_offset(found, previous)
    assert offset is not None and -16 <= offset <= -15
    matches = match_previous(found, previous, offset)
    assert [m.name if m else None for m in matches] == [
        "FeKa_y61",
        "FeKb_y96",
        "FeKb_y111",
        "FeKb_y152",
        "FeKb_y186",
        "FeKa_y218",
    ]
    assert row_shift(found[0], previous[0]) == -14.5
    # FeKa_y218 was found, but its fit failed
    assert lost_crystals(found, previous, matches) == ["FeKa_y218"]
    # Refitted where they were, the ones whose fit now fails are lost
    refit = [roi(p.name, p.y, calibrated=p.calibrated) for p in previous]
    refit[0] = roi("FeKa_y61", (52, 70), calibrated=False)
    assert lost_crystals(refit, previous, match_previous(refit, previous)) == [
        "FeKa_y61"
    ]
