"""XES from the Jungfrau: xes per run, xes_reduce per dataset."""

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient

from pal.jobs import JOBTOOLS, render_script
from pal.pipeline import (
    Unresolvable,
    plan_xes,
    plan_xes_reduce,
    target_state,
    xes_dataset_status,
)
from pal.scheduler import Scheduler
from pal.watcher import Watcher
from pal.web.api import _xes_dataset
from pal.web.app import create_app
from pal.xes import read_frames, read_lines, reference_lines


def xes_config(factory, calibration: dict | None = None) -> None:
    root = factory.root
    for name in ("xes156.toml", "xes300.toml"):
        (root / name).write_text("merge_step_ev = 0.25\n")
    detectors = factory.data["detectors"]
    detectors["jungfrau"]["kind"] = "jungfrau"
    factory.write(
        detectors=detectors,
        xes={
            "enabled": True,
            "program": "/opt/xes/bin/xes",
            "calibration": calibration or {"1-": str(root / "xes156.toml")},
        },
    )


def setup(factory, db, clock, runs, jungfrau=True, calibration=None):
    xes_config(factory, calibration)
    config = factory.load()
    for run in runs:
        factory.add_run(run, jungfrau=jungfrau)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(200)  # past lone_stable_seconds: the last run is ready too
    watcher.scan()
    backend = FakeBackend()
    return config, Scheduler(config, db, backend), backend


def run_until_idle(scheduler, limit=10):
    for _ in range(limit):
        if not any(scheduler.tick().values()):
            return
    raise AssertionError("scheduler did not settle")


def test_each_run_gets_spectra_without_confirmation(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    run_until_idle(scheduler)
    jobs = db.jobs(stage="xes")
    assert sorted(j["target"] for j in jobs) == ["run:1", "run:2"]
    assert all(j["state"] == "done" for j in jobs)
    stats = jobs[0]["stats"]
    assert stats["lines"]["FeKa"] == {
        "photons": 380.0,
        "peak_ev": 6403.84,
        "crystals": 2,
    }
    assert stats["y_offset"] == -27 and stats["frames"] == 1000
    assert stats["xes_version"] == "xes 0.1.0"
    # Nothing else ran: the runs aren't confirmed
    assert {j["stage"] for j in backend.submitted} == {"xes"}
    run_until_idle(scheduler)
    assert len(backend.submitted) == 2


def test_script(factory, db, clock):
    config, _, _ = setup(factory, db, clock, [1])
    script = render_script(config, plan_xes(config, db, 1))
    assert f'cp "{factory.root}/xes156.toml" xes.toml' in script
    assert '"/opt/xes/bin/xes" process \\\n' in script
    assert "_JFhM05_JF0.5M05_c0.h5" in script
    assert "-c xes.toml -o spectra" in script
    assert "RAYON_NUM_THREADS" in script


def test_disabled_or_uncovered_runs_are_left(factory, db, clock):
    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1, 2],
        calibration={"2-": str(factory.root / "xes156.toml")},
    )
    with pytest.raises(Unresolvable, match="no xes calibration"):
        plan_xes(config, db, 1)
    db.set_mark([2], "bad", "test")
    run_until_idle(scheduler)
    assert backend.submitted == []


def test_non_diffracting_runs_still_get_xes(factory, db, clock):
    """A non-diffracting run (xes.process_marks) is processed and counts in
    its datasets' XES reduce, confirmed or not; other marks stop XES."""
    config, scheduler, backend = setup(factory, db, clock, [1, 2, 3])
    db.annotate([1, 2, 3], {"sample": "cld", "tags": ["A"]})
    db.confirm([1], "test")
    db.set_mark([2], "non-diffracting", "test")
    db.set_mark([3], "bad", "test")
    run_until_idle(scheduler)
    assert sorted(j["target"] for j in db.jobs(stage="xes")) == ["run:1", "run:2"]
    (reduce,) = db.jobs(stage="xes_reduce")
    assert reduce["target"] == "dataset:cld_a"
    assert xes_dataset_status(config, db, "cld_a").members == [1, 2]
    # Nothing Rayonix for it
    assert [j["target"] for j in db.jobs(stage="integrate")] == ["run:1"]


