import json
import sqlite3

import pytest

from pal.db import Database
from pal.jobs import render_script
from pal.pipeline import Unresolvable, plan_integrate, target_state
from pal.watcher import Watcher


def ready_runs(factory, db, clock, runs):
    config = factory.load()
    for run in runs:
        factory.add_run(run)
    factory.add_run(max(runs) + 1, writing=True)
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
    with pytest.raises(Unresolvable, match="nexus distance"):
        plan_integrate(config, db, 1)
    plan = plan_integrate(config, db, 5)
    # One .nxs per run, with the file's own values; the distance goes to import
    assert plan.context["images"][0].endswith("/0000005.nxs")
    script = render_script(config, plan)
    assert plan.context["images"] == [plan.context["nxs_file"]]
    assert "geometry.detector.distance = 147.5\n" in script
    assert "    dials_import.phil=import.phil \\\n" in script

    factory.write(nexus={"distance": {"5-": 150}})
    changed = plan_integrate(factory.load(), db, 5)
    assert changed.input_hash != plan.input_hash
    assert changed.context["nxs_file"] == plan.context["nxs_file"]
    assert "geometry.detector.distance = 150" in render_script(factory.load(), changed)


def test_refined_geometry_beats_nexus_distance(factory, db, clock, tmp_path):
    geom = tmp_path / "g.expt"
    geom.write_text("{}")
    factory.write(nexus={"distance": {"1-": 147.5}}, geometry={"1-": str(geom)})
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    script = render_script(config, plan_integrate(config, db, 1))
    assert f'reference_geometry="{geom}"' in script
    assert "distance" not in script and "import.phil" not in script


def test_refining_geometry_per_run(factory, db, clock, tmp_path):
    """refine-v1 and pedestal-refine-v1 start from the geometry and refine
    it per run; default-v1's fingerprint isn't affected."""
    geom = tmp_path / "g.expt"
    geom.write_text("{}")
    factory.write(geometry={"1-": str(geom)})
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    for name in ("refine-v1", "pedestal-refine-v1"):
        script = render_script(config, plan_integrate(config, db, 1, name))
        assert f'starting_geometry="{geom}"' in script
        assert "reference_geometry" not in script
    script = render_script(config, plan_integrate(config, db, 1, "pedestal-refine-v1"))
    assert "pedestal = 10" in script


def test_experimental_integrate_loads_module(factory, db, clock):
    factory.write()
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    script = render_script(config, plan_integrate(config, db, 1, "experimental-v1"))
    assert script.index("module load dials/experimental") < script.index("xia2.ssx")
    assert "module load" not in render_script(config, plan_integrate(config, db, 1))


def test_experimental_refine_starts_from_the_geometry(factory, db, clock, tmp_path):
    geom = tmp_path / "g.expt"
    geom.write_text("{}")
    factory.write(geometry={"1-": str(geom)})
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    script = render_script(
        config, plan_integrate(config, db, 1, "experimental-refine-v1")
    )
    assert script.index("module load dials/experimental") < script.index("xia2.ssx")
    assert f'starting_geometry="{geom}"' in script
    assert "reference_geometry" not in script
    # experimental-v1 is as it was
    other = render_script(config, plan_integrate(config, db, 1, "experimental-v1"))
    assert f'reference_geometry="{geom}"' in other


def test_plan_and_hash(factory, db, clock):
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld", "chip": "alpha"})
    plan = plan_integrate(config, db, 1)
    assert plan.context["nxs_file"] == plan.context["images"][0]
    assert plan.context["images"][0].endswith("0000001.nxs")
    assert plan.context["sample"]["space_group"] == "P1"
    script = render_script(config, plan)
    assert "xia2.ssx" in script and "space_group=P1" in script
    assert "rayonix2nxs" not in script  # the server makes the .nxs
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


def test_condition_annotation_becomes_a_tag(tmp_path):
    # Databases from before `condition` was dropped: its value joins the tags
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE annotations (run INTEGER PRIMARY KEY, sample TEXT, chip TEXT,"
        " condition TEXT, tags TEXT NOT NULL DEFAULT '[]', notes TEXT,"
        " updated_at REAL)"
    )
    conn.executemany(
        "INSERT INTO annotations (run, condition, tags) VALUES (?, ?, ?)",
        [(1, "16ms", json.dumps(["NaSCN"])), (2, None, "[]"), (3, "x", '["x"]')],
    )
    conn.commit()
    conn.close()
    db = Database(path)
    with db.connect() as c:
        columns = {r[1] for r in c.execute("PRAGMA table_info(annotations)")}
        tags = dict(c.execute("SELECT run, tags FROM annotations").fetchall())
    assert "condition" not in columns
    assert {k: json.loads(v) for k, v in tags.items()} == {
        1: ["NaSCN", "16ms"],
        2: [],
        3: ["x"],
    }


def test_pedestal_approach(factory, db, clock):
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    default = render_script(config, plan_integrate(config, db, 1))
    assert "import.phil" not in default

    factory.write(
        approaches={
            "integrate": {
                "current": "low-gain",
                "available": {
                    "low-gain": {"extends": "pedestal-v1", "params": {"gain": 0.5}}
                },
            }
        }
    )
    config = factory.load()
    script = render_script(config, plan_integrate(config, db, 1))
    assert "  gain = 0.5\n  pedestal = 10\n  trusted_range = 1 65534\n" in script
    assert "    dials_import.phil=import.phil \\\n" in script
    # Otherwise the same script
    tail = default[default.index("    steps=") :]
    assert script.endswith(tail)
    assert script.replace("    dials_import.phil=import.phil \\\n", "").endswith(
        default[default.index("xia2.ssx \\") :]
    )


def test_spotfinding_phil(factory, db, clock):
    config = ready_runs(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    default_plan = plan_integrate(config, db, 1)
    default = render_script(config, default_plan)
    assert "spotfinding.phil" not in default

    def with_phil(text):
        factory.write(
            approaches={
                "integrate": {
                    "current": "rings",
                    "available": {
                        "rings": {
                            "extends": "default-v1",
                            "params": {"spotfinding_phil": text},
                        }
                    },
                }
            }
        )
        config = factory.load()
        plan = plan_integrate(config, db, 1)
        return plan, render_script(config, plan)

    phil = "spotfinder.filter.resolution_range = 3.49 3.65\n"
    plan, script = with_phil(phil)
    # Quoted heredoc: the phil text is written without shell expansion
    assert (
        "cat > spotfinding.phil <<'PAL_PHIL_EOF'\n"
        "spotfinder.filter.resolution_range = 3.49 3.65\n"
        "PAL_PHIL_EOF\n"
    ) in script
    assert "    spotfinding.phil=spotfinding.phil \\\n" in script
    assert plan.input_hash != default_plan.input_hash
    # The phil text is part of the hash, so changing it makes results stale
    other, _ = with_phil("spotfinder.filter.resolution_range = 4.25 4.6\n")
    assert other.input_hash != plan.input_hash


def test_memoized_reuses_reads_only_inside(factory, db, clock, tmp_path):
    from pal.pipeline import dataset_status, file_identity, memoized

    config = ready_runs(factory, db, clock, [1])
    f = tmp_path / "f"
    f.write_text("a")
    with memoized():
        before = file_identity(f)
        f.write_text("longer")
        assert file_identity(f) == before  # read once in the block
        assert dataset_status(config, db, "cld_a") is dataset_status(
            config, db, "cld_a"
        )
    assert file_identity(f) != before
    assert dataset_status(config, db, "cld_a") is not dataset_status(
        config, db, "cld_a"
    )
