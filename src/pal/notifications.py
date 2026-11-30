"""Messages for the header's bell.

Two kinds, merged by `current()`:

- *Conditions*, worked out afresh on every request by the `@source` functions
  below from the database and config: they last exactly as long as what they
  describe (a job held, a job gone quiet), so they need no clearing. Add one
  by writing a function `(db, config, now) -> list[Notice]` with `@source`.
- *Events*, posted once with `Database.notify` from anywhere (the scheduler,
  the watcher, the CLI) and kept in the `notifications` table: something that
  happened, such as a reduce finishing. Shown for `EVENT_DAYS`.

Each notice has an `id` that stays the same while it applies: the frontend
keeps dismissals by it (per browser).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from .jobs import SUSPECT_AFTER, is_suspect, last_output

if TYPE_CHECKING:
    from .config import Config
    from .db import Database

logger = logging.getLogger(__name__)

Severity = Literal["success", "info", "warning", "error"]
SEVERITIES: tuple[Severity, ...] = ("success", "info", "warning", "error")

# Events older than this drop out of the list, dismissed or not
EVENT_DAYS = 3
EVENT_LIMIT = 100


@dataclass
class Notice:
    id: str
    severity: Severity
    title: str
    text: str
    time: float
    job_id: int | None = None
    # A page of the web UI to go to (e.g. /datasets/Hanoi), and what to call it
    link: str | None = None
    link_label: str | None = None


Source = Callable[["Database", "Config", float], list[Notice]]
SOURCES: list[Source] = []


def source(fn: Source) -> Source:
    SOURCES.append(fn)
    return fn


def current(db: Database, config: Config, now: float | None = None) -> list[Notice]:
    """Every condition and recent event, newest first. A failing source is
    logged and left out rather than hiding the rest."""
    now = time.time() if now is None else now
    out: list[Notice] = []
    for fn in SOURCES:
        try:
            out += fn(db, config, now)
        except Exception:  # noqa: BLE001
            logger.exception("notification source %r failed", fn)
    out += events(db, now)
    return sorted(out, key=lambda n: -n.time)


def events(db: Database, now: float) -> list[Notice]:
    return [
        Notice(
            id=f"event:{row['id']}",
            severity=row["severity"],
            title=row["title"],
            text=row["text"],
            time=row["at"],
            job_id=row["job_id"],
            link=row["link"],
            link_label=row["link_label"],
        )
        for row in db.notifications(since=now - EVENT_DAYS * 86400, limit=EVENT_LIMIT)
    ]


def _describe(job: dict) -> str:
    return f"{job['stage']} {job['target']} ({job['approach']})"


# Conditions


@source
def suspect_jobs(db: Database, config: Config, now: float) -> list[Notice]:
    """Running jobs that have written nothing for over SUSPECT_AFTER."""
    out = []
    for job in db.jobs(states=("running",)):
        quiet = last_output(job)
        if quiet is None or not is_suspect(job, quiet, now):
            continue
        out.append(
            Notice(
                # A job that writes again and then goes quiet again is new
                id=f"suspect:{job['id']}:{quiet:.0f}",
                severity="warning",
                title=f"Job {job['id']} may be stuck",
                text=(
                    f"{_describe(job)} is running but has written nothing for "
                    f"{(now - quiet) / 3600:.1f} h (over {SUSPECT_AFTER / 3600:g} h). "
                    "Its workers may have died: check the log, then cancel and "
                    "resubmit it."
                ),
                time=quiet + SUSPECT_AFTER,
                job_id=job["id"],
                link="/jobs?state=active",
                link_label="active jobs",
            )
        )
    return out


@source
def held_jobs(db: Database, config: Config, now: float) -> list[Notice]:
    """Held jobs: ones a person held (released or retried from the Jobs
    page), and ones the batch system holds (retried)."""
    out = []
    for job in db.jobs(states=("held",)):
        if job.get("held_by"):
            text = (
                f"{_describe(job)} is held by {job['held_by']}. "
                "It won't run until released or retried (Jobs page, Held)."
            )
        else:
            text = (
                f"{_describe(job)} is held by the batch system"
                + (f": {job['message']}" if job.get("message") else "")
                + ". It won't run until retried (Jobs page, Held)."
            )
        out.append(
            Notice(
                id=f"held:{job['id']}",
                severity="warning",
                title=f"Job {job['id']} is held",
                text=text,
                time=job.get("held_at") or job.get("submitted_at") or job["created_at"],
                job_id=job["id"],
                link="/jobs?state=held",
                link_label="held jobs",
            )
        )
    return out


# Events


def reduce_finished(db: Database, job: dict) -> None:
    """A green notice for a reduce that finished, with its headline numbers."""
    dataset = job["target"].removeprefix("dataset:")
    stats = job.get("stats") or {}
    parts = []
    if stats.get("d_min") is not None:
        parts.append(f"{stats['d_min']:.2f} Å")
    if stats.get("completeness") is not None:
        parts.append(f"{stats['completeness']:.1f}% complete")
    if stats.get("multiplicity") is not None:
        parts.append(f"multiplicity {stats['multiplicity']:.1f}")
    if stats.get("cc_one_half") is not None:
        parts.append(f"CC½ {stats['cc_one_half']:.2f}")
    if stats.get("n_uniq") is not None:
        parts.append(f"{stats['n_uniq']:,} unique")
    inputs = job.get("inputs") or {}
    members = (inputs.get("context") or {}).get("members") or []
    partial = " (partial)" if inputs.get("partial_of") else ""
    runs = f" from {len(members)} runs" if members else ""
    text = f"Reduced{partial}{runs} with {job['approach']}."
    if parts:
        text += " " + ", ".join(parts) + "."
    db.notify(
        "success",
        f"Reduce done: {dataset}",
        text,
        job_id=job["id"],
        link=f"/datasets/{quote(dataset, safe='')}",
        link_label="dataset",
        key=f"reduce-done:{job['id']}",
    )
