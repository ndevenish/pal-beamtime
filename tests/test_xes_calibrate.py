"""XES calibration: made from a foil run on request, applied from a run on."""

from pathlib import Path

import pytest
from conftest import CALIBRATED_TOML, FakeBackend
from fastapi.testclient import TestClient
from test_xes import run_until_idle, setup, xes_config

from pal.config_edit import remove_ranges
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
    assert previous_xes_calibration(config, 1) == factory.root / "x.toml"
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


def test_a_request_jumps_the_queue_and_starts_now(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    config.backend.max_in_flight = 1
    scheduler.auto_create()  # the runs' xes jobs, queued and waiting
    assert [j["stage"] for j in db.jobs(states=("queued",))] == ["xes", "xes"]
    job_id, outcome = scheduler.request_calibration(
        1, {"find_rois": True, "element": "Fe"}, "alice"
    )
    assert outcome == f"queued (job {job_id})"
    job = db.job(job_id)
    # A request is a person's: it is promoted, and the queue is submitted at once
    assert job["promoted_at"] is not None and job["state"] == "submitted"
    # It took the one slot; the xes jobs wait behind it
    assert db.count_active() == 1
    assert [j["stage"] for j in db.jobs(states=("queued",))] == ["xes", "xes"]
    assert [j["id"] for j in backend.submitted] == [job_id]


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


def test_replace_calibrations_previews_and_saves_one_range_edit(factory, clock):
    first = factory.root / "xes156.toml"
    later = factory.root / "xes300.toml"
    xes_config(factory, {"1-9": str(first), "10-19": str(later), "25-": str(first)})
    for run in (3, 5, 10, 27):
        factory.add_run(run, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    with TestClient(app) as client:

        def calibrate(run, **options):
            response = client.post("/api/xes/calibrate", json={"run": run, **options})
            assert response.status_code == 200, response.text
            return response.json()["job_id"]

        job3, job5, job10, job27 = (calibrate(run) for run in (3, 5, 10, 27))
        alternate5 = calibrate(5, find_rois=True)
        for _ in range(3):
            engine.scheduler.tick()

        page = client.get("/api/xes/calibrations").json()
        endpoint = "/api/xes/calibrations/replace/preview"

        def replace(*jobs, base_hash=page["base_hash"]):
            return client.post(endpoint, json={"base_hash": base_hash, "job_ids": jobs})

        assert replace(job3, base_hash="stale").status_code == 409
        ambiguous = replace(job5, alternate5)
        assert ambiguous.status_code == 400
        assert "Select only one calibration for run 5" in ambiguous.text

        response = replace(job27, job10, job5, job3)
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["message"] == "Replace 4 XES calibrations"
        assert client.get("/api/xes/calibrations").json()["table"] == page["table"]
        assert (
            client.post(
                "/api/config/commit", json={**preview, "who": "alice"}
            ).status_code
            == 200
        )

        table = client.get("/api/xes/calibrations").json()["table"]
        assert [(row["range"], row["job_id"]) for row in table] == [
            ("1-2", None),
            ("3-4", job3),
            ("5-9", job5),
            ("10-24", job10),
            ("25-26", None),
            ("27-", job27),
        ]
        assert all(row["exists"] for row in table)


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


def test_remove_ranges_previous_carries_on():
    rows = [("1-9", "a"), ("10-19", "b"), ("20-", "c")]
    assert remove_ranges(rows, "b") == [("1-19", "a"), ("20-", "c")]
    assert remove_ranges(rows, "c") == [("1-9", "a"), ("10-", "b")]
    # The first: the next one starts earlier instead
    assert remove_ranges(rows, "a") == [("1-19", "b"), ("20-", "c")]
    # Not meeting: a gap
    assert remove_ranges([("1-5", "a"), ("10-", "b")], "b") == [("1-5", "a")]
    assert remove_ranges([("1-", "a")], "a") == []


def test_foil_runs_and_drop(factory, clock):
    xes_config(factory)
    (factory.root / "xes156.toml").write_text(PREVIOUS_TOML)
    for run in (1, 2, 3, 4, 5):
        factory.add_run(run, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    engine.db.annotate([2, 4], {}, add_tags=["Foil"])
    with TestClient(app) as client:

        def foils():
            page = client.get("/api/xes/calibrations").json()
            return {
                f["run"]: (f["foil"], f["jobs"], f["apply_end"]) for f in page["foils"]
            }

        assert foils() == {4: (True, [], None), 2: (True, [], None)}
        job2 = client.post("/api/xes/calibrate", json={"run": 2}).json()["job_id"]
        job4 = client.post("/api/xes/calibrate", json={"run": 4}).json()["job_id"]
        for _ in range(3):
            engine.scheduler.tick()

        def apply(job_id, start, end=None):
            base = client.get("/api/config/ranges/xes_calibration").json()["base_hash"]
            preview = client.post(
                f"/api/xes/calibrations/{job_id}/apply/preview",
                json={"base_hash": base, "start": start, "end": end},
            ).json()
            commit(preview)

        def commit(preview):
            r = client.post("/api/config/commit", json={**preview, "who": "alice"})
            assert r.status_code == 200, r.text
            engine.maybe_reload(force=True)

        apply(job4, 4)
        # A calibration from run 2 would stop where run 4's starts
        assert foils() == {4: (True, [job4], None), 2: (True, [job2], 3)}
        apply(job2, 2, 3)

        def table():
            page = client.get("/api/xes/calibrations").json()
            return [(t["range"], t["job_id"]) for t in page["table"]]

        assert table() == [("1", None), ("2-3", job2), ("4-", job4)]

        # In use: it has to be taken out of use first
        r = client.post(f"/api/xes/calibrations/{job4}/drop", json={"who": "bob"})
        assert r.status_code == 400 and "in use for runs 4-" in r.text
        base = client.get("/api/config/ranges/xes_calibration").json()["base_hash"]
        preview = client.post(
            f"/api/xes/calibrations/{job4}/drop/preview", json={"base_hash": base}
        ).json()
        assert preview["message"] == (
            f"Stop using the XES calibration from run 4 (job {job4})"
        )
        commit(preview)
        # The one before carries on
        assert table() == [("1", None), ("2-", job2)]
        r = client.post(f"/api/xes/calibrations/{job4}/drop", json={"who": "bob"})
        assert r.status_code == 200 and r.json()["dropped_by"] == "bob"
        assert foils()[4] == (True, [], None)
        r = client.post(
            f"/api/xes/calibrations/{job4}/drop/preview", json={"base_hash": base}
        )
        assert r.status_code == 400

        r = client.post(f"/api/xes/calibrations/{job4}/drop", json={"dropped": False})
        assert r.json()["dropped_at"] is None and foils()[4] == (True, [job4], None)

        # One never used is dropped straight away; asking for the same
        # calibration again brings it back
        job3 = client.post("/api/xes/calibrate", json={"run": 3}).json()["job_id"]
        for _ in range(3):
            engine.scheduler.tick()
        assert foils()[3] == (False, [job3], None)
        client.post(f"/api/xes/calibrations/{job3}/drop", json={}).raise_for_status()
        assert 3 not in foils()  # not a foil, and no calibrations left
        again = client.post("/api/xes/calibrate", json={"run": 3}).json()
        assert again == {"job_id": job3, "outcome": f"brought back (job {job3})"}


def test_bad_foil_run(factory, clock):
    """A foil run marked bad (a mark that stops XES) can't be calibrated
    again, nor its calibrations used; they can still be seen and dropped."""
    xes_config(factory)
    (factory.root / "xes156.toml").write_text(PREVIOUS_TOML)
    factory.write(run_marks=["bad", "non-diffracting"])
    for run in (1, 2):
        factory.add_run(run, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    engine.db.annotate([2], {}, add_tags=["Foil"])
    with TestClient(app) as client:
        job_id = client.post("/api/xes/calibrate", json={"run": 2}).json()["job_id"]
        for _ in range(3):
            engine.scheduler.tick()
        # Non-diffracting is one of xes.process_marks: still a usable foil
        engine.db.set_mark([2], "non-diffracting")
        (foil,) = client.get("/api/xes/calibrations").json()["foils"]
        assert foil["excluded"] is None
        engine.db.set_mark([2], "bad")
        (foil,) = client.get("/api/xes/calibrations").json()["foils"]
        assert (foil["excluded"], foil["jobs"]) == ("bad", [job_id])

        r = client.post("/api/xes/calibrate", json={"run": 2, "find_rois": True})
        assert r.json() == {
            "job_id": None,
            "outcome": "not queued: run 2 is marked bad",
        }
        base = client.get("/api/config/ranges/xes_calibration").json()["base_hash"]
        r = client.post(
            f"/api/xes/calibrations/{job_id}/apply/preview",
            json={"base_hash": base, "start": 2},
        )
        assert r.status_code == 400 and "marked bad" in r.text
        assert client.get(f"/api/xes/calibrations/{job_id}").status_code == 200
        client.post(f"/api/xes/calibrations/{job_id}/drop", json={}).raise_for_status()


def test_calibrate_again_anyway(factory, clock):
    xes_config(factory)
    (factory.root / "xes156.toml").write_text(PREVIOUS_TOML)
    factory.add_run(1, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    with TestClient(app) as client:
        job_id = client.post("/api/xes/calibrate", json={"run": 1}).json()["job_id"]
        # Under way: the same request is that one, even forced
        forced = client.post("/api/xes/calibrate", json={"run": 1, "force": True})
        assert forced.json()["job_id"] == job_id
        for _ in range(3):
            engine.scheduler.tick()
        forced = client.post("/api/xes/calibrate", json={"run": 1, "force": True})
        forced_id = forced.json()["job_id"]
        assert forced_id != job_id
        for _ in range(3):
            engine.scheduler.tick()
        assert engine.db.job(forced_id)["state"] == "done"
        # The first one's results are kept, moved aside
        first = engine.db.job(job_id)
        assert ".attempt-" in first["workdir"]
        assert (Path(first["workdir"]) / "xes.toml").is_file()
