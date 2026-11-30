import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from conftest import QUICKEN_DATA, FakeBackend, quicken_cells
from fastapi.testclient import TestClient
from test_scheduler import run_until_idle, setup

from pal.config import Config
from pal.fold import fold_groups
from pal.jobs import count_ranges, render_script, screen_stats
from pal.pipeline import plan_characterise, plan_integrate, suggest_sample
from pal.web.app import create_app

ENABLED = {"characterise": {"enabled": True, "samples": ["cld", "ctxm"]}}
# The DIALS approach (subset, then dials.ssx_index against each candidate)
DIALS = {"approaches": {"characterise": {"current": "default-v1"}}}


def _stats(rates: dict[str, int], n_hits: int = 100, no_cell=None) -> dict:
    return {
        "n_images": 1000,
        "n_hits": n_hits,
        "hit_threshold": 10,
        "candidates": {
            k: {"n_indexed_images": n, "n_lattices": n} for k, n in rates.items()
        },
        "no_cell": no_cell,
    }


def test_disabled_by_default(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1])
    run_until_idle(scheduler)
    assert backend.submitted == []


def test_runs_once_on_every_ready_run(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2], updates=ENABLED)
    db.annotate([2], {"sample": "ctxm"})
    run_until_idle(scheduler)
    assert [(j["stage"], j["target"]) for j in backend.submitted] == [
        ("characterise", "run:1"),
        ("characterise", "run:2"),
    ]
    jobs = {j["target"]: j for j in db.jobs(stage="characterise")}
    assert all(j["state"] == "done" for j in jobs.values())
    # Run 1 had no sample, so it got a cell decision; run 2 only a screen
    assert jobs["run:1"]["inputs"]["cells"] is True
    assert jobs["run:2"]["inputs"]["cells"] is False
    assert jobs["run:2"]["stats"]["cells"] is None
    assert jobs["run:2"]["stats"]["hits"] == 5
    suggestion = suggest_sample(config, jobs["run:1"]["stats"])
    assert suggestion is not None and suggestion.sample == "cld"
    assert suggest_sample(config, jobs["run:2"]["stats"]) is None

    run_until_idle(scheduler)
    assert len(backend.submitted) == 2  # not repeated

    # Assigning the sample and confirming integrates as usual
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    assert [j["stage"] for j in backend.submitted] == [
        "characterise",
        "characterise",
        "integrate",
    ]


def test_queued_job_keeps_its_cell_decision_once_sample_assigned(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1], updates=ENABLED)
    assert scheduler.auto_create() == 1
    db.annotate([1], {"sample": "cld"})
    assert scheduler.submit_queued() == 1
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "submitted" and job["inputs"]["cells"] is True
    script = (Path(job["workdir"]) / "job.sh").read_text()
    assert "output.cells=cells.json" in script


def test_no_cell_decision_without_characterise_samples(factory, db, clock):
    config, scheduler, backend = setup(
        factory, db, clock, [1], updates={"characterise": {"enabled": True}}
    )
    plan = plan_characterise(config, db, 1)
    assert plan.inputs == {"cells": True} and plan.context["candidates"] == []
    script = render_script(config, plan)
    assert "cell.candidate" not in script and "output.cells" not in script
    run_until_idle(scheduler)
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "done" and job["stats"]["cells"] is None


