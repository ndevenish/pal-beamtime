"""Datasets choosing a stage's approach (DatasetRule.approaches)."""

import pytest
from test_scheduler import run_until_idle, setup
from test_xes import setup as xes_setup

from pal.config import config_from_text
from pal.config_edit import compute_impact, dump_doc, load_doc, set_dataset
from pal.pipeline import (
    all_targets,
    dataset_status,
    run_approaches,
    run_demands,
    target_state,
    xes_dataset_status,
)
from pal.watcher import Watcher
from pal.web.api import _jobs_out


def _v2(factory, current="default-v1"):
    script = factory.load().approach("integrate")[1].script
    return {
        "integrate": {
            "current": current,
            "available": {"v2": {"script": script, "params": {"extra_args": ["x=1"]}}},
        }
    }


def _datasets(factory, **extra):
    return {**factory.data["datasets"], **extra}


def _approaches(db, run):
    return sorted(
        j["approach"] for j in db.jobs(stage="integrate", target=f"run:{run}")
    )


def test_pinned_dataset_integrates_side_by_side(factory, db, clock):
    updates = {
        "approaches": _v2(factory),
        "datasets": _datasets(
            factory,
            cld_a_v2={
                "sample": "cld",
                "tags": ["A"],
                "approaches": {"integrate": "v2"},
            },
        ),
    }
    config, scheduler, backend = setup(factory, db, clock, [1, 2], updates=updates)
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)

    assert _approaches(db, 1) == ["default-v1", "v2"]
    for handle in ("run:1", "run:1@v2", "run:2", "run:2@v2"):
        assert target_state(config, db, "integrate", handle).status == "current"
    a, b = dataset_status(config, db, "cld_a"), dataset_status(config, db, "cld_a_v2")
    assert {j["approach"] for j in a.integrate_jobs.values()} == {"default-v1"}
    assert {j["approach"] for j in b.integrate_jobs.values()} == {"v2"}
    for name in ("cld_a", "cld_a_v2"):
        assert target_state(config, db, "reduce", f"dataset:{name}").status == "current"


def test_jobs_say_which_datasets_want_them(factory, db, clock):
    updates = {
        "approaches": _v2(factory),
        "datasets": _datasets(
            factory,
            cld_a_v2={
                "sample": "cld",
                "tags": ["A"],
                "approaches": {"integrate": "v2"},
            },
        ),
    }
    config, scheduler, backend = setup(factory, db, clock, [1], updates=updates)
    db.annotate([1], {"sample": "cld", "tags": ["A"]})
    db.confirm([1], "test")
    run_until_idle(scheduler)

    row = db.run(1)
    assert row is not None
    assert run_demands(config, row, "integrate") == {
        "default-v1": ["cld_a"],
        "v2": ["cld_a_v2"],
    }
    jobs = _jobs_out(config, db, db.jobs())
    wanted = {(j.stage, j.target, j.approach): j.demanded_by for j in jobs}
    assert wanted["integrate", "run:1", "default-v1"] == ["cld_a"]
    assert wanted["integrate", "run:1", "v2"] == ["cld_a_v2"]
    assert wanted["reduce", "dataset:cld_a", "default-v1"] == ["cld_a"]
    # With the pin gone, v2 is wanted by nobody and default-v1 by both
    config.datasets["cld_a_v2"].approaches.pop("integrate")
    wanted = {
        j.approach: j.demanded_by
        for j in _jobs_out(config, db, db.jobs(stage="integrate", target="run:1"))
    }
    assert wanted == {"default-v1": ["cld_a", "cld_a_v2"], "v2": []}