def test_process_marks_can_be_none(factory, db, clock):
    xes_config(factory)
    factory.write(xes={**factory.data["xes"], "process_marks": []})
    config = factory.load()
    for run in (1, 2):
        factory.add_run(run, jungfrau=True)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(200)
    watcher.scan()
    scheduler = Scheduler(config, db, FakeBackend())
    db.set_mark([2], "non-diffracting", "test")
    run_until_idle(scheduler)
    assert [j["target"] for j in db.jobs(stage="xes")] == ["run:1"]


def test_no_jungfrau_file(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1], jungfrau=False)
    with pytest.raises(Unresolvable, match="no Jungfrau file"):
        plan_xes(config, db, 1)
    run_until_idle(scheduler)
    assert backend.submitted == []


def test_dataset_reduces_once_every_member_has_spectra(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2, 3])
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    reduces = db.jobs(stage="xes_reduce")
    assert [j["target"] for j in reduces] == ["dataset:cld_a"]
    job = reduces[0]
    assert job["state"] == "done"
    context = job["inputs"]["context"]
    assert context["combine"] is True and context["members"] == [1, 2]
    # The sums the runs' xes jobs saved, not the raw Jungfrau files
    xes_jobs = {j["target"]: j for j in db.jobs(stage="xes", states=("done",))}
    assert context["files"] == [
        f"{xes_jobs[f'run:{r}']['workdir']}/spectra/run_{r:07d}_sum.h5" for r in (1, 2)
    ]
    assert job["stats"]["label"] == "0000001-0000002_2runs"
    assert job["stats"]["runs_read"] == 2

    # A new member: reduced again once its spectra are in
    db.annotate([3], {"sample": "cld", "tags": ["A"]})
    db.confirm([3], "test")
    run_until_idle(scheduler)
    reduces = db.jobs(stage="xes_reduce")
    assert len(reduces) == 2
    assert reduces[0]["inputs"]["context"]["members"] == [1, 2, 3]


