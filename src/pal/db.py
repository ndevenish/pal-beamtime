"""SQLite state: everything pal discovers or decides. Humans never edit this."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import Any, overload

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run INTEGER PRIMARY KEY,
    first_seen REAL NOT NULL,
    ready_at REAL,
    n_frames INTEGER,
    confirmed_at REAL,
    confirmed_by TEXT,
    -- Marked not for processing: `bad` is set whenever `mark` (the reason,
    -- one of the config's run_marks) is, and is what processing checks
    bad INTEGER NOT NULL DEFAULT 0,
    mark TEXT
);
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    run INTEGER NOT NULL,
    detector TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    first_seen REAL NOT NULL,
    last_change REAL NOT NULL,
    ready_at REAL,
    n_frames INTEGER,
    expected_frames INTEGER,
    check_error TEXT
);
CREATE INDEX IF NOT EXISTS files_run ON files(run);
CREATE TABLE IF NOT EXISTS size_history (
    path TEXT NOT NULL,
    at REAL NOT NULL,
    size INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS annotations (
    run INTEGER PRIMARY KEY,
    sample TEXT,
    chip TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    notes TEXT,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS annotation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run INTEGER NOT NULL,
    field TEXT NOT NULL,
    old TEXT,
    new TEXT,
    at REAL NOT NULL,
    who TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage TEXT NOT NULL,
    target TEXT NOT NULL,
    approach TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    inputs TEXT NOT NULL DEFAULT '{}',
    workdir TEXT NOT NULL,
    state TEXT NOT NULL,
    backend TEXT,
    backend_id TEXT,
    queue_backend TEXT,
    promoted_at REAL,
    created_at REAL NOT NULL,
    submitted_at REAL,
    -- When the job script began, from the .started file it writes
    started_at REAL,
    finished_at REAL,
    exit_code INTEGER,
    message TEXT,
    stats TEXT,
    condor_usage TEXT,
    requested_by TEXT,
    cleared_at REAL,
    cleared_by TEXT,
    -- Held by a person (from the Jobs page): not submitted while set, and a
    -- submitted job is removed from the backend. Always state 'held'
    held_at REAL,
    held_by TEXT,
    -- An XES calibration a person dropped: left off the XES calibration
    -- page's foil runs (and out of use), but kept
    dropped_at REAL,
    dropped_by TEXT
);
CREATE INDEX IF NOT EXISTS jobs_target ON jobs(stage, target);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    dataset TEXT NOT NULL,
    label TEXT NOT NULL,
    path TEXT NOT NULL,
    stats TEXT
);
CREATE TABLE IF NOT EXISTS published (
    key TEXT PRIMARY KEY,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dataset_favorites (
    who TEXT NOT NULL,
    dataset TEXT NOT NULL,
    favorite INTEGER NOT NULL,
    PRIMARY KEY (who, dataset)
);
CREATE TABLE IF NOT EXISTS config_edits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    who TEXT,
    message TEXT,
    old_hash TEXT,
    new_hash TEXT,
    diff TEXT
);
-- Annotations applied to each new run as it appears, until expired or stopped.
-- At most one has ended_at NULL. `spec` is {changes, add_tags, remove_tags} as
-- Database.annotate takes them; `runs` the runs it has been applied to.
CREATE TABLE IF NOT EXISTS auto_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    spec TEXT NOT NULL,
    created_at REAL NOT NULL,
    created_by TEXT,
    applied_until REAL NOT NULL,
    runs TEXT NOT NULL DEFAULT '[]',
    ended_at REAL,
    ended_by TEXT,
    end_reason TEXT
);
-- Events for the header's bell (notifications.py), posted by Database.notify.
-- `key`, when given, makes a repeat a no-op (e.g. one per job).
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT UNIQUE,
    at REAL NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    job_id INTEGER,
    link TEXT,
    link_label TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

# Job states. `queued` = created, waiting for a free backend slot.
ACTIVE_STATES = ("queued", "submitted", "running", "held")
FINAL_STATES = ("done", "failed", "cancelled")
JOB_JSON_FIELDS = ("inputs", "stats", "condor_usage")

ANNOTATION_FIELDS = ("sample", "chip", "tags", "notes")


@overload
def _decode(row: sqlite3.Row, json_fields: tuple[str, ...] = ()) -> dict: ...
@overload
def _decode(
    row: sqlite3.Row | None, json_fields: tuple[str, ...] = ()
) -> dict | None: ...
def _decode(row: sqlite3.Row | None, json_fields: tuple[str, ...] = ()) -> dict | None:
    if row is None:
        return None
    out = dict(row)
    for field in json_fields:
        if field in out and isinstance(out[field], str):
            try:
                out[field] = json.loads(out[field])
            except json.JSONDecodeError:
                pass
    return out


STARTED_FILE = ".started"


def read_started(workdir: Path) -> float | None:
    """When a job's script began: the epoch seconds it writes to
    `STARTED_FILE` first thing, or None if it hasn't started."""
    try:
        return float((workdir / STARTED_FILE).read_text().strip())
    except (OSError, ValueError):
        return None