def test_pin_added_later_waits_and_leaves_others_current(factory, db, clock):
    config, scheduler, backend = setup(
        factory, db, clock, [1, 2], updates={"approaches": _v2(factory)}
    )
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    old = config

    factory.write(
        datasets=_datasets(
            factory,
            trial={"sample": "cld", "runs": "2", "approaches": {"integrate": "v2"}},
        )
    )
    config = factory.load()
    impact = compute_impact(old, config, db)
    assert [c.target for c in impact.rerun["integrate"]] == ["run:2@v2"]
    assert impact.removed["integrate"] == []

    scheduler.config = config
    n = len(backend.submitted)
    run_until_idle(scheduler)
    assert len(backend.submitted) == n  # a person asks for it
    assert target_state(config, db, "integrate", "run:2@v2").status == "stale"
    assert target_state(config, db, "integrate", "run:2").status == "current"
    # The dataset says what it waits for
    trial = dataset_status(config, db, "trial")
    assert trial.stale == ["run:2@v2"]
    assert "no result with v2 yet" in trial.missing[2]
    assert "Stale page" in trial.missing[2]
    assert run_approaches(config, db.run(1), "integrate") == ["default-v1"]

    assert list(scheduler.reprocess_stale("integrate", "test")) == ["run:2@v2"]
    run_until_idle(scheduler)
    assert target_state(config, db, "integrate", "run:2@v2").status == "current"
    assert target_state(config, db, "reduce", "dataset:trial").status == "current"
    assert target_state(config, db, "reduce", "dataset:cld_a").status == "current"

    # Widening the trial: run 1 waits for a person with v2 too
    factory.write(
        datasets=_datasets(
            factory,
            trial={"sample": "cld", "runs": "1-2", "approaches": {"integrate": "v2"}},
        )
    )
    config = scheduler.config = factory.load()
    assert target_state(config, db, "integrate", "run:1@v2").status == "stale"

    # Dropping the trial: nothing stale, nothing lost
    factory.write(datasets=_datasets(factory))
    config = factory.load()
    assert all(
        target_state(config, db, "integrate", f"run:{r}").status == "current"
        for r in (1, 2)
    )


def test_changing_current_leaves_pinned_datasets_alone(factory, db, clock):
    config, scheduler, backend = setup(factory, db, clock, [1, 2])
    db.annotate([1], {"sample": "cld", "tags": ["A"]})
    db.annotate([2], {"sample": "cld"})  # in no dataset
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)

    factory.write(
        approaches=_v2(factory, current="v2"),
        datasets=_datasets(
            factory,
            cld_a={"sample": "cld", "tags": ["A"], "integrate_approach": "default-v1"},
        ),
    )
    config = scheduler.config = factory.load()
    assert target_state(config, db, "integrate", "run:1@default-v1").status == "current"
    assert target_state(config, db, "integrate", "run:2").status == "stale"
    assert target_state(config, db, "reduce", "dataset:cld_a").status == "current"
    assert list(scheduler.reprocess_stale("integrate", "test")) == ["run:2"]


def test_queued_and_retried_jobs_keep_their_approach(factory, db, clock):
    from conftest import FakeBackend

    updates = {
        "approaches": _v2(factory),
        "datasets": {"trial": {"sample": "cld", "approaches": {"integrate": "v2"}}},
    }
    backend = FakeBackend(fail_targets={"run:1"})
    config, scheduler, backend = setup(
        factory, db, clock, [1], backend=backend, updates=updates
    )
    db.annotate([1], {"sample": "cld"})
    db.confirm([1], "test")
    run_until_idle(scheduler)
    (job,) = db.jobs(stage="integrate")
    assert job["approach"] == "v2" and job["state"] == "failed"

    backend.fail_targets.clear()
    assert scheduler.retry(job["id"], "test").startswith("queued")
    run_until_idle(scheduler)
    latest = db.jobs(stage="integrate")[0]
    assert latest["approach"] == "v2" and latest["state"] == "done"


def test_frozen_runs_never_block_or_rerun(factory, db, clock):
    config, scheduler, backend = setup(
        factory, db, clock, [1, 2], updates={"approaches": _v2(factory)}
    )
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    (old1,) = db.jobs(stage="integrate", target="run:1")
    db.set_mark([1], "frozen", "test")

    factory.write(
        datasets=_datasets(
            factory,
            trial={"sample": "cld", "tags": ["A"], "approaches": {"integrate": "v2"}},
        )
    )
    config = scheduler.config = factory.load()
    assert list(scheduler.reprocess_stale("integrate", "test")) == ["run:2@v2"]
    run_until_idle(scheduler)

    status = dataset_status(config, db, "trial")
    assert status.complete and status.members == [1, 2]
    assert status.integrate_jobs[1]["id"] == old1["id"]  # default-v1, kept
    assert status.integrate_jobs[2]["approach"] == "v2"
    assert _approaches(db, 1) == ["default-v1"]  # nothing new for the frozen run
    assert target_state(config, db, "reduce", "dataset:trial").status == "current"


# XES (the Jungfrau): xes per run, xes_reduce per dataset


def _xes_approaches(factory):
    return {
        "xes": {
            "current": "default-v1",
            "available": {
                "x2": {
                    "extends": "default-v1",
                    "params": {"extra_args": ["--y-offset", "0"]},
                }
            },
        },
        "xes_reduce": {
            "current": "default-v1",
            "available": {
                "r2": {
                    "extends": "default-v1",
                    "params": {"extra_args": ["--y-offset", "0"]},
                }
            },
        },
    }


