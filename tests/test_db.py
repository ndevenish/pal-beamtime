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
