"""Auto-annotation: annotations applied to each new run as it appears.

Annotating an open range of runs ("156-") applies the annotations (sample,
chip, tags, notes) to the runs seen so far from 156 on, and also to each run
from 156 on first seen after that. It stops by itself once runs stop
arriving: when nothing new has appeared for longer than the latest gap between
arrivals plus the median gap. Runs often arrive in bursts (a transfer brings
many at once), so arrivals are counted per burst, not per run: runs first seen
within BURST_GAP of the previous one belong to its burst, and gaps are measured
between burst starts.
"""

from __future__ import annotations

import logging
import statistics
from dataclasses import dataclass

from .db import Database

logger = logging.getLogger(__name__)

# Runs first seen within this of the one before are one arrival
BURST_GAP = 120.0
# The median of this many of the latest gaps between bursts
N_GAPS = 10
# Never expire sooner than this after the latest arrival
MIN_PERIOD = 10 * 60.0
# Before there are two bursts to measure a gap between
DEFAULT_PERIOD = 30 * 60.0


def bursts(first_seen: list[float]) -> list[float]:
    """Start times of the bursts of arrivals in `first_seen`."""
    starts: list[float] = []
    previous: float | None = None
    for t in sorted(first_seen):
        if previous is None or t - previous > BURST_GAP:
            starts.append(t)
        previous = t
    return starts


@dataclass
class Expiry:
    last_arrival: float | None  # newest first_seen of any run
    since: float  # what the period counts from: last arrival, or when set if later
    latest_gap: float | None  # between the last two bursts
    median_gap: float | None  # over the last N_GAPS
    period: float
    deadline: float


def expiry(first_seen: list[float], created_at: float) -> Expiry:
    """When an auto-annotation set at `created_at` lapses, given the runs'
    first-seen times."""
    starts = bursts(first_seen)
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)][-N_GAPS:]
    latest = gaps[-1] if gaps else None
    median = statistics.median(gaps) if gaps else None
    period = (
        max(MIN_PERIOD, latest + median)
        if latest is not None and median is not None
        else DEFAULT_PERIOD
    )
    last = max(first_seen) if first_seen else None
    since = max(created_at, last) if last is not None else created_at
    return Expiry(last, since, latest, median, period, since + period)


def combine(old: dict, new: dict) -> dict:
    """`new` layered over `old`: a second open-range edit while one is active
    adds to it (a chip, then a tag fix) rather than dropping what it set. The
    newer value wins per field and per tag; setting the whole tag list drops
    the older tag edits."""
    changes = {**old.get("changes", {}), **new.get("changes", {})}
    new_add, new_remove = set(new.get("add_tags", [])), set(new.get("remove_tags", []))
    if "tags" in new.get("changes", {}):
        add, remove = new_add, new_remove
    else:
        add = (set(old.get("add_tags", [])) - new_remove) | new_add
        remove = (set(old.get("remove_tags", [])) - new_add) | new_remove
    return {
        "from_run": new.get("from_run", 0),
        "changes": changes,
        "add_tags": sorted(add),
        "remove_tags": sorted(remove),
    }


def rule_expiry(db: Database, rule: dict) -> Expiry:
    return expiry([r["first_seen"] for r in db.runs()], rule["created_at"])


def step(db: Database, now: float, locked: bool = False) -> list[int]:
    """Expire the active auto-annotation if runs have stopped arriving, else
    apply it to runs first seen since it last ran. Run after each scan;
    returns the runs annotated. With the runs `locked` (server.runs_locked)
    it ends instead, applying nothing."""
    rule = db.auto_annotation()
    if rule is None:
        return []
    if locked:
        db.end_auto_annotation(now, None, "runs locked")
        return []
    runs = db.runs()
    seen_before = [
        r["first_seen"] for r in runs if r["first_seen"] <= rule["applied_until"]
    ]
    new = [r for r in runs if r["first_seen"] > rule["applied_until"]]
    # Any run counts as an arrival, but only those in its range ("156-") are
    # annotated. Runs after the deadline get nothing, even if this is the first
    # pass in a while (a restart).
    deadline = expiry(seen_before, rule["created_at"]).deadline
    in_time = [r for r in new if r["first_seen"] <= deadline]
    spec = rule["spec"]
    numbers = [r["run"] for r in in_time if r["run"] >= spec.get("from_run", 0)]
    if numbers:
        db.annotate(
            numbers,
            spec.get("changes", {}),
            who=f"auto ({rule['created_by'] or 'ui'})",
            add_tags=spec.get("add_tags", []),
            remove_tags=spec.get("remove_tags", []),
        )
        logger.info("Auto-annotated runs %s", numbers)
    if in_time:
        db.auto_annotation_applied(
            rule["id"], numbers, max(r["first_seen"] for r in in_time)
        )
    if len(in_time) < len(new) or (not new and now > deadline):
        db.end_auto_annotation(deadline, None, "expired")
        logger.info("Auto-annotation %d expired", rule["id"])
    return numbers
