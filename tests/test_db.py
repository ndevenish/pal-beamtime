import pytest

from pal.db import Database


def test_sees_writes_from_another_connection(tmp_path):
    """The kept-open connection must not hold a stale snapshot: other
    processes (`pal confirm`, cron `pal tick`) write to the same file."""
    path = tmp_path / "pal.db"
    db, other = Database(path), Database(path)
    db.upsert_file("/a.h5", 1, "rayonix", 10, 1.0, 1.0)
    assert db.run(1) is not None
    assert db.run(2) is None
    other.upsert_file("/b.h5", 2, "rayonix", 10, 1.0, 1.0)
    assert db.run(2) is not None
    assert db.version() == other.version()


def test_outermost_connect_owns_the_transaction(tmp_path):
    path = tmp_path / "pal.db"
    db = Database(path)
    with pytest.raises(RuntimeError), db.connect() as conn:
        conn.execute("INSERT INTO runs(run, first_seen) VALUES (1, 0)")
        with db.connect() as inner:
            inner.execute("INSERT INTO runs(run, first_seen) VALUES (2, 0)")
        raise RuntimeError
    assert Database(path).runs() == []


def _job(db, state):
    job_id = db.create_job(
        stage="integrate",
        target="run:1",
        approach="a",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir="/w",
    )
    db.update_job(job_id, state=state)
    return job_id


def test_clear_failed_jobs_from_the_lists(tmp_path):
    db = Database(tmp_path / "pal.db")
    failed, done, cancelled = (_job(db, s) for s in ("failed", "done", "cancelled"))
    assert db.set_cleared([failed, done, cancelled], "me", True) == 2
    assert [j["id"] for j in db.jobs(cleared=False)] == [done]
    assert {j["id"] for j in db.jobs(cleared=True)} == {failed, cancelled}
    assert len(db.jobs()) == 3  # still there
    assert (db.job(failed) or {})["cleared_by"] == "me"
    version = db.version()
    assert db.set_cleared([failed], "me", True) == 0  # already: no change
    assert db.version() == version
    assert db.set_cleared([failed], None, False) == 1
    assert (db.job(failed) or {})["cleared_at"] is None


def test_old_database_gets_the_new_columns(tmp_path):
    import sqlite3

    path = tmp_path / "pal.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, stage TEXT NOT NULL, "
        "target TEXT NOT NULL, approach TEXT NOT NULL, fingerprint TEXT NOT NULL, "
        "input_hash TEXT NOT NULL, inputs TEXT NOT NULL DEFAULT '{}', "
        "workdir TEXT NOT NULL, state TEXT NOT NULL, backend TEXT, backend_id TEXT, "
        "created_at REAL NOT NULL, submitted_at REAL, finished_at REAL, "
        "exit_code INTEGER, message TEXT, stats TEXT, requested_by TEXT)"
    )
    conn.commit()
    conn.close()
    db = Database(path)
    job_id = _job(db, "failed")
    assert db.set_cleared([job_id], "me", True) == 1


def test_marks(tmp_path):
    db = Database(tmp_path / "pal.db")
    db.upsert_file("/r/1.h5", 1, "rayonix", 10, 1.0, 1.0)
    db.upsert_file("/r/2.h5", 2, "rayonix", 10, 1.0, 1.0)
    assert db.set_mark([1, 2], "non-diffracting", "me") == 2
    one = db.run(1) or {}
    assert one["bad"] and one["mark"] == "non-diffracting"
    assert db.set_mark([1], "non-diffracting") == 0
    assert db.set_mark([1], None) == 1
    one = db.run(1) or {}
    assert not one["bad"] and one["mark"] is None
    assert [(e["old"], e["new"]) for e in db.annotation_log(1)] == [
        ("non-diffracting", None),
        (None, "non-diffracting"),
    ]


def test_old_bad_runs_are_marked_bad(tmp_path):
    import sqlite3

    path = tmp_path / "pal.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE runs (run INTEGER PRIMARY KEY, first_seen REAL NOT NULL, "
        "ready_at REAL, n_frames INTEGER, confirmed_at REAL, confirmed_by TEXT, "
        "bad INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute("INSERT INTO runs(run, first_seen, bad) VALUES (1, 0, 1), (2, 0, 0)")
    conn.commit()
    conn.close()
    db = Database(path)
    assert (db.run(1) or {})["mark"] == "bad"
    assert (db.run(2) or {})["mark"] is None
