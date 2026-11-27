import pytest

from pal import auto_annotate
from pal.auto_annotate import BURST_GAP, DEFAULT_PERIOD, MIN_PERIOD, bursts, expiry
from pal.db import Database

MIN = 60.0


def _burst(start: float, n: int = 5) -> list[float]:
    """n runs over ~a minute and a half, arriving out of order."""
    return [start + (i * 37) % 100 for i in range(n)]


def _run(db: Database, run: int) -> dict:
    row = db.run(run)
    assert row is not None
    return row


def _active(db: Database) -> dict:
    rule = db.auto_annotation()
    assert rule is not None
    return rule


def test_bursts_group_runs_arriving_together():
    times = _burst(0) + _burst(11 * MIN) + _burst(22 * MIN) + [22 * MIN + 100]
    assert bursts(times) == [0, 11 * MIN, 22 * MIN]
    # A pause longer than BURST_GAP starts a new one
    assert bursts([0, BURST_GAP + 1]) == [0, BURST_GAP + 1]


def test_expiry_is_latest_gap_plus_median_gap():
    # Bursts 10 min apart, then one that took 20 min
    times = _burst(0) + _burst(10 * MIN) + _burst(20 * MIN) + _burst(40 * MIN)
    e = expiry(times, created_at=0)
    assert e.latest_gap == 20 * MIN
    assert e.median_gap == 10 * MIN
    assert e.last_arrival == max(times)
    assert e.deadline == pytest.approx(max(times) + (10 + 20) * MIN)


def test_expiry_floor_default_and_counting_from_when_set():
    assert expiry([0, 3 * MIN], created_at=0).period == MIN_PERIOD
    e = expiry(_burst(0), created_at=0)
    assert e.latest_gap is None and e.period == DEFAULT_PERIOD
    # Set long after the last run: counts from then
    assert expiry(_burst(0), created_at=5000).deadline == 5000 + DEFAULT_PERIOD


def _add(db: Database, run: int, at: float) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO runs(run, first_seen) VALUES (?, ?)", (run, at))


def _rule(db: Database, now: float, from_run: int = 0) -> int:
    spec = {
        "from_run": from_run,
        "changes": {"sample": "cld", "chip": None},
        "add_tags": ["a"],
    }
    return db.start_auto_annotation(spec, "me", now)


def test_applies_to_new_runs_until_they_stop(tmp_path):
    db = Database(tmp_path / "pal.db")
    for i, start in enumerate((0, 10 * MIN, 20 * MIN)):
        for j, t in enumerate(_burst(start, 3)):
            _add(db, 1 + 3 * i + j, t)
    db.annotate([1], {"chip": "old"})
    _rule(db, 22 * MIN)  # deadline: 22 + 10 + 10 min
    assert auto_annotate.step(db, 23 * MIN) == []

    _add(db, 10, 30 * MIN)
    _add(db, 11, 30 * MIN + 5)
    assert auto_annotate.step(db, 30 * MIN + 10) == [10, 11]
    run = _run(db, 10)
    assert run["sample"] == "cld" and run["tags"] == ["a"] and run["chip"] is None
    assert _run(db, 9)["sample"] is None  # seen before it was set
    assert db.annotation_log(10)[0]["who"] == "auto (me)"
    assert _active(db)["runs"] == [10, 11]
    # Applied once
    assert auto_annotate.step(db, 31 * MIN) == []

    # The 30-min arrival pushed the deadline to 30 + 10 (latest) + 10 (median)
    assert auto_annotate.step(db, 49 * MIN) == []
    assert db.auto_annotation() is not None
    assert auto_annotate.step(db, 51 * MIN) == []
    assert db.auto_annotation() is None
    last = db.last_auto_annotation()
    assert last is not None
    assert last["end_reason"] == "expired"
    assert last["ended_at"] == pytest.approx(30 * MIN + 5 + 20 * MIN)


def test_late_runs_are_not_annotated(tmp_path):
    """After a restart the first pass finds runs that arrived after the
    deadline: they don't get the annotation and the rule ends."""
    db = Database(tmp_path / "pal.db")
    _add(db, 1, 0)
    _rule(db, 0)
    _add(db, 2, DEFAULT_PERIOD - 1)
    _add(db, 3, DEFAULT_PERIOD + 5 * MIN)  # in time only counting from run 2
    _add(db, 4, 3 * DEFAULT_PERIOD)
    assert auto_annotate.step(db, 3 * DEFAULT_PERIOD) == [2]
    assert _run(db, 3)["sample"] is None and _run(db, 4)["sample"] is None
    assert db.auto_annotation() is None


def test_a_new_rule_replaces_the_old(tmp_path):
    db = Database(tmp_path / "pal.db")
    first = _rule(db, 0)
    second = _rule(db, 10)
    assert _active(db)["id"] == second
    with db.connect() as conn:
        row = conn.execute(
            "SELECT end_reason FROM auto_annotations WHERE id=?", (first,)
        ).fetchone()
    assert row[0] == "replaced"


def test_only_runs_in_range_are_annotated_but_all_count_as_arrivals(tmp_path):
    db = Database(tmp_path / "pal.db")
    _rule(db, 0, from_run=10)
    _add(db, 5, 60)  # a re-collected low number
    _add(db, 10, 90)
    assert auto_annotate.step(db, 100) == [10]
    assert _run(db, 5)["sample"] is None
    # Run 5's arrival was taken in, not left to look new
    assert _active(db)["applied_until"] == 90
    _add(db, 3, DEFAULT_PERIOD)  # extends it, out of range
    _add(db, 11, DEFAULT_PERIOD + 10)
    assert auto_annotate.step(db, DEFAULT_PERIOD + 20) == [11]


def test_combine_layers_a_new_spec_over_the_active_one():
    old = {
        "from_run": 325,
        "changes": {"chip": "Damascus"},
        "add_tags": ["FeO3"],
        "remove_tags": [],
    }
    new = {"from_run": 330, "changes": {}, "add_tags": [], "remove_tags": ["Fe3"]}
    assert auto_annotate.combine(old, new) == {
        "from_run": 330,
        "changes": {"chip": "Damascus"},
        "add_tags": ["FeO3"],
        "remove_tags": ["Fe3"],
    }
    # The newer edit wins per field and per tag
    newer = {"changes": {"chip": "Erbil"}, "add_tags": ["Fe3"], "remove_tags": ["FeO3"]}
    assert auto_annotate.combine(old, newer) == {
        "from_run": 0,
        "changes": {"chip": "Erbil"},
        "add_tags": ["Fe3"],
        "remove_tags": ["FeO3"],
    }
    # Setting the whole tag list drops the older tag edits
    whole = {"changes": {"tags": ["x"]}, "add_tags": [], "remove_tags": []}
    assert auto_annotate.combine(old, whole)["add_tags"] == []
