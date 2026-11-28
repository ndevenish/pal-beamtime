"""Datasets pinned to an integrate approach (DatasetRule.integrate_approach)."""

from test_scheduler import run_until_idle, setup

from pal.config_edit import compute_impact
from pal.pipeline import (
    dataset_status,
    integrate_approaches,
    target_state,
)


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
            cld_a_v2={"sample": "cld", "tags": ["A"], "integrate_approach": "v2"},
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
            trial={"sample": "cld", "runs": "2", "integrate_approach": "v2"},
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
    assert integrate_approaches(config, db.run(1)) == ["default-v1"]

    assert list(scheduler.reprocess_stale("integrate", "test")) == ["run:2@v2"]
    run_until_idle(scheduler)
    assert target_state(config, db, "integrate", "run:2@v2").status == "current"
    assert target_state(config, db, "reduce", "dataset:trial").status == "current"
    assert target_state(config, db, "reduce", "dataset:cld_a").status == "current"

    # Widening the trial: run 1 waits for a person with v2 too
    factory.write(
        datasets=_datasets(
            factory, trial={"sample": "cld", "runs": "1-2", "integrate_approach": "v2"}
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
        "datasets": {"trial": {"sample": "cld", "integrate_approach": "v2"}},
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
            factory, trial={"sample": "cld", "tags": ["A"], "integrate_approach": "v2"}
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