def _add_columns(conn: sqlite3.Connection) -> None:
    """Columns added since a database was made."""
    jobs = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    for column, kind in (
        ("cleared_at", "REAL"),
        ("cleared_by", "TEXT"),
        ("condor_usage", "TEXT"),
        ("queue_backend", "TEXT"),
        ("promoted_at", "REAL"),
        ("held_at", "REAL"),
        ("held_by", "TEXT"),
        ("dropped_at", "REAL"),
        ("dropped_by", "TEXT"),
    ):
        if column not in jobs:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} {kind}")
    if "started_at" not in jobs:
        conn.execute("ALTER TABLE jobs ADD COLUMN started_at REAL")
        # Older jobs' scripts wrote the same file
        for job_id, workdir in conn.execute("SELECT id, workdir FROM jobs").fetchall():
            started = read_started(Path(workdir))
            if started is not None:
                conn.execute(
                    "UPDATE jobs SET started_at=? WHERE id=?", (started, job_id)
                )
    runs = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
    if "mark" not in runs:
        conn.execute("ALTER TABLE runs ADD COLUMN mark TEXT")
        conn.execute("UPDATE runs SET mark='bad' WHERE bad=1")


def _drop_condition(conn: sqlite3.Connection) -> None:
    """Older databases had a `condition` annotation: fold it into the tags."""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(annotations)")}
    if "condition" not in columns:
        return
    rows = conn.execute(
        "SELECT run, condition, tags FROM annotations WHERE condition IS NOT NULL"
    ).fetchall()
    for run, condition, tags in rows:
        merged = json.loads(tags or "[]")
        if condition not in merged:
            merged.append(condition)
        conn.execute(
            "UPDATE annotations SET tags = ? WHERE run = ?", (json.dumps(merged), run)
        )
    conn.execute("ALTER TABLE annotations DROP COLUMN condition")


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        # One connection, kept open and shared under the lock: on a network
        # filesystem (Lustre at PAL) opening and closing one costs ~10-20 ms,
        # which used to be paid on every query.
        self._conn: sqlite3.Connection | None = None
        self._depth = 0
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            _add_columns(conn)
            _drop_condition(conn)

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection]:
        """The shared connection, as a transaction: the outermost `connect`
        commits on success and rolls back on an exception."""
        with self._lock:
            if self._conn is None:
                self._conn = sqlite3.connect(
                    self.path, timeout=30, check_same_thread=False
                )
                self._conn.row_factory = sqlite3.Row
            conn = self._conn
            if self._depth:
                self._depth += 1
                try:
                    yield conn
                finally:
                    self._depth -= 1
                return
            self._depth = 1
            try:
                with conn:
                    yield conn
            finally:
                self._depth = 0

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # Change counter, so the UI can tell when to refresh

    def bump(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('version', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
        )

    def _set(
        self, conn: sqlite3.Connection, table: str, key: str, value: Any, **fields: Any
    ) -> int:
        """Update fields of one row, only where they differ. Returns rows changed.

        SQLite counts an UPDATE that rewrites the same values as a change, so
        the IS NOT guard is what keeps the change counter quiet on no-op writes.
        """
        sets = ", ".join(f"{k}=?" for k in fields)
        differs = " OR ".join(f"{k} IS NOT ?" for k in fields)
        cur = conn.execute(
            f"UPDATE {table} SET {sets} WHERE {key}=? AND ({differs})",
            (*fields.values(), value, *fields.values()),
        )
        return cur.rowcount

    def version(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='version'").fetchone()
            return int(row[0]) if row else 0

    def last_activity(self) -> float | None:
        """When a run was last first seen or a job last made, started or
        finished: for telling visits apart by how recently they were used."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MAX(t) FROM ("
                " SELECT MAX(first_seen) AS t FROM runs"
                " UNION ALL SELECT MAX(MAX(created_at,"
                "  COALESCE(started_at, 0), COALESCE(finished_at, 0))) FROM jobs)"
            ).fetchone()
            return row[0]

    # Runs and files

    def upsert_file(
        self, path: str, run: int, detector: str, size: int, mtime: float, now: float
    ) -> dict:
        """Record a stat of a file. Returns the stored row after the update."""
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM files WHERE path=?", (path,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO files(path, run, detector, size, mtime, first_seen, last_change) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (path, run, detector, size, mtime, now, now),
                )
                conn.execute(
                    "INSERT INTO size_history(path, at, size) VALUES (?, ?, ?)",
                    (path, now, size),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO runs(run, first_seen) VALUES (?, ?)",
                    (run, now),
                )
                self.bump(conn)
            elif existing["size"] != size or existing["mtime"] != mtime:
                # Changed: no longer ready
                conn.execute(
                    "UPDATE files SET size=?, mtime=?, last_change=?, ready_at=NULL, "
                    "check_error=NULL WHERE path=?",
                    (size, mtime, now, path),
                )
                conn.execute(
                    "INSERT INTO size_history(path, at, size) VALUES (?, ?, ?)",
                    (path, now, size),
                )
                if existing["ready_at"] is not None:
                    conn.execute("UPDATE runs SET ready_at=NULL WHERE run=?", (run,))
                self.bump(conn)
            row = conn.execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()
            return dict(row)

    def mark_file(
        self,
        path: str,
        *,
        ready_at: float | None,
        n_frames: int | None = None,
        expected_frames: int | None = None,
        check_error: str | None = None,
    ) -> None:
        with self.connect() as conn:
            if self._set(
                conn,
                "files",
                "path",
                path,
                ready_at=ready_at,
                n_frames=n_frames,
                expected_frames=expected_frames,
                check_error=check_error,
            ):
                self.bump(conn)

    def files(self, run: int | None = None) -> list[dict]:
        with self.connect() as conn:
            if run is None:
                rows = conn.execute("SELECT * FROM files ORDER BY run, path").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM files WHERE run=? ORDER BY path", (run,)
                ).fetchall()
            return [dict(r) for r in rows]

    def set_run_ready(
        self, run: int, ready_at: float | None, n_frames: int | None
    ) -> None:
        with self.connect() as conn:
            if self._set(
                conn, "runs", "run", run, ready_at=ready_at, n_frames=n_frames
            ):
                self.bump(conn)

    def runs(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT r.*, a.sample, a.chip, a.tags, a.notes "
                "FROM runs r LEFT JOIN annotations a ON a.run = r.run ORDER BY r.run"
            ).fetchall()
            return [_decode(r, ("tags",)) for r in rows]

    def run(self, run: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT r.*, a.sample, a.chip, a.tags, a.notes "
                "FROM runs r LEFT JOIN annotations a ON a.run = r.run WHERE r.run=?",
                (run,),
            ).fetchone()
            return _decode(row, ("tags",))

    def detector_counts(self, ready: bool = False) -> dict[int, dict[str, int]]:
        """How many files each run has from each detector (`ready`: only
        those that are ready)."""
        out: dict[int, dict[str, int]] = {}
        where = "WHERE ready_at IS NOT NULL " if ready else ""
        with self.connect() as conn:
            for run, detector, n in conn.execute(
                f"SELECT run, detector, COUNT(*) FROM files {where}"
                "GROUP BY run, detector"
            ):
                out.setdefault(run, {})[detector] = n
        return out

    def max_run(self) -> int | None:
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(run) FROM runs").fetchone()
            return row[0]

    def confirm(
        self, runs: list[int], who: str | None, now: float | None = None
    ) -> int:
        now = now or time.time()
        with self.connect() as conn:
            count = 0
            for run in runs:
                cur = conn.execute(
                    "UPDATE runs SET confirmed_at=?, confirmed_by=? "
                    "WHERE run=? AND confirmed_at IS NULL",
                    (now, who, run),
                )
                count += cur.rowcount
            if count:
                self.bump(conn)
            return count

    def unconfirm(self, runs: list[int]) -> None:
        with self.connect() as conn:
            changed = sum(
                self._set(
                    conn, "runs", "run", run, confirmed_at=None, confirmed_by=None
                )
                for run in runs
            )
            if changed:
                self.bump(conn)

    def set_mark(
        self, runs: list[int], mark: str | None, who: str | None = None
    ) -> int:
        """Mark runs as not for processing, with a reason ("bad",
        "non-diffracting"), or with None unmark them. Logged with the
        annotations. Returns how many changed."""
        now = time.time()
        with self.connect() as conn:
            changed = 0
            for run in runs:
                row = conn.execute(
                    "SELECT mark FROM runs WHERE run=?", (run,)
                ).fetchone()
                if row is None or row["mark"] == mark:
                    continue
                self._set(
                    conn, "runs", "run", run, mark=mark, bad=int(mark is not None)
                )
                conn.execute(
                    "INSERT INTO annotation_log(run, field, old, new, at, who) "
                    "VALUES (?, 'mark', ?, ?, ?, ?)",
                    (run, row["mark"], mark, now, who),
                )
                changed += 1
            if changed:
                self.bump(conn)
            return changed

    # Annotations

    def annotation(self, run: int) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM annotations WHERE run=?", (run,)
            ).fetchone()
            return _decode(row, ("tags",)) or {"run": run, "tags": []}

    def annotations(self) -> dict[int, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM annotations").fetchall()
            return {r["run"]: _decode(r, ("tags",)) for r in rows}

    def annotate(
        self,
        runs: list[int],
        changes: dict[str, Any],
        who: str | None = None,
        *,
        add_tags: Iterable[str] = (),
        remove_tags: Iterable[str] = (),
    ) -> None:
        """Set annotation fields for each run. A value of None clears the field.

        `add_tags`/`remove_tags` edit each run's own tags (after any `tags`
        replacement in `changes`), so runs keep their other tags.
        """
        add, remove = set(add_tags), set(remove_tags)
        bad = set(changes) - set(ANNOTATION_FIELDS)
        if bad:
            raise ValueError(f"Unknown annotation fields: {', '.join(sorted(bad))}")
        now = time.time()
        changed = False
        with self.connect() as conn:
            for run in runs:
                conn.execute(
                    "INSERT OR IGNORE INTO annotations(run) VALUES (?)", (run,)
                )
                current = _decode(
                    conn.execute(
                        "SELECT * FROM annotations WHERE run=?", (run,)
                    ).fetchone(),
                    ("tags",),
                )
                run_changes = dict(changes)
                if add or remove:
                    tags = run_changes.get(
                        "tags", current.get("tags") if current else []
                    )
                    run_changes["tags"] = (set(tags or []) | add) - remove
                for field, value in run_changes.items():
                    old = current.get(field) if current else None
                    stored = (
                        json.dumps(sorted(set(value or [])))
                        if field == "tags"
                        else value
                    )
                    old_stored = json.dumps(old) if field == "tags" else old
                    if old_stored == stored:
                        continue
                    conn.execute(
                        f"UPDATE annotations SET {field}=?, updated_at=? WHERE run=?",
                        (stored, now, run),
                    )
                    conn.execute(
                        "INSERT INTO annotation_log(run, field, old, new, at, who) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (run, field, old_stored, stored, now, who),
                    )
                    changed = True
            if changed:
                self.bump(conn)

    # Auto-annotation: one standing set of changes for new runs

    def auto_annotation(self) -> dict | None:
        """The active auto-annotation, if any."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM auto_annotations WHERE ended_at IS NULL "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return _decode(row, ("spec", "runs"))

    def start_auto_annotation(self, spec: dict, who: str | None, now: float) -> int:
        """Make `spec` the active auto-annotation, replacing any other. Callers
        wanting to add to the active one combine the specs first
        (`auto_annotate.combine`)."""
        with self.connect() as conn:
            self._end_auto(conn, now, who, "replaced")
            cur = conn.execute(
                "INSERT INTO auto_annotations(spec, created_at, created_by, "
                "applied_until) VALUES (?, ?, ?, ?)",
                (json.dumps(spec), now, who, now),
            )
            self.bump(conn)
            assert cur.lastrowid is not None
            return cur.lastrowid

    def end_auto_annotation(self, now: float, who: str | None, reason: str) -> bool:
        with self.connect() as conn:
            return self._end_auto(conn, now, who, reason)

    def _end_auto(
        self, conn: sqlite3.Connection, now: float, who: str | None, reason: str
    ) -> bool:
        cur = conn.execute(
            "UPDATE auto_annotations SET ended_at=?, ended_by=?, end_reason=? "
            "WHERE ended_at IS NULL",
            (now, who, reason),
        )
        if cur.rowcount:
            self.bump(conn)
        return cur.rowcount > 0

    def auto_annotation_applied(
        self, rule_id: int, runs: list[int], applied_until: float
    ) -> None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT runs FROM auto_annotations WHERE id=?", (rule_id,)
            ).fetchone()
            done = sorted(set(json.loads(row[0])) | set(runs))
            if self._set(
                conn,
                "auto_annotations",
                "id",
                rule_id,
                runs=json.dumps(done),
                applied_until=applied_until,
            ):
                self.bump(conn)

    def last_auto_annotation(self) -> dict | None:
        """The newest auto-annotation, active or not."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM auto_annotations ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return _decode(row, ("spec", "runs"))

    def annotation_log(self, run: int | None = None, limit: int = 200) -> list[dict]:
        with self.connect() as conn:
            if run is None:
                rows = conn.execute(
                    "SELECT * FROM annotation_log ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM annotation_log WHERE run=? ORDER BY id DESC LIMIT ?",
                    (run, limit),
                ).fetchall()
            return [dict(r) for r in rows]

    # Jobs

    def create_job(
        self,
        *,
        stage: str,
        target: str,
        approach: str,
        fingerprint: str,
        input_hash: str,
        inputs: dict,
        workdir: str,
        requested_by: str | None = None,
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO jobs(stage, target, approach, fingerprint, input_hash, inputs, "
                "workdir, state, created_at, requested_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)",
                (
                    stage,
                    target,
                    approach,
                    fingerprint,
                    input_hash,
                    json.dumps(inputs),
                    workdir,
                    time.time(),
                    requested_by,
                ),
            )
            self.bump(conn)
            assert cur.lastrowid is not None
            return cur.lastrowid

    def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return
        for field in ("stats", "condor_usage"):
            if fields.get(field) is not None and not isinstance(fields[field], str):
                fields[field] = json.dumps(fields[field])
        with self.connect() as conn:
            if self._set(conn, "jobs", "id", job_id, **fields):
                self.bump(conn)

    def move_workdir(self, old: str, new: str, but: int | None = None) -> None:
        """Point the jobs (but one) that ran in `old`, and their products, at
        `new`, where the directory was moved."""
        with self.connect() as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM jobs WHERE workdir=? AND id IS NOT ?", (old, but)
                )
            ]
            if not ids:
                return
            marks = ",".join("?" * len(ids))
            conn.execute(
                f"UPDATE jobs SET workdir=? WHERE id IN ({marks})", (new, *ids)
            )
            conn.execute(
                f"UPDATE products SET path = ? || substr(path, ?) "
                f"WHERE job_id IN ({marks}) AND substr(path, 1, ?) = ?",
                (new, len(old) + 1, *ids, len(old) + 1, old + "/"),
            )
            self.bump(conn)

    def set_cleared(
        self, job_ids: Iterable[int], who: str | None, cleared: bool
    ) -> int:
        """Clear finished-without-result (failed or cancelled) jobs from the
        job lists, or bring them back. They stay in the database. Returns
        how many changed."""
        now = time.time() if cleared else None
        with self.connect() as conn:
            changed = 0
            for job_id in job_ids:
                if cleared:
                    cur = conn.execute(
                        "UPDATE jobs SET cleared_at=?, cleared_by=? WHERE id=? "
                        "AND cleared_at IS NULL AND state IN ('failed', 'cancelled')",
                        (now, who, job_id),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE jobs SET cleared_at=NULL, cleared_by=NULL "
                        "WHERE id=? AND cleared_at IS NOT NULL",
                        (job_id,),
                    )
                changed += cur.rowcount
            if changed:
                self.bump(conn)
            return changed

    def set_dropped(self, job_id: int, who: str | None, dropped: bool) -> bool:
        """Drop an XES calibration (or bring it back). Returns whether it
        changed."""
        with self.connect() as conn:
            if dropped:
                cur = conn.execute(
                    "UPDATE jobs SET dropped_at=?, dropped_by=? WHERE id=? "
                    "AND stage='xes_calibrate' AND dropped_at IS NULL",
                    (time.time(), who, job_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE jobs SET dropped_at=NULL, dropped_by=NULL "
                    "WHERE id=? AND dropped_at IS NOT NULL",
                    (job_id,),
                )
            if cur.rowcount:
                self.bump(conn)
            return bool(cur.rowcount)

    def job(self, job_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return _decode(row, JOB_JSON_FIELDS)

    def jobs_without_condor_usage(self, since: float) -> list[dict]:
        """Recent terminal Condor jobs whose history record hasn't been saved."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, backend_id, created_at, submitted_at FROM jobs "
                "WHERE backend='condor' AND backend_id IS NOT NULL "
                "AND submitted_at IS NOT NULL AND condor_usage IS NULL "
                "AND state IN ('done', 'failed', 'cancelled') AND finished_at >= ?",
                (since,),
            ).fetchall()
            return [dict(row) for row in rows]

    def jobs(
        self,
        *,
        stage: str | None = None,
        target: str | None = None,
        approach: str | None = None,
        states: tuple[str, ...] | None = None,
        limit: int | None = None,
        cleared: bool | None = None,
    ) -> list[dict]:
        """`cleared`: False leaves out jobs a person cleared from the lists,
        True gives only those; None both."""
        clauses, args = [], []
        if cleared is not None:
            clauses.append(f"cleared_at IS {'NOT ' if cleared else ''}NULL")
        if stage:
            clauses.append("stage=?")
            args.append(stage)
        if approach is not None:
            clauses.append("approach=?")
            args.append(approach)
        if target:
            clauses.append("target=?")
            args.append(target)
        if states:
            clauses.append(f"state IN ({','.join('?' * len(states))})")
            args.extend(states)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM jobs {where} ORDER BY id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        with self.connect() as conn:
            rows = conn.execute(sql, args).fetchall()
            return [_decode(r, JOB_JSON_FIELDS) for r in rows]

    def done_targets(self, stage: str) -> set[str]:
        """The targets of a stage with a finished job (one query, for asking
        about many)."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT target FROM jobs WHERE stage=? AND state='done'",
                (stage,),
            ).fetchall()
            return {r["target"] for r in rows}

    def latest_jobs(self, stage: str) -> dict[str, dict]:
        """The most recent job for every target of a stage."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE id IN "
                "(SELECT MAX(id) FROM jobs WHERE stage=? GROUP BY target)",
                (stage,),
            ).fetchall()
            return {r["target"]: _decode(r, JOB_JSON_FIELDS) for r in rows}

    def latest_jobs_by_approach(
        self, stage: str, states: tuple[str, ...] | None = None
    ) -> list[dict]:
        """The most recent job (of `states`, if given) for every target and
        approach (and crystal override for integration) of a stage."""
        where, args = "stage=?", [stage]
        if states:
            where += f" AND state IN ({','.join('?' * len(states))})"
            args.extend(states)
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE id IN "
                f"(SELECT MAX(id) FROM jobs WHERE {where} GROUP BY target, approach, "
                "json_extract(inputs, '$.integration_crystal'))",
                args,
            ).fetchall()
            return [_decode(r, JOB_JSON_FIELDS) for r in rows]

    def job_for_hash(self, stage: str, target: str, input_hash: str) -> dict | None:
        """The newest job for this exact input, excluding cancelled ones."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE stage=? AND target=? AND input_hash=? "
                "AND state != 'cancelled' ORDER BY id DESC LIMIT 1",
                (stage, target, input_hash),
            ).fetchone()
            return _decode(row, JOB_JSON_FIELDS)

    def job_state_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            return {
                state: int(n)
                for state, n in conn.execute(
                    "SELECT state, COUNT(*) FROM jobs GROUP BY state"
                )
            }

    def count_active(
        self, backend: str | None = None, exclude_backend: str | None = None
    ) -> int:
        """Jobs submitted, running or held, optionally only those on one
        backend, or those not on one."""
        states = [s for s in ACTIVE_STATES if s != "queued"]
        sql = (
            f"SELECT COUNT(*) FROM jobs WHERE state IN ({','.join('?' * len(states))})"
        )
        args: list[Any] = list(states)
        if backend is not None:
            sql += " AND backend = ?"
            args.append(backend)
        if exclude_backend is not None:
            sql += " AND backend IS NOT ?"
            args.append(exclude_backend)
        with self.connect() as conn:
            return int(conn.execute(sql, args).fetchone()[0])

    # Products

    def replace_products(self, job_id: int, dataset: str, products: list[dict]) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM products WHERE job_id=?", (job_id,))
            for p in products:
                conn.execute(
                    "INSERT INTO products(job_id, dataset, label, path, stats) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        job_id,
                        dataset,
                        p["label"],
                        p["path"],
                        json.dumps(p.get("stats")),
                    ),
                )
            self.bump(conn)

    def products(self, job_id: int | None = None) -> list[dict]:
        with self.connect() as conn:
            if job_id is None:
                rows = conn.execute("SELECT * FROM products ORDER BY id").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM products WHERE job_id=? ORDER BY id", (job_id,)
                ).fetchall()
            return [_decode(r, ("stats",)) for r in rows]

    def delete_dataset_jobs(self, dataset: str) -> int:
        """Remove dataset-level reduce and downstream history and products."""
        with self.connect() as conn:
            ids = [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM jobs WHERE (stage IN ('reduce', 'xes_reduce') "
                    "AND target=?) OR (stage='downstream' AND "
                    "substr(target, 1, ?) = ?)",
                    (
                        f"dataset:{dataset}",
                        len(f"product:{dataset}/"),
                        f"product:{dataset}/",
                    ),
                ).fetchall()
            ]
            return self._delete_jobs(conn, ids)

    def delete_jobs(self, ids: list[int]) -> int:
        with self.connect() as conn:
            return self._delete_jobs(conn, ids)

    def _delete_jobs(self, conn: sqlite3.Connection, ids: list[int]) -> int:
        if not ids:
            return 0
        conn.executemany("DELETE FROM products WHERE job_id=?", ((id_,) for id_ in ids))
        conn.executemany(
            "DELETE FROM notifications WHERE job_id=?", ((id_,) for id_ in ids)
        )
        conn.executemany("DELETE FROM jobs WHERE id=?", ((id_,) for id_ in ids))
        self.bump(conn)
        return len(ids)

    def dataset_favorites(self, who: str) -> list[str]:
        with self.connect() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT dataset FROM dataset_favorites WHERE who=? AND favorite=1 "
                    "ORDER BY dataset",
                    (who,),
                )
            ]

    def update_dataset_favorites(
        self, who: str, changes: dict[str, bool], imported: list[str]
    ) -> list[str]:
        with self.connect() as conn:
            # A browser's old favorites fill in missing entries. An explicit
            # unfavorite stays recorded so another browser can't undo it.
            added = conn.executemany(
                "INSERT OR IGNORE INTO dataset_favorites VALUES (?, ?, 1)",
                ((who, name) for name in imported),
            ).rowcount
            changed = conn.executemany(
                "INSERT INTO dataset_favorites VALUES (?, ?, ?) "
                "ON CONFLICT(who, dataset) DO UPDATE SET favorite=excluded.favorite "
                "WHERE favorite IS NOT excluded.favorite",
                ((who, name, favorite) for name, favorite in changes.items()),
            ).rowcount
            if added or changed:
                self.bump(conn)
            return self.dataset_favorites(who)

    # Renaming a dataset (rename.py)

    def relabel_dataset(self, old: str, new: str) -> int:
        """Move a dataset's jobs (reduce, xes_reduce, and downstream on its
        products) and its products to a new name. Returns jobs moved."""
        with self.connect() as conn:
            moved = conn.execute(
                "UPDATE jobs SET target=? WHERE stage IN ('reduce', 'xes_reduce') "
                "AND target=?",
                (f"dataset:{new}", f"dataset:{old}"),
            ).rowcount
            old_prefix = f"product:{old}/"
            moved += conn.execute(
                "UPDATE jobs SET target=? || substr(target, ?) "
                "WHERE stage='downstream' AND substr(target, 1, ?)=?",
                (
                    f"product:{new}/",
                    len(old_prefix) + 1,
                    len(old_prefix),
                    old_prefix,
                ),
            ).rowcount
            products = conn.execute(
                "UPDATE products SET dataset=? WHERE dataset=?", (new, old)
            ).rowcount
            conn.execute(
                "INSERT INTO dataset_favorites (who, dataset, favorite) "
                "SELECT who, ?, favorite FROM dataset_favorites WHERE dataset=? "
                "ON CONFLICT(who, dataset) DO UPDATE "
                "SET favorite=max(favorite, excluded.favorite)",
                (new, old),
            )
            favorites = conn.execute(
                "DELETE FROM dataset_favorites WHERE dataset=?", (old,)
            ).rowcount
            if moved or products or favorites:
                self.bump(conn)
            return moved

    def rehash_jobs(self, stage: str, target: str, old: str, new: str) -> int:
        """Give a target's jobs with input hash `old` the hash `new`, for a
        rename that changed the target but not what they were made from."""
        with self.connect() as conn:
            n = conn.execute(
                "UPDATE jobs SET input_hash=? "
                "WHERE stage=? AND target=? AND input_hash=?",
                (new, stage, target, old),
            ).rowcount
            if n:
                self.bump(conn)
            return n

    # Message publishing bookkeeping

    def mark_published(self, key: str) -> bool:
        """Record that a message was sent. Returns False if already sent."""
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO published(key, at) VALUES (?, ?)",
                (key, time.time()),
            )
            return cur.rowcount == 1

    def unmark_published(self, key: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM published WHERE key=?", (key,))

    # Config edits made through the UI

    def log_config_edit(
        self, who: str, message: str, old_hash: str, new_hash: str, diff: str
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO config_edits(at, who, message, old_hash, new_hash, diff) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), who, message, old_hash, new_hash, diff),
            )
            self.bump(conn)

    def config_edits(self, limit: int = 100) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM config_edits ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # Notification events (notifications.py)

    def notify(
        self,
        severity: str,
        title: str,
        text: str = "",
        *,
        job_id: int | None = None,
        link: str | None = None,
        link_label: str | None = None,
        key: str | None = None,
    ) -> bool:
        """Post an event to the header's bell. With `key`, only the first of
        several with the same key is kept. Returns whether it was added."""
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO notifications"
                "(key, at, severity, title, text, job_id, link, link_label) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key, time.time(), severity, title, text, job_id, link, link_label),
            )
            if cur.rowcount:
                self.bump(conn)
            return bool(cur.rowcount)

    def notifications(self, since: float = 0.0, limit: int = 100) -> list[dict]:
        """Events posted since `since`, newest first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM notifications WHERE at >= ? ORDER BY id DESC LIMIT ?",
                (since, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def stage_durations(self, stage: str, limit: int = 50) -> list[float]:
        """Wall-clock seconds of recent successful jobs of a stage."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT finished_at - submitted_at AS d FROM jobs WHERE stage=? "
                "AND state='done' AND submitted_at IS NOT NULL AND finished_at IS NOT NULL "
                "ORDER BY id DESC LIMIT ?",
                (stage, limit),
            ).fetchall()
            return [r["d"] for r in rows if r["d"] is not None and r["d"] >= 0]