def test_xes_pins_run_side_by_side(factory, db, clock):
    factory.write(
        approaches=_xes_approaches(factory),
        datasets=_datasets(
            factory,
            cld_a_x2={
                "sample": "cld",
                "tags": ["A"],
                "approaches": {"xes": "x2", "xes_reduce": "r2"},
            },
        ),
    )
    config, scheduler, backend = xes_setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    run_until_idle(scheduler)
    # Needed with both, before confirmation as xes always is
    assert sorted(j["approach"] for j in db.jobs(stage="xes", target="run:1")) == [
        "default-v1",
        "x2",
    ]
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)

    reduces = {j["target"]: j for j in db.jobs(stage="xes_reduce")}
    assert reduces["dataset:cld_a"]["approach"] == "default-v1"
    assert reduces["dataset:cld_a_x2"]["approach"] == "r2"
    x2 = xes_dataset_status(config, db, "cld_a_x2")
    assert {j["approach"] for j in x2.jobs.values()} == {"x2"}
    for target in ("dataset:cld_a", "dataset:cld_a_x2"):
        assert target_state(config, db, "xes_reduce", target).status == "current"
    assert target_state(config, db, "xes", "run:1@x2").status == "current"

    # A run needed with x2 only later waits for a person
    db.annotate([3], {"sample": "cld"})
    factory.add_run(3, jungfrau=True)
    Watcher(config, db, clock=clock).scan()
    clock.advance(200)
    Watcher(config, db, clock=clock).scan()
    run_until_idle(scheduler)
    assert [j["approach"] for j in db.jobs(stage="xes", target="run:3")] == [
        "default-v1"
    ]
    db.annotate([3], {"tags": ["A"]})
    assert target_state(config, db, "xes", "run:3@x2").status == "stale"
    assert list(scheduler.reprocess_stale("xes", "test")) == ["run:3@x2"]


def test_legacy_dataset_keys_load_into_approaches(factory):
    factory.write(
        datasets={
            "old": {
                "sample": "cld",
                "approach": "split-odd-even-v1",
                "integrate_approach": "default-v1",
            }
        }
    )
    rule = factory.load().datasets["old"]
    assert rule.approaches == {"reduce": "split-odd-even-v1", "integrate": "default-v1"}

    factory.write(
        datasets={
            "bad": {
                "sample": "cld",
                "approach": "default-v1",
                "approaches": {"reduce": "split-odd-even-v1"},
            }
        }
    )
    with pytest.raises(Exception, match="disagrees"):
        factory.load()
    factory.write(
        datasets={"bad": {"sample": "cld", "approaches": {"downstream": "dimple-v1"}}}
    )
    with pytest.raises(Exception, match="can only be set for"):
        factory.load()


def test_editing_a_dataset_moves_legacy_keys(factory):
    factory.write(datasets={})
    factory.path.write_text(
        factory.path.read_text().replace(
            "datasets: {}\n",
            "datasets:\n"
            "  old:\n"
            "    sample: cld\n"
            "    approach: split-odd-even-v1\n"
            "#  spare:\n"
            "#    sample: x\n",
        )
    )
    doc = load_doc(factory.path.read_text())
    set_dataset(
        "old",
        {
            "sample": "cld",
            "approaches": {"reduce": "split-odd-even-v1", "integrate": "default-v1"},
        },
        "old",
    )(doc)
    text = dump_doc(doc)
    assert "approach:" not in text
    # In stage order, and the comment after the entry is kept
    assert (
        "approaches: {integrate: default-v1, reduce: split-odd-even-v1}\n#  spare:\n"
        in text
    )
    rule = config_from_text(text, factory.path).datasets["old"]
    assert rule.approaches == {"reduce": "split-odd-even-v1", "integrate": "default-v1"}


# Dataset kinds: diffraction only, XES only, or both