def test_xes_result_without_a_sum_needs_rerunning(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    run_until_idle(scheduler)  # xes needs no confirmation
    old = next(j for j in db.jobs(stage="xes") if j["target"] == "run:1")
    (Path(old["workdir"]) / "spectra" / "run_0000001_sum.h5").unlink()
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    assert db.jobs(stage="xes_reduce") == []
    status = xes_dataset_status(config, db, "cld_a")
    assert "rerun xes" in status.missing[1] and 2 not in status.missing

    scheduler.request("xes", ["run:1"], "test", force=True)
    run_until_idle(scheduler)
    assert [j["state"] for j in db.jobs(stage="xes_reduce")] == ["done"]


def test_early_xes_reduce(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    run_until_idle(scheduler)
    old = next(j for j in db.jobs(stage="xes") if j["target"] == "run:2")
    (Path(old["workdir"]) / "spectra" / "run_0000002_sum.h5").unlink()
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    assert db.jobs(stage="xes_reduce") == []

    out = scheduler.reduce_now("cld_a", "test", "xes_reduce")
    assert "queued" in out["dataset:cld_a"]
    assert db.jobs(stage="reduce", target="dataset:cld_a")[0]["state"] == "done"
    run_until_idle(scheduler)
    (early,) = db.jobs(stage="xes_reduce")
    assert early["state"] == "done", early["message"]
    assert early["inputs"]["partial_of"] == 2
    assert early["inputs"]["context"]["members"] == [1]

    scheduler.request("xes", ["run:2"], "test", force=True)
    run_until_idle(scheduler)
    full = db.jobs(stage="xes_reduce")[0]
    assert full["state"] == "done" and full["inputs"]["context"]["members"] == [1, 2]
    assert running_now(config, db) is None  # done, not running


def blocked_now(config, db) -> str | None:
    """Why XES reduce now on cld_a would do nothing, as the API says."""
    x = _xes_dataset(config, db, "cld_a")
    assert x is not None
    return x.reduce_now_blocked


def running_now(config, db) -> int | None:
    """The active reduce the API says already covers cld_a, if any."""
    x = _xes_dataset(config, db, "cld_a")
    assert x is not None
    return x.reduce_running


def test_xes_reduce_now_replaces_one_over_fewer_runs(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2, 3])
    run_until_idle(scheduler)
    sums = {}
    for run in (2, 3):
        old = next(j for j in db.jobs(stage="xes") if j["target"] == f"run:{run}")
        path = Path(old["workdir"]) / "spectra" / f"run_{run:07d}_sum.h5"
        sums[run] = (path, path.read_bytes())
        path.unlink()
    db.annotate([1, 2, 3], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2, 3], "test")
    run_until_idle(scheduler)
    assert blocked_now(config, db) is None
    assert running_now(config, db) is None

    out = scheduler.reduce_now("cld_a", "alice", "xes_reduce")
    assert "queued" in out["dataset:cld_a"]
    (first,) = db.jobs(stage="xes_reduce")
    assert running_now(config, db) == first["id"]
    # Again over the same runs: nothing to do
    blocked = blocked_now(config, db)
    assert blocked == f"already queued (job {first['id']})"
    assert scheduler.reduce_now("cld_a", "alice", "xes_reduce") == {
        "dataset:cld_a": blocked
    }

    # Run 2's spectra arrive: the new reduce replaces the one over fewer runs
    path, data = sums[2]
    path.write_bytes(data)
    assert blocked_now(config, db) is None
    assert running_now(config, db) is None  # it was over fewer runs
    assert (
        "queued"
        in scheduler.reduce_now("cld_a", "alice", "xes_reduce")["dataset:cld_a"]
    )
    second, first = db.jobs(stage="xes_reduce")
    assert first["state"] == "cancelled" and "alice" in first["message"]
    assert second["state"] == "queued"
    assert second["inputs"]["context"]["members"] == [1, 2]
    assert running_now(config, db) == second["id"]

    # An active one over at least as many runs: nothing to do
    path.unlink()
    blocked = blocked_now(config, db)
    assert blocked == f"job {second['id']} (queued) already sums 2 runs"
    assert scheduler.reduce_now("cld_a", "alice", "xes_reduce") == {
        "dataset:cld_a": blocked
    }


def test_dataset_spanning_calibrations_merges_automatically(factory, db, clock):
    root = factory.root
    config, scheduler, _ = setup(
        factory,
        db,
        clock,
        [1, 2],
        calibration={"1": str(root / "xes156.toml"), "2-": str(root / "xes300.toml")},
    )
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    plan = plan_xes_reduce(config, db, "cld_a")
    (job,) = db.jobs(stage="xes_reduce")
    assert job["input_hash"] == plan.input_hash
    assert [group["members"] for group in plan.context["calibration_groups"]] == [
        [1],
        [2],
    ]
    script = render_script(config, plan)
    assert script.count("process --combine") == 2
    assert f"{shlex.quote(sys.executable)} xes_merge.py" in script
    config.software.pal_python = "./worker python"
    override = render_script(config, plan_xes_reduce(config, db, "cld_a"))
    assert f"{shlex.quote(str(root / 'worker python'))} xes_merge.py" in override
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)

    config.xes.merge_calibrations = False
    with pytest.raises(Unresolvable, match="merging is disabled"):
        plan_xes_reduce(config, db, "cld_a")