def test_quicken_script(factory, db, clock):
    mask = factory.root / "test.mask"
    mask.write_bytes(b"mask")
    factory.data["mask"] = {"1-": str(mask)}
    factory.data["software"] = {"quicken": "bin/quicken"}
    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1],
        updates={"characterise": {"enabled": True, "samples": ["ctxm", "cld"]}},
    )
    plan = plan_characterise(config, db, 1)
    assert plan.approach_name == "quicken-v1"
    script = render_script(config, plan)
    quicken = factory.root / "bin" / "quicken"
    assert f'"{quicken}" --version > quicken_version.txt' in script
    assert f'"{quicken}" screen \\\n' in script
    assert plan.context["nxs_file"] and f'"{plan.context["nxs_file"]}"' in script
    assert f'spotfinder.lookup.mask="{mask}"' in script
    assert 'cell.candidate="ctxm: 44.9 45.4 117.6 90.0 90.0 90.0 P212121"' in script
    assert 'cell.candidate="cld: 52.6 53.1 55.2 107.2 98.4 110.1 P1"' in script
    assert 'select="n_spots >= 30"' in script
    assert "output.cells=cells.json" in script
    # No nproc from pal: the batch system's allocation, or quicken's default
    assert "_CONDOR_JOB_AD" in script
    assert '${NPROC:+--nproc "$NPROC"}' in script


def test_count_ranges():
    assert count_ranges("1-24\n26\n28-31\n") == 24 + 1 + 4
    assert count_ranges("") == 0
    assert count_ranges("a.nxs:\n1-2\nb.nxs:\n5\n") == 3


def test_screen_stats(tmp_path):
    for name in ("screen.json", "hits.txt"):
        (tmp_path / name).write_text((QUICKEN_DATA / name).read_text())
    (tmp_path / "cells.json").write_text((QUICKEN_DATA / "cells.json").read_text())
    stats = screen_stats(tmp_path)
    assert (stats["frames"], stats["hits"], stats["hit_rate"]) == (6, 5, 5 / 6)
    cells = stats["cells"]
    assert cells["status"] == "decisive" and cells["best"] == "TDO_31"
    assert [c["name"] for c in cells["candidates"]] == ["TDO_21", "TDO_31"]
    assert cells["decoy_ln_lr"] == pytest.approx(305.92, abs=0.01)
    assert cells["warnings"] and "decoy" in cells["warnings"][0]

    data = json.loads((tmp_path / "cells.json").read_text())
    data["schema_version"] = 2
    (tmp_path / "cells.json").write_text(json.dumps(data))
    stats = screen_stats(tmp_path)
    assert stats["cells"] is None and "unknown format" in stats["cells_error"]


@pytest.mark.parametrize(
    ("status", "best", "verdict", "sample"),
    [
        ("decisive", "cld", "suggested", "cld"),
        ("decisive", "gone", "none", None),  # no longer a sample
        ("not_decisive", "cld", "uncertain", None),
        ("no_fit", "cld", "none", None),
        ("too_few_frames", None, "none", None),
        ("no_spots", None, "no_hits", None),
    ],
)
def test_suggest_from_cells(factory, tmp_path, status, best, verdict, sample):
    config = factory.load()
    for name in ("screen.json", "hits.txt"):
        (tmp_path / name).write_text((QUICKEN_DATA / name).read_text())
    cells = quicken_cells(best="cld", status=status)
    cells["best"] = best
    (tmp_path / "cells.json").write_text(json.dumps(cells))
    suggestion = suggest_sample(config, screen_stats(tmp_path))
    assert suggestion is not None
    assert (suggestion.verdict, suggestion.sample) == (verdict, sample)
    assert suggestion.summary.startswith("5 hits in 6 frames; ")
    assert suggestion.rates[0] == ("cld", 1.0)


def test_unreadable_cells_fail_the_job(factory, db, clock):
    cells = quicken_cells()
    cells["$schema"] = "something else"
    backend = FakeBackend(cells=cells)
    config, scheduler, backend = setup(
        factory, db, clock, [1], backend=backend, updates=ENABLED
    )
    run_until_idle(scheduler)
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "failed" and "unknown format" in job["message"]


