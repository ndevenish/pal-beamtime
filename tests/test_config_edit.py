import time
from pathlib import Path

import pytest
from conftest import FakeBackend

from pal.config import config_from_text
from pal.config_edit import (
    ConfigEditor,
    ConflictError,
    EditError,
    delete_entry,
    dump_doc,
    load_doc,
    move_datasets,
    set_approach,
    set_current_approach,
    set_dataset,
    set_range_table,
    set_sample,
    split_ranges,
)
from pal.crystal import check_symmetry
from pal.pipeline import path_name
from pal.scheduler import Scheduler
from pal.watcher import Watcher

EXAMPLE = Path(__file__).parents[1] / "src" / "pal" / "example_config.yaml"


def test_round_trip_keeps_file_exactly():
    text = EXAMPLE.read_text()
    assert dump_doc(load_doc(text)) == text


def test_edits_keep_comments_and_validate():
    doc = load_doc(EXAMPLE.read_text())
    set_sample(
        "lyso",
        {"name": "Lysozyme", "space_group": "P43212", "unit_cell": "79.1 79.1 37.9"},
    )(doc)
    set_range_table("geometry", [("2000-", "/b.expt"), ("1-1999", "/a.expt")])(doc)
    set_approach(
        "integrate",
        "tuned-v2",
        {"extends": "default-v1", "params": {"extra_args": ["min_spot_size=3"]}},
    )(doc)
    set_current_approach("integrate", "tuned-v2")(doc)
    text = dump_doc(doc)
    assert "# Run ranges: N, N-M (inclusive)" in text  # comments survive
    config = config_from_text(text)
    assert config.samples["lyso"].unit_cell == [79.1, 79.1, 37.9, 90, 90, 90]
    assert list(config.geometry) == ["1-1999", "2000-"]  # sorted by run
    name, approach = config.approach("integrate")
    assert name == "tuned-v2"
    assert approach.params == {"extra_args": ["min_spot_size=3"]}
    assert approach.script == config.approach("integrate", "default-v1")[1].script
    assert (
        approach.fingerprint()
        != config.approach("integrate", "default-v1")[1].fingerprint()
    )


def test_dataset_names_as_written():
    doc = load_doc(EXAMPLE.read_text())
    set_dataset("Fe³⁺ TDO", {"runs": "1-5"})(doc)
    config = config_from_text(dump_doc(doc))
    assert config.datasets["Fe³⁺ TDO"].runs == "1-5"
    for bad in ("a/b", "", "  ", "..", "a\tb"):
        with pytest.raises(EditError):
            set_dataset(bad, {"runs": "1-5"})


@pytest.mark.parametrize(
    "name, path",
    [
        ("cld_a", "cld_a"),  # unchanged, so existing paths stay put
        ("Fe³⁺ TDO", "Fe3+_TDO"),
        ("Fe²⁺", "Fe2+"),
        ("Fe³⁻", "Fe3\u2212"),
        ("H₂O", "H2O"),
        ("Å/b", "A_b"),
        ("α-TDO", "_-TDO"),
    ],
)
def test_path_name(name, path):
    assert path_name(name) == path


def test_sample_symmetry_checked():
    assert check_symmetry("P212121", [44.9, 45.4, 117.6, 90, 90, 90]) == []
    assert check_symmetry("P2121", [1, 1, 1, 90, 90, 90])  # not a space group
    assert check_symmetry("P43212", [44.9, 45.4, 117.6, 90, 90, 90])  # a != b
    assert check_symmetry("P6122", [80, 80, 90, 90, 90, 120]) == []
    with pytest.raises(EditError, match="all angles 90"):
        set_sample(
            "x", {"name": "x", "space_group": "P212121", "unit_cell": "1 2 3 90 91 90"}
        )
    with pytest.raises(EditError, match="6 values"):
        set_sample("x", {"name": "x", "space_group": "P1", "unit_cell": "1 2"})
    with pytest.raises(EditError, match="must start with"):
        set_sample("bad key", {"name": "x", "space_group": "P1", "unit_cell": "1 2 3"})


@pytest.mark.parametrize(
    ("given", "saved"),
    [("19", "P212121"), ("P 21 21 21", "P212121"), ("c 1 2 1", "C2"), ("5", "C2")],
)
def test_space_group_number_saved_as_name(given, saved):
    doc = load_doc(EXAMPLE.read_text())
    cell = "40 50 60" if saved == "P212121" else "40 50 60 90 100 90"
    set_sample("x", {"name": "x", "space_group": given, "unit_cell": cell})(doc)
    assert config_from_text(dump_doc(doc)).samples["x"].space_group == saved


@pytest.mark.parametrize("given", ["0", "231", "P2121"])
def test_unknown_space_group_refused(given):
    with pytest.raises(EditError, match="unknown space group"):
        set_sample("x", {"name": "x", "space_group": given, "unit_cell": "40 50 60"})