def test_xes_only_dataset(factory, db, clock):
    """An XES-only dataset makes an XES reduce but no Rayonix one, and its
    integrate approach doesn't apply to its runs."""
    factory.write(
        approaches={**_v2(factory), **_xes_approaches(factory)},
        datasets={
            "spectra": {
                "tags": ["A"],
                "kind": "xes",
                "approaches": {"xes": "x2", "xes_reduce": "r2"},
            },
            "pinned": {"tags": ["B"], "approaches": {"integrate": "v2"}},
        },
    )
    config, scheduler, backend = xes_setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld", "tags": ["A"]})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)

    assert db.jobs(stage="reduce") == []
    (xes_reduce,) = db.jobs(stage="xes_reduce")
    assert (xes_reduce["target"], xes_reduce["approach"]) == ("dataset:spectra", "r2")
    # Runs still integrate (they are confirmed), with the current approach
    assert _approaches(db, 1) == ["default-v1"]
    row = db.run(1)
    assert run_approaches(config, row, "integrate") == ["default-v1"]
    assert run_approaches(config, row, "xes") == ["x2"]
    assert "dataset:spectra" not in all_targets(config, db)["reduce"]


def test_diffraction_only_dataset(factory, db, clock):
    factory.write(
        datasets={"crystals": {"sample": "cld", "kind": "diffraction"}},
    )
    config, scheduler, backend = xes_setup(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld"})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    assert [j["target"] for j in db.jobs(stage="reduce")] == ["dataset:crystals"]
    assert db.jobs(stage="xes_reduce") == []
    # Its runs' XES still runs, with the current approach
    assert {j["approach"] for j in db.jobs(stage="xes")} == {"default-v1"}


def test_kind_and_approaches_must_agree(factory):
    text = factory.path.read_text()
    doc = load_doc(text)
    set_dataset(
        "spectra", {"tags": ["A"], "kind": "xes", "approaches": {"integrate": "x"}}
    )(doc)
    with pytest.raises(ValueError, match="xes dataset doesn't use the integrate"):
        config_from_text(dump_doc(doc), factory.path)
    # Both is the default, and isn't written
    doc = load_doc(text)
    set_dataset("spectra", {"tags": ["A"], "kind": None})(doc)
    assert "kind" not in load_doc(dump_doc(doc))["datasets"]["spectra"]


@pytest.mark.parametrize(
    "before,after,reason",
    [
        ("P222", "P212121", None),
        ("P212121", "P222", "allows reflections"),
        ("P41", "P43", None),
        ("P3121", "P31", None),
        ("P3121", "P3", "allows reflections"),
        ("C222", "P222", "allows reflections"),
        ("P222", "C222", None),
        ("P1", "P222", None),
        ("Pmmm", "Pnnn:2", None),
        ("Pnnn:2", "Pmmm", "allows reflections"),
    ],
)
def test_space_group_reintegration_rule(before, after, reason):
    from pal.crystal import symmetry_reintegration_reason

    why = symmetry_reintegration_reason(before, after)
    if reason is None:
        assert why is None
    else:
        assert why is not None and reason in why


@pytest.mark.parametrize(
    "source_group,target_group,cell,next_cell",
    [
        ("P222", "P212121", [44.9, 45.4, 117.6], [45, 46, 118, 90, 90, 90]),
        ("P3121", "P31", [44.9, 44.9, 117.6, 90, 90, 120], [45, 45, 118, 90, 90, 120]),
    ],
)
def test_dataset_crystal_overrides_plan_independent_results(
    factory, db, clock, source_group, target_group, cell, next_cell
):
    from pal.jobs import render_script
    from pal.pipeline import plan_reduce

    samples = factory.data["samples"]
    samples["ctxm"].update(space_group=source_group, unit_cell=cell)
    shared = {"sample": "ctxm"}
    config, scheduler, _ = setup(
        factory,
        db,
        clock,
        [1, 2],
        updates={"samples": samples, "datasets": {"base": shared, "trial": shared}},
    )
    db.annotate([1, 2], {"sample": "ctxm"})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    initial = plan_reduce(config, db, "trial")
    assert len(db.jobs(stage="integrate")) == 2
    assert "reduce_symmetry.py" not in render_script(config, initial)

    factory.write(
        datasets={
            "base": shared,
            "trial": {**shared, "space_group": target_group},
        }
    )
    safe = scheduler.config = factory.load()
    edited = plan_reduce(safe, db, "trial")
    assert edited.inputs["integrate_jobs"] == initial.inputs["integrate_jobs"]
    assert edited.input_hash != initial.input_hash
    assert edited.fingerprint == initial.fingerprint
    impact = compute_impact(config, safe, db)
    assert impact.rerun["integrate"] == []
    assert [c.target for c in impact.rerun["reduce"]] == ["dataset:trial"]
    script = render_script(safe, edited)
    assert f"reduce_symmetry.py {target_group}" in script
    assert f"symmetry.space_group={target_group}" in script

    run_until_idle(scheduler)
    assert len(db.jobs(stage="integrate")) == 2
    assert target_state(safe, db, "reduce", "dataset:trial").status == "current"

    factory.write(
        datasets={
            "base": shared,
            "trial": {**shared, "space_group": target_group, "unit_cell": next_cell},
        }
    )
    changed = scheduler.config = factory.load()
    blocked = dataset_status(changed, db, "trial")
    assert len(blocked.stale) == 2
    assert "indexing unit cell changes" in blocked.missing[1]
    assert target_state(changed, db, "reduce", "dataset:base").status == "current"
    assert set(scheduler.reprocess_stale("integrate", "test")) == set(blocked.stale)
    # Queued jobs survive replanning with their dataset-specific inputs.
    run_until_idle(scheduler)
    complete = dataset_status(changed, db, "trial")
    assert complete.complete
    for job in complete.integrate_jobs.values():
        assert job["state"] == "done"
        sample = job["inputs"]["context"]["sample"]
        assert sample["space_group"] == target_group
        assert sample["unit_cell"] == next_cell
    assert len(db.jobs(stage="integrate")) == 4


def test_override_reuses_prior_integration_per_run(factory, db, clock):
    # Both runs were integrated in P212121. Run 1 additionally has a
    # P222 integration because it belonged to a different dataset.
    shared = {"sample": "ctxm"}
    baseline = {"base": shared, "trial": {**shared, "runs": "1", "space_group": "P222"}}
    old, scheduler, _ = setup(
        factory, db, clock, [1, 2], updates={"datasets": baseline}
    )
    db.annotate([1, 2], {"sample": "ctxm"})
    db.confirm([1, 2], "test")
    run_until_idle(scheduler)
    before = dataset_status(old, db, "trial")
    assert before.complete

    factory.write(datasets={**baseline, "trial": {**shared, "space_group": "P222"}})
    edited = scheduler.config = factory.load()
    state = dataset_status(edited, db, "trial")
    assert state.integrate_jobs[1]["id"] == before.integrate_jobs[1]["id"]
    (handle,) = state.stale
    assert handle.startswith("run:2@") and "@P222@" in handle
    assert "allows reflections excluded" in state.missing[2]
    assert target_state(edited, db, "reduce", "dataset:base").status == "current"

    db.set_mark([2], "frozen", "test")
    frozen = dataset_status(edited, db, "trial")
    assert not frozen.complete and not frozen.stale
    assert "Unfreeze" in frozen.missing[2]


def test_sample_pdb_can_be_downstream_only(factory, db, clock):
    from pal.jobs import render_script
    from pal.pipeline import plan_downstream, plan_reduce

    pdb = factory.data["samples"]["cld"]["pdb"]
    samples = {key: dict(value) for key, value in factory.data["samples"].items()}
    config, scheduler, _ = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld", "tags": ["A"]})
    db.confirm([1], "test")
    run_until_idle(scheduler)

    # By default xia2 gets the sample's PDB as its reference
    plan = plan_reduce(config, db, "cld_a")
    assert plan.hash_inputs["reference"] is not None
    assert f'reference="{pdb}"' in render_script(config, plan)

    # With the toggle off the reduce runs without the reference, and it is
    # out of the input hash; the PDB stays in the recorded context
    samples["cld"]["pdb_in_reduce"] = False
    factory.write(samples=samples)
    turned_off = scheduler.config = factory.load()
    plan_off = plan_reduce(turned_off, db, "cld_a")
    assert plan_off.hash_inputs["reference"] is None
    assert "reference=" not in render_script(turned_off, plan_off)
    assert plan_off.context["sample"]["pdb"] == pdb

    # The finished reduce is now stale, and the preview says so
    assert target_state(turned_off, db, "reduce", "dataset:cld_a").status == "stale"
    impact = compute_impact(config, turned_off, db)
    assert [c.target for c in impact.rerun["reduce"]] == ["dataset:cld_a"]

    # Downstream still fits against the PDB
    down = plan_downstream(turned_off, db, "cld_a", "all")
    assert down.context["sample"]["pdb"] == pdb
    assert f'"{pdb}"' in render_script(turned_off, down)

    # Back on: the earlier result is current again
    samples["cld"].pop("pdb_in_reduce")
    factory.write(samples=samples)
    back_on = scheduler.config = factory.load()
    assert target_state(back_on, db, "reduce", "dataset:cld_a").status == "current"