def test_cells_fixture_matches_quickens_schema():
    """Check the fields PAL reads against the adjacent Quicken schema."""
    schema_path = (
        Path(__file__).parents[2]
        / "quickening"
        / "schemas"
        / "quicken-screen-cells.v1.schema.json"
    )
    if not schema_path.is_file():
        pytest.skip("no ../quickening checkout")
    schema = json.loads(schema_path.read_text())
    data = json.loads((QUICKEN_DATA / "cells.json").read_text())
    assert data["$schema"] == schema["$id"]
    # The v1 schema can gain fields while this older v1 fixture remains readable.
    fields = {
        "$schema",
        "schema_version",
        "status",
        "summary",
        "warnings",
        "frames",
        "best",
        "runner_up",
        "ln_bayes_factor",
        "ln_bayes_factor_bootstrap_5pct",
        "candidates",
    }
    assert fields <= set(schema["required"])
    assert fields <= set(data)
    fit_fields = {"name", "posterior", "ln_lr", "implied_unit_cell", "decoy"}
    assert fit_fields <= set(schema["$defs"]["CandidateFit"]["required"])
    assert all(fit_fields <= set(c) for c in data["candidates"])
    statuses = {s["const"] for s in schema["$defs"]["Status"]["oneOf"]}
    assert statuses == {
        "decisive",
        "not_decisive",
        "no_fit",
        "too_few_frames",
        "no_spots",
    }


def test_cancelled_job_is_not_recreated(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1], updates=ENABLED)
    assert scheduler.auto_create() == 1
    job = db.jobs(stage="characterise")[0]
    assert scheduler.cancel(job["id"], "me")
    assert scheduler.auto_create() == 0


def test_job_cancelled_by_the_scheduler_is_recreated(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1], updates=ENABLED)
    assert scheduler.auto_create() == 1
    job = db.jobs(stage="characterise")[0]
    db.update_job(job["id"], state="cancelled", message="inputs changed")
    assert scheduler.auto_create() == 1


def test_plan_and_script(factory, db, clock):
    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1],
        updates={"characterise": {"enabled": True, "samples": ["ctxm"]}, **DIALS},
    )
    plan = plan_characterise(config, db, 1)
    assert [c["key"] for c in plan.context["candidates"]] == ["ctxm"]
    script = render_script(config, plan)
    assert "convert_sequences_to_stills=True" in script
    assert "--max-images 300" in script
    assert "min_spots=30 method=fft1d \\\n" in script
    assert "--hit-threshold 30" in script
    assert "space_group=P212121" in script
    assert "unit_cell=44.9,45.4,117.6,90.0,90.0,90.0" in script
    assert script.count("dials.ssx_index") == 2  # ctxm, and without a cell
    assert '--candidate "ctxm=sample_ctxm"' in script
    assert "--no-cell no_cell" in script
    assert "rayonix2nxs" not in script

    # Its own workdir, and the helper is copied in
    run_until_idle(scheduler)
    job = db.jobs(stage="characterise")[0]
    workdir = Path(job["workdir"])
    assert workdir.parts[-3:-1] == ("characterise", "default-v1")
    assert (workdir / "characterise.py").is_file()


def test_spotfinding_phil(factory, db, clock):
    config, scheduler, backend = setup(
        factory, db, clock, [1], updates={**ENABLED, **DIALS}
    )
    default = render_script(config, plan_characterise(config, db, 1))
    assert "spotfinding.phil" not in default

    factory.write(
        approaches={
            "characterise": {
                "current": "rings",
                "available": {
                    "rings": {
                        "extends": "default-v1",
                        "params": {
                            "spotfinding_phil": (
                                "spotfinder.filter.resolution_range = 3.49 3.65\n"
                            )
                        },
                    }
                },
            }
        }
    )
    config = factory.load()
    script = render_script(config, plan_characterise(config, db, 1))
    assert (
        "cat > spotfinding.phil <<'PAL_PHIL_EOF'\n"
        "spotfinder.filter.resolution_range = 3.49 3.65\n"
        "PAL_PHIL_EOF\n"
    ) in script
    assert "dials.find_spots subset.expt nproc=4 spotfinding.phil\n" in script