def test_merge_calibrations_rebins_and_exposes_components(tmp_path):
    files = []
    for index, (width, rows) in enumerate(
        [(1, "6400.5,,4,2,2\n6401.5,,4,2,2\n"), (2, "6401.5,,8,2,1\n")],
        start=1,
    ):
        group = tmp_path / f"calibration-{index}"
        (group / "spectra").mkdir(parents=True)
        (group / "xes.toml").write_text(f"merge_step_ev = {width}\n")
        (group / "spectra" / f"run_{index}_FeKa.csv").write_text(
            "energy_ev,wavelength_a,signal_photons,error,n_rois\n" + rows
        )
        files.append({"files": [f"run_{index}_sum.h5"]})
    (tmp_path / "job.json").write_text(
        json.dumps({"context": {"calibration_groups": files}})
    )
    subprocess.run(
        [sys.executable, str(JOBTOOLS / "xes_merge.py")], cwd=tmp_path, check=True
    )
    label, (line,) = read_lines(tmp_path, ("first foil", "second foil"))
    assert label == "combined"
    assert line.merged.energy == [6401, 6403]
    assert line.merged.signal == pytest.approx([14, 2])
    assert [e**2 for e in line.merged.error] == pytest.approx([11, 1])
    assert line.crystals == []
    assert [component.name for component in line.calibrations] == [
        "first foil",
        "second foil",
    ]
    assert line.calibrations[0].signal == pytest.approx([8, 0])
    assert line.calibrations[1].signal == pytest.approx([6, 2])


