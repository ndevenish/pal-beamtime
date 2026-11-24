import time
from pathlib import Path

import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient

from pal.config import config_from_text
from pal.config_edit import (
    ConfigEditor,
    ConflictError,
    EditError,
    delete_entry,
    dump_doc,
    load_doc,
    set_approach,
    set_current_approach,
    set_range_table,
    set_sample,
    split_ranges,
)
from pal.crystal import check_symmetry
from pal.scheduler import Scheduler
from pal.watcher import Watcher
from pal.web.app import create_app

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
    db.annotate(list(runs), {"sample": "cld", "condition": "A"})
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
    assert impact.rerun["downstream"]  # dimple on the old merge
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


# Through the web UI


@pytest.fixture
def client(factory, clock):
    factory.add_run(1)
    factory.add_run(2)
    app = create_app(factory.path, backend=FakeBackend(), background=False)
    engine = app.state.engine
    engine.watcher.clock = clock
    engine.watcher.scan()
    clock.advance(200)
    engine.watcher.scan()
    with TestClient(app) as c:
        yield c, engine


def _base(engine):
    return engine.editor.read()[1]


def _commit_from_preview(client, html: str, who="alice"):
    import re
    from html import unescape

    def find(pattern: str) -> str:
        match = re.search(pattern, html, re.S)
        assert match, pattern
        return match.group(1)

    new_text = unescape(find(r'<textarea name="new_text" hidden>(.*?)</textarea>'))
    base = find(r'name="base_hash" value="([0-9a-f]+)"')
    message = unescape(find(r'name="message" size="50" value="([^"]*)"'))
    return client.post(
        "/config/commit",
        data={
            "new_text": new_text,
            "base_hash": base,
            "who": who,
            "message": message,
            "return_to": "/config/samples",
        },
        follow_redirects=False,
    )


def test_config_pages_render(client):
    c, _ = client
    for page in [
        "/config",
        "/config/samples",
        "/config/datasets",
        "/config/ranges/geometry",
        "/config/ranges/mask",
        "/config/approaches",
        "/config/raw",
        "/config/history",
    ]:
        assert c.get(page).status_code == 200, page
    assert c.get("/config/ranges/other").status_code == 404


def test_add_sample_through_ui(client):
    c, engine = client
    data = {
        "base_hash": _base(engine),
        "original": "",
        "key": "lyso",
        "name": "Lysozyme",
        "space_group": "P43212",
        "unit_cell": "79.1 79.1 38.0 90 90 90",
    }
    preview = c.post("/config/samples", data=data)
    assert preview.status_code == 200
    assert "Check before saving" in preview.text and "+  lyso:" in preview.text
    response = _commit_from_preview(c, preview.text)
    assert response.status_code == 303
    assert "lyso" in engine.config.samples  # reloaded straight away
    assert engine.db.config_edits()[0]["message"] == "Add sample lyso"
    assert "Saved." in c.get("/config/samples?saved=1").text

    # Bad cell: the form comes back with the error and what was typed
    bad = c.post(
        "/config/samples", data={**data, "key": "lyso2", "unit_cell": "79 80 38"}
    )
    assert bad.status_code == 400
    assert "needs a = b" in bad.text and 'value="lyso2"' in bad.text


def test_sample_in_use_cannot_be_deleted_or_renamed(client):
    c, engine = client
    engine.db.annotate([1], {"sample": "ctxm"})
    r = c.post(
        "/config/samples/delete", data={"base_hash": _base(engine), "key": "ctxm"}
    )
    assert r.status_code == 400 and "in use" in r.text
    r = c.post(
        "/config/samples",
        data={
            "base_hash": _base(engine),
            "original": "ctxm",
            "key": "ctxm2",
            "name": "x",
            "space_group": "P212121",
            "unit_cell": "44.9 45.4 117.6",
        },
    )
    assert r.status_code == 400 and "be renamed" in r.text


def test_dataset_match_preview_and_edit(client):
    c, engine = client
    engine.db.annotate([1, 2], {"sample": "cld", "condition": "B"})
    engine.db.confirm([1], "t")
    r = c.post("/config/datasets/match", data={"sample": "cld", "condition": "B"})
    assert "2 runs match (1 confirmed): 1-2" in r.text
    preview = c.post(
        "/config/datasets",
        data={
            "base_hash": _base(engine),
            "original": "",
            "name": "cld_b2",
            "sample": "cld",
            "condition": "B",
            "runs": "1-",
        },
    )
    assert preview.status_code == 200 and "New reduce targets" in preview.text
    assert (
        c.post(
            "/config/datasets", data={"base_hash": _base(engine), "name": "x"}
        ).status_code
        == 400
    )


def test_geometry_split_and_conflict(client, factory):
    c, engine = client
    geom = factory.root / "g.expt"
    geom.write_text("{}")
    preview = c.post(
        "/config/ranges/geometry/split",
        data={"base_hash": _base(engine), "start": "1", "end": "", "path": str(geom)},
    )
    assert preview.status_code == 200 and "1-:" in preview.text
    # Someone edits the file by hand before the save
    factory.path.write_text(factory.path.read_text() + "\n")
    r = _commit_from_preview(c, preview.text)
    assert r.status_code == 400 and "changed since the preview" in r.text
    assert engine.config.geometry == {}


def test_approach_new_and_current(client):
    c, engine = client
    preview = c.post(
        "/config/approaches/save",
        data={
            "base_hash": _base(engine),
            "stage": "integrate",
            "name": "tuned-v2",
            "extends": "default-v1",
            "params": "extra_args: [min_spot_size=3]",
            "make_current": "1",
        },
    )
    assert preview.status_code == 200, preview.text
    _commit_from_preview(c, preview.text)
    assert engine.config.approaches["integrate"].current == "tuned-v2"
    bad = c.post(
        "/config/approaches/save",
        data={
            "base_hash": _base(engine),
            "stage": "integrate",
            "name": "x",
            "extends": "default-v1",
            "params": "- a",
        },
    )
    assert bad.status_code == 400 and "mapping" in bad.text


def test_raw_editor(client):
    c, engine = client
    text, base = engine.editor.read()
    bad = c.post(
        "/config/raw", data={"base_hash": base, "text": text.replace("ue_test_SFX", "")}
    )
    assert bad.status_code == 400 and "Not saved" in bad.text
    preview = c.post(
        "/config/raw",
        data={"base_hash": base, "text": text + "# note\n", "message": "note"},
    )
    assert preview.status_code == 200 and "No existing result" in preview.text