def test_candidates_change_hash_not_integrate(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1], updates=ENABLED)
    before = plan_characterise(config, db, 1).input_hash
    db.annotate([1], {"sample": "cld"})
    assert plan_characterise(config, db, 1).input_hash != before  # no cells now
    assert plan_characterise(config, db, 1, cells=True).input_hash == before
    integrate_before = plan_integrate(config, db, 1).input_hash
    factory.write(characterise={"enabled": True, "samples": ["cld"]})
    config = factory.load()
    assert plan_characterise(config, db, 1, cells=True).input_hash != before
    factory.write(characterise={"enabled": True, "samples": ["cld", "ctxm"]})
    config = factory.load()
    assert plan_characterise(config, db, 1, cells=True).input_hash == before
    assert plan_integrate(config, db, 1).input_hash == integrate_before


def test_unknown_candidate_rejected(factory):
    factory.data["characterise"] = {"samples": ["nope"]}
    with pytest.raises(ValueError, match="unknown sample 'nope'"):
        Config(**factory.data)


@pytest.mark.parametrize(
    ("rates", "n_hits", "verdict", "sample"),
    [
        ({"a": 40, "b": 2}, 100, "suggested", "a"),
        ({"a": 2, "b": 40}, 100, "suggested", "b"),
        ({"a": 40, "b": 15}, 100, "mixed", None),
        ({"a": 40, "b": 4}, 100, "suggested", "a"),  # runner-up below the minimum
        ({"a": 3, "b": 1}, 100, "none", None),
        ({"a": 0, "b": 0}, 0, "no_hits", None),
    ],
)
def test_suggest_sample(factory, rates, n_hits, verdict, sample):
    config = factory.load()
    suggestion = suggest_sample(config, _stats(rates, n_hits))
    assert suggestion is not None
    assert (suggestion.verdict, suggestion.sample) == (verdict, sample)


def test_suggest_mentions_cell_when_nothing_fits(factory):
    config = factory.load()
    no_cell = {
        "n_indexed_images": 30,
        "n_lattices": 31,
        "median_cell": [40, 50, 60, 90, 90, 90],
    }
    suggestion = suggest_sample(config, _stats({"a": 0}, 100, no_cell))
    assert suggestion is not None and suggestion.verdict == "none"
    assert "40, 50, 60, 90, 90, 90" in suggestion.summary
    assert suggest_sample(config, None) is None


def test_pending_page_suggests_and_applies(factory, clock):
    factory.write(**ENABLED)
    factory.add_run(1)
    factory.add_run(2, writing=True)
    backend = FakeBackend()
    app = create_app(factory.path, backend=backend, background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(20)
    engine.watcher.scan()
    with TestClient(app) as client:
        run_until_idle(engine.scheduler)
        items = client.get("/api/pending").json()["items"]
        suggestion = items[0]["suggestion"]
        assert suggestion["verdict"] == "suggested" and suggestion["sample"] == "cld"
        assert suggestion["rates"][0] == {"sample": "cld", "fraction": 1.0}
        assert "Cld: decisive" in suggestion["summary"]
        run = client.get("/api/runs/1").json()
        assert run["characterise_enabled"] and run["suggestion"]["sample"] == "cld"

        response = client.post("/api/pending/apply-suggestions", json={"who": "tester"})
        assert response.json()["applied"] == {"cld": [1]}
        assert (engine.db.run(1) or {}).get("sample") == "cld"
        assert engine.db.annotation_log(1)[0]["who"] == "tester"
        # A run with a sample shows no suggestion, though its result stays
        assert client.get("/api/runs/1").json()["suggestion"] is None
        engine.db.annotate([1], {"sample": None})
        assert client.get("/api/runs/1").json()["suggestion"]["sample"] == "cld"
        jobs = client.get("/api/jobs?stage=characterise").json()
        assert jobs and all(j["stage"] == "characterise" for j in jobs)


def _load_jobtool():
    path = Path(__file__).parents[1] / "src/pal/jobtools/characterise.py"
    spec = importlib.util.spec_from_file_location("characterise_tool", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_evenly_spaced():
    tool = _load_jobtool()
    assert tool.evenly_spaced(5, 10) == [0, 1, 2, 3, 4]
    assert tool.evenly_spaced(10, 3) == [0, 3, 6]
    picks = tool.evenly_spaced(20000, 1000)
    assert len(picks) == 1000 and picks[0] == 0 and picks[-1] == 19980


def test_max_per_group(factory, db, clock):
    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1, 2, 3, 4, 10, 11, 12],
        updates={
            "characterise": {"enabled": True, "max_per_group": 2, "max_in_flight": None}
        },
    )
    db.annotate([12], {"chip": "B"})  # a group of its own
    scheduler.auto_create()
    scheduler.submit_queued()
    # Two from 1-4, two from 10-11, and 12; a gap always starts a group
    assert [j["target"] for j in backend.submitted] == [
        "run:1",
        "run:2",
        "run:10",
        "run:11",
        "run:12",
    ]
    scheduler.submit_queued()
    assert len(backend.submitted) == 5  # 1-4 still full
    run_until_idle(scheduler)
    assert len(backend.submitted) == 7