def test_single_run_range_keys_load():
    text = EXAMPLE.read_text().replace("geometry: {}", "geometry:\n  2362: /x.expt")
    assert config_from_text(text).geometry_for(2362) == Path("/x.expt")


def test_split_ranges():
    rows = [("1-1999", "a"), ("2000-", "b")]
    assert sorted(split_ranges(rows, 1500, 2100, "c")) == [
        ("1-1499", "a"),
        ("1500-2100", "c"),
        ("2101-", "b"),
    ]
    assert split_ranges(rows, 3000, None, "c") == [
        ("1-1999", "a"),
        ("2000-2999", "b"),
        ("3000-", "c"),
    ]
    with pytest.raises(EditError, match="overlaps"):
        set_range_table("mask", [("1-10", "a"), ("5-", "b")])


def test_extends_errors():
    base = EXAMPLE.read_text()
    loop = base.replace(
        "  integrate:\n    current: default-v1",
        "  integrate:\n    current: default-v1\n    available:\n"
        "      a: {extends: b}\n      b: {extends: a}",
    )
    with pytest.raises(ValueError, match="loop"):
        config_from_text(loop)
    missing = base.replace(
        "  integrate:\n    current: default-v1",
        "  integrate:\n    current: default-v1\n    available:\n      a: {extends: zzz}",
    )
    with pytest.raises(ValueError, match="unknown approach"):
        config_from_text(missing)


def processed(factory, clock, runs=(1, 2)):
    """Runs annotated with cld/A, confirmed, integrated and reduced."""
    for run in runs:
        factory.add_run(run)
    config = factory.load()
    from pal.db import Database

    db = Database(config.db_path())
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(200)
    watcher.scan()
    db.annotate(list(runs), {"sample": "cld", "tags": ["A"]})
    db.confirm(list(runs), "test")
    scheduler = Scheduler(config, db, FakeBackend())
    for _ in range(6):
        scheduler.tick()
    return config, db


def test_propose_shows_impact_and_commit_writes(factory, clock):
    config, db = processed(factory, clock)
    editor = ConfigEditor(factory.path, db)
    text, base = editor.read()

    proposal = editor.propose(
        set_sample(
            "cld",
            {
                "name": "Cld",
                "space_group": "P1",
                "unit_cell": "52.7 53.1 55.2 107.2 98.4 110.1",
            },
            "cld",
        ),
        base,
        "Edit sample cld",
    )
    impact = proposal.impact
    assert [c.target for c in impact.rerun["integrate"]] == ["run:1", "run:2"]
    assert impact.rerun["integrate"][0].after == "stale"
    assert [c.target for c in impact.rerun["reduce"]] == ["dataset:cld_a"]
    # Dimple stays current for the existing merge until a new one replaces it.
    assert impact.rerun["downstream"] == []
    assert not impact.blocked
    assert any(line.startswith("+") and "52.7" in line for line in proposal.diff())
    assert factory.path.read_text() == text  # nothing written yet

    editor.commit(proposal.new_text, base, "alice", proposal.message)
    assert "52.7" in factory.path.read_text()
    assert list((factory.root / ".pal-config-history").iterdir())
    log = db.config_edits()
    assert log[0]["who"] == "alice" and "52.7" in log[0]["diff"]

    # A second commit of the same (now stale) preview is refused
    with pytest.raises(ConflictError):
        editor.commit(proposal.new_text, base, "bob", "again")


def test_impact_of_blocking_and_removing(factory, clock):
    config, db = processed(factory, clock)
    editor = ConfigEditor(factory.path, db)
    _, base = editor.read()
    # A geometry table that doesn't cover run 2 blocks it
    impact = editor.propose(
        set_range_table("geometry", [("1", "/g.expt")]), base, "x"
    ).impact
    assert [c.target for c in impact.blocked] == ["run:2"]
    assert any("geometry" in w for w in impact.warnings_added)
    # Deleting a dataset removes its target but leaves results alone
    impact = editor.propose(delete_entry("datasets", "cld_a"), base, "x").impact
    assert impact.removed["reduce"] == ["dataset:cld_a"]
    assert not impact.rerun["reduce"]


def test_hand_edit_between_preview_and_save_conflicts(factory, db):
    editor = ConfigEditor(factory.path, db)
    _, base = editor.read()
    proposal = editor.propose(delete_entry("datasets", "cld_a"), base, "x")
    time.sleep(0.01)
    factory.path.write_text(factory.path.read_text() + "\n# hand edit\n")
    with pytest.raises(ConflictError):
        editor.commit(proposal.new_text, base, "alice", "x")
    with pytest.raises(ConflictError):
        editor.propose(delete_entry("datasets", "cld_a"), base, "x")