def test_calibration_change_makes_results_stale(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    run_until_idle(scheduler)
    assert target_state(config, db, "xes", "run:1").status == "current"
    (factory.root / "xes156.toml").write_text("merge_step_ev = 0.5\n# recalibrated\n")
    assert target_state(config, db, "xes", "run:1").status == "stale"
    run_until_idle(scheduler)
    assert len(backend.submitted) == 1  # a person reprocesses
    assert scheduler.reprocess_stale("xes", "test") == {"run:1": "queued (job 2)"}


def test_forced_rerun_keeps_the_old_result_readable(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    run_until_idle(scheduler)
    first = db.jobs(stage="xes")[0]
    assert scheduler.request("xes", ["run:1"], "test")["run:1"].startswith(
        "already done"
    )
    assert scheduler.request("xes", ["run:1"], "test", force=True)["run:1"] == (
        "queued (job 2)"
    )
    run_until_idle(scheduler)
    old, new = db.job(first["id"]), db.jobs(stage="xes")[0]
    assert new["id"] == 2 and new["state"] == "done"
    assert new["workdir"] == first["workdir"]
    assert ".attempt-" in old["workdir"]
    assert read_lines(Path(old["workdir"]))[1][0].tag == "FeKa"


def test_reading_spectra(factory, db, clock):
    config, scheduler, _ = setup(factory, db, clock, [1])
    run_until_idle(scheduler)
    label, lines = read_lines(Path(db.jobs(stage="xes")[0]["workdir"]))
    assert label == "0000001"
    (line,) = lines
    assert (line.element, line.emission) == ("Fe", "Ka")
    assert len(line.merged.energy) == 5 and line.merged.n_rois == [2] * 5
    (crystal,) = line.crystals
    assert crystal.name == "FeKa_y61" and crystal.energy == [6403.84]
    assert [r["label"] for r in reference_lines("Fe", "Kb")] == ["Kβ1,3", "Kβ2,5"]
    assert reference_lines("Fe", "Ka")[0]["wavelength_a"] == pytest.approx(
        1.93609, abs=1e-5
    )


def test_api(factory, clock):
    xes_config(factory)
    factory.add_run(1, jungfrau=True)
    factory.add_run(2, jungfrau=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    with TestClient(app) as client:
        engine.db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
        engine.db.confirm([1, 2], "test")
        for _ in range(5):
            engine.scheduler.tick()

        detail = client.get("/api/runs/1").json()["xes"]
        assert detail["state"]["status"] == "current" and detail["problems"] == []
        job_id = detail["latest_done"]["id"]
        runs = client.get("/api/runs").json()
        assert runs[-1]["xes"]["id"] == job_id

        spectra = client.get(f"/api/jobs/{job_id}/spectra").json()
        (line,) = spectra["lines"]
        assert line["tag"] == "FeKa" and line["emission"] == "Ka"
        assert [r["label"] for r in line["reference"]] == ["Kα1", "Kα2"]
        assert line["crystals"][0]["name"] == "FeKa_y61"
        # Merged lines only, for small plots
        small = client.get(f"/api/jobs/{job_id}/spectra?crystals=false").json()
        assert small["lines"][0]["crystals"] == [] and small["run_offsets"] == []
        assert small["lines"][0]["merged"] == line["merged"]
        # The merged line's CSV can be downloaded, and nothing else
        (listed,) = [f for f in spectra["files"] if f["name"].endswith("_FeKa.csv")]
        download = client.get(f"/api/jobs/{job_id}/spectra/{listed['name']}")
        assert download.status_code == 200
        assert download.headers["content-type"].startswith("text/csv")
        assert "attachment" in download.headers["content-disposition"]
        assert len(download.content) == listed["size"]
        assert download.text.startswith("energy_ev,wavelength_a,")
        for name in ("xes.log", "..%2Fjob.sh", "run_x_FeKa_y61.csv"):
            assert client.get(f"/api/jobs/{job_id}/spectra/{name}").status_code == 404

        dataset = next(
            d for d in client.get("/api/datasets").json() if d["name"] == "cld_a"
        )
        assert dataset["xes"]["members"] == [1, 2]
        assert dataset["xes"]["state"]["status"] == "current"
        reduce_id = dataset["xes"]["latest_done"]["id"]
        merged = client.get(f"/api/jobs/{reduce_id}/spectra").json()
        assert merged["label"] == "0000001-0000002_2runs"
        offsets = merged["run_offsets"]
        assert [(o["run"], o["y_offset"], o["frames"]) for o in offsets] == [
            (1, -20, 1000),
            (2, -21, 1000),
        ]
        assert all(o["time"] is not None for o in offsets)
        assert spectra["run_offsets"] == []

        frames = client.get(f"/api/jobs/{reduce_id}/frames").json()
        assert frames["unit"] == "photons" and frames["frames"] == 20
        assert [(r["run"], r["start"], r["frames"]) for r in frames["runs"]] == [
            (1, 0, 10),
            (2, 10, 10),
        ]
        assert frames["bin"] == 1 and frames["ka_max"][17] == pytest.approx(1000.0)
        assert frames["excluded"] == [17]
        (peak,) = frames["peaks"]
        assert (peak["run"], peak["frame"], peak["index"]) == (2, 7, 17)
        assert peak["ratio"] == pytest.approx(1010 / 20) and peak["excluded"]
        binned = read_frames(Path(engine.db.job(reduce_id)["workdir"]), max_points=4)
        assert binned is not None and binned.bin == 5 and binned.x == [0, 5, 10, 15]
        assert binned.ka_max[3] == pytest.approx(1000.0)
        assert binned.ka_median[3] == pytest.approx(10.0)

        r = client.post(
            "/api/resubmit", json={"stage": "xes", "targets": ["run:1"], "who": "t"}
        ).json()
        assert r["outcome"]["run:1"].startswith("already done")
        r = client.post(
            "/api/resubmit",
            json={"stage": "xes", "targets": ["run:1"], "force": True, "who": "t"},
        ).json()
        assert r["outcome"]["run:1"].startswith("queued")
        r = client.post(
            "/api/resubmit",
            json={"stage": "xes", "runs": "1-2", "force": True, "who": "t"},
        ).json()
        assert r["outcome"]["run:1"].startswith("already queued")
        assert r["outcome"]["run:2"].startswith("queued")

        integrate = engine.db.jobs(stage="integrate")[0]
        assert client.get(f"/api/jobs/{integrate['id']}/spectra").status_code == 400
