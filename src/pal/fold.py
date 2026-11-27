"""Blocks of consecutive runs that look alike, as the Runs page folds them.

Mirrors `foldKey`/`foldRuns` in frontend/src/pages/runGroups.ts: keep the two
in step, so a "group" means the same thing to the server as on the page.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any


def fold_key(run: Mapping[str, Any], detectors: Mapping[str, int]) -> str:
    """What a run must share with its neighbours to fold with them: its chip,
    if it has one; otherwise everything else about it."""
    if run.get("chip"):
        return json.dumps(["chip", run["chip"]])
    return json.dumps(
        [
            run.get("sample"),
            run.get("chip"),
            sorted(run.get("tags") or []),
            run.get("confirmed_at") is not None,
            bool(run.get("bad")),
            run.get("mark"),
            run.get("ready_at") is not None,
            sorted(detectors.items()),
        ]
    )


def fold_groups(
    runs: Iterable[Mapping[str, Any]], detectors: Mapping[int, Mapping[str, int]]
) -> dict[int, int]:
    """Each run's group, named by its lowest run. A group is neighbours with
    consecutive numbers and the same key; a gap always starts a new one."""
    out: dict[int, int] = {}
    prev: tuple[int, str] | None = None
    start = 0
    for row in sorted(runs, key=lambda r: r["run"]):
        run = row["run"]
        key = fold_key(row, detectors.get(run, {}))
        if prev is None or key != prev[1] or run != prev[0] + 1:
            start = run
        out[run] = start
        prev = (run, key)
    return out
