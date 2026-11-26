import pytest

from pal.jobs import render_script
from pal.pipeline import Unresolvable, plan_integrate, target_state
from pal.watcher import Watcher


def ready_runs(factory, db, clock, runs):
    config = factory.load()
    for run in runs:
        factory.add_run(run)
    factory.add_run(max(runs) + 1)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    return config


def test_missing_sample_is_unresolvable(factory, db, clock):
    config = ready_runs(factory, db, clock, [1])
    with pytest.raises(Unresolvable, match="no sample"):
        plan_integrate(config, db, 1)


def test_not_ready_is_unresolvable(factory, db, clock):
    config = factory.load()
    factory.add_run(1)
    Watcher(config, db, clock=clock).scan()
    db.annotate([1], {"sample": "cld"})
    with pytest.raises(Unresolvable, match="not ready"):
        plan_integrate(config, db, 1)


def test_geometry_required_once_configured(factory, db, clock, tmp_path):
    geom = tmp_path / "g.expt"
    geom.write_text("{}")
    factory.write(geometry={"5-": str(geom)})
    config = ready_runs(factory, db, clock, [1, 5])
    db.annotate([1, 5], {"sample": "cld"})
    with pytest.raises(Unresolvable, match="geometry"):
        plan_integrate(config, db, 1)
    plan = plan_integrate(config, db, 5)
    assert plan.context["geometry"] == str(geom)


def test_nexus_distance(factory, db, clock):
    factory.write(nexus={"distance": {"5-": 147.5}})
    config = ready_runs(factory, db, clock, [1, 5])
    db.annotate([1, 5], {"sample": "cld"})
    # Not covered: the file's own distance
    uncovered = plan_integrate(config, db, 1)
    assert uncovered.context["images"][0].endswith("0000001.nxs")
    assert " -d " not in render_script(config, uncovered)
    plan = plan_integrate(config, db, 5)
    # Its own .nxs, so a changed distance is never served a stale file
    assert plan.context["images"][0].endswith("0000005_147.5mm.nxs")
    assert '-o "' + plan.context["nxs_file"] + '" -d 147.5\n' in render_script(
        config, plan
    )

    factory.write(nexus={"distance": {"5-": 150}})
    changed = plan_integrate(factory.load(), db, 5)
    assert changed.input_hash != plan.input_hash
    assert changed.context["images"][0].endswith("0000005_150mm.nxs")


def test_plan_and_hash(factory, db, clock):
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld", "chip": "alpha"})
    plan = plan_integrate(config, db, 1)
    assert plan.context["make_nxs"] is True
    assert plan.context["images"][0].endswith("0000001.nxs")
    assert plan.context["sample"]["space_group"] == "P1"
    script = render_script(config, plan)
    assert "xia2.ssx" in script and "space_group=P1" in script
    assert "pal.rayonix2nxs" in script
    assert "ssx_results.py" in script

    # Chip and notes do not change processing; sample does
    db.annotate([1], {"chip": "beta", "notes": "hello"})
    assert plan_integrate(config, db, 1).input_hash == plan.input_hash
    db.annotate([1], {"sample": "ctxm"})
    assert plan_integrate(config, db, 1).input_hash != plan.input_hash


def test_workdir_includes_approach_and_hash(factory, db, clock):
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    plan = plan_integrate(config, db, 1)
    wd = plan.workdir(config)
    assert wd.parent.name == "default-v1"
    assert wd.name.startswith("0000001-")
    assert wd.parts[-3] == "integrate"


def test_target_state_never(factory, db, clock):
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    assert target_state(config, db, "integrate", "run:1").status == "never"