def test_max_per_group_null_is_no_limit(factory, db, clock):
    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1, 2, 3, 4],
        updates={
            "characterise": {
                "enabled": True,
                "max_per_group": None,
                "max_in_flight": None,
            }
        },
    )
    scheduler.auto_create()
    assert scheduler.submit_queued() == 4


def test_fold_groups_match_the_runs_page():
    runs: list[dict[str, Any]] = [
        {"run": 1, "ready_at": 1.0, "tags": ["a", "b"]},
        {"run": 2, "ready_at": 1.0, "tags": ["b", "a"]},
        {"run": 3, "ready_at": 1.0, "chip": "X", "sample": "cld"},
        {"run": 4, "ready_at": 1.0, "chip": "X"},  # chip alone decides
        {"run": 6, "ready_at": 1.0, "chip": "X"},  # after a gap
        {"run": 7, "ready_at": 1.0},
        {"run": 8, "ready_at": None},
    ]
    detectors = {r["run"]: {"rayonix": 1} for r in runs}
    assert fold_groups(runs, detectors) == {1: 1, 2: 1, 3: 3, 4: 3, 6: 6, 7: 7, 8: 8}


def test_max_in_flight_caps_all_groups(factory, db, clock):
    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1, 2, 10, 11, 20, 21],
        updates={
            "characterise": {"enabled": True, "max_per_group": 2, "max_in_flight": 3}
        },
    )
    scheduler.auto_create()
    assert scheduler.submit_queued() == 3
    assert scheduler.submit_queued() == 0  # three active already
    run_until_idle(scheduler)
    assert len(backend.submitted) == 6


def test_failed_indexing_is_not_zero_matches():
    tool = _load_jobtool()
    ok: dict = {"n_indexed_images": 0, "n_lattices": 0, "exit_code": None}
    crashed = {**ok, "exit_code": 135}
    stats: dict = {"n_hits": 5, "candidates": {"a": ok, "b": crashed}, "no_cell": None}
    assert tool.failures(stats) == ["b (exit 135)"]
    stats["no_cell"] = {**crashed, "exit_code": 1}
    assert tool.failures(stats) == ["b (exit 135)", "no cell (exit 1)"]
    # With no hits, indexing is expected to fail
    assert tool.failures({**stats, "n_hits": 0}) == []


def test_runs_and_run_detail_show_the_screen(factory, clock):
    factory.write(**ENABLED)
    factory.add_run(1)
    factory.add_run(2, writing=True)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(20)
    engine.watcher.scan()
    with TestClient(app) as client:
        run_until_idle(engine.scheduler)
        runs = {r["run"]: r for r in client.get("/api/runs").json()}
        screen = runs[1]["screen"]
        assert (screen["state"], screen["frames"], screen["hits"]) == ("done", 6, 5)
        assert screen["hit_rate"] == pytest.approx(5 / 6)
        assert screen["quicken_version"] == "quicken 0.1.0"
        assert runs[2]["screen"] is None
        assert client.get("/api/runs/1").json()["screen"] == screen