def test_invalid_result_refused(factory, db):
    editor = ConfigEditor(factory.path, db)
    _, base = editor.read()
    with pytest.raises(EditError, match="unknown sample"):
        # cld_a names sample cld
        editor.propose(delete_entry("samples", "cld"), base, "x")
    with pytest.raises(EditError):
        editor.propose("visit: [broken", base, "x")


def test_git_commit(factory, db):
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=factory.root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ],
        cwd=factory.root,
        check=True,
    )
    editor = ConfigEditor(factory.path, db, git_commit=True)
    _, base = editor.read()
    proposal = editor.propose(delete_entry("datasets", "cld_split"), base, "Drop split")
    import os

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    os.environ.update(env)
    editor.commit(proposal.new_text, base, "alice", "Drop split")
    log = subprocess.run(
        ["git", "log", "--format=%s%n%b", "-1"],
        cwd=factory.root,
        capture_output=True,
        text=True,
    ).stdout
    assert "Drop split" in log and "alice" in log


def test_distance_table():
    doc = load_doc(EXAMPLE.read_text())
    set_range_table("distance", [("5-", "147.5"), ("1-4", "150")])(doc)
    config = config_from_text(dump_doc(doc))
    assert config.nexus.distance == {"1-4": 150.0, "5-": 147.5}
    # Emptying the table removes it, and the nexus section if nothing else is there
    set_range_table("distance", [])(doc)
    assert config_from_text(dump_doc(doc)).nexus.distance == {}
    with pytest.raises(EditError, match="not a number"):
        set_range_table("distance", [("1-", "far")])
    with pytest.raises(EditError, match="positive"):
        set_range_table("distance", [("1-", "-3")])
    with pytest.raises(EditError, match="needs both a run range and a distance"):
        set_range_table("distance", [("1-", "")])


def test_adding_the_first_approach_of_a_stage_keeps_the_current_one(factory):
    doc = load_doc(factory.path.read_text())
    set_approach(
        "integrate", "tuned-v2", {"extends": "default-v1", "params": {"x": 1}}
    )(doc)
    config = config_from_text(dump_doc(doc), factory.path)
    assert config.approaches["integrate"].current == "default-v1"
    assert "tuned-v2" in config.approaches["integrate"].available


def test_moving_the_datasets_of_an_approach(factory):
    doc = load_doc(factory.path.read_text())
    set_approach("integrate", "v2", {"extends": "default-v1", "params": {"x": 1}})(doc)
    set_approach("integrate", "v3", {"extends": "default-v1", "params": {"x": 2}})(doc)
    doc["datasets"]["a"] = {"sample": "cld", "approaches": {"integrate": "v2"}}
    doc["datasets"]["b"] = {"sample": "cld", "integrate_approach": "v2"}
    doc["datasets"]["c"] = {"sample": "cld", "approaches": {"integrate": "v3"}}
    moved = load_doc(dump_doc(doc))
    move_datasets("integrate", "v2", "v3")(moved)
    config = config_from_text(dump_doc(moved), factory.path)
    assert [config.datasets[n].approaches["integrate"] for n in "abc"] == ["v3"] * 3
    # Nothing else changed in the file
    assert {
        n: config.datasets[n].approaches for n in config.datasets if n not in "abc"
    } == {
        n: config_from_text(dump_doc(doc), factory.path).datasets[n].approaches
        for n in config.datasets
        if n not in "abc"
    }
    with pytest.raises(EditError, match="No dataset uses"):
        move_datasets("integrate", "v2", "v3")(moved)
    # No target: the pin (and the older key) goes, so they follow the current one
    cleared = load_doc(dump_doc(doc))
    move_datasets("integrate", "v2", None)(cleared)
    after = config_from_text(dump_doc(cleared), factory.path)
    assert "integrate" not in after.datasets["a"].approaches
    assert "integrate" not in after.datasets["b"].approaches
    assert after.datasets["c"].approaches["integrate"] == "v3"
    with pytest.raises(EditError, match="already use"):
        move_datasets("integrate", "v2", "v2")
    with pytest.raises(EditError, match="can't be chosen"):
        move_datasets("characterise", "v2", "v3")


def test_extends_merges_params():
    """A list param adds to the inherited one, tables merge key by key, and
    anything else replaces the inherited value."""
    text = EXAMPLE.read_text().replace(
        "  integrate:\n    current: default-v1",
        "  integrate:\n    current: default-v1\n    available:\n"
        "      a:\n        extends: experimental-v1\n"
        "        params: {extra_args: [x=1, y=2], nproc: 4, t: {p: 1, q: 2}}\n"
        "      b:\n        extends: a\n"
        "        params: {extra_args: [z=3], nproc: 8, t: {q: 3}}",
    )
    b = config_from_text(text).approach("integrate", "b")[1]
    assert b.params == {
        "module": "dials/experimental",
        "extra_args": ["x=1", "y=2", "z=3"],
        "nproc": 8,
        "t": {"p": 1, "q": 3},
    }
