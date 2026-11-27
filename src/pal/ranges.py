"""Run-range keys: ``N``, ``N-M`` (inclusive) and open-ended ``N-``."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

T = TypeVar("T")

_RANGE_RE = re.compile(r"^\s*(\d+)\s*(?:(-)\s*(\d+)?)?\s*$")


@dataclass(frozen=True, order=True)
class RunRange:
    start: int
    end: int | None  # inclusive; None means open-ended

    @classmethod
    def parse(cls, key: str | int) -> RunRange:
        match = _RANGE_RE.match(str(key))
        if not match:
            raise ValueError(f"Invalid run range {key!r}: expected N, N-M or N-")
        lo, dash, hi = match.groups()
        start = int(lo)
        if not dash:
            return cls(start, start)
        if hi is None:
            return cls(start, None)
        end = int(hi)
        if end < start:
            raise ValueError(f"Invalid run range {key!r}: end before start")
        return cls(start, end)

    def __contains__(self, run: object) -> bool:
        if not isinstance(run, int):
            return False
        return run >= self.start and (self.end is None or run <= self.end)

    def overlaps(self, other: RunRange) -> bool:
        a_end = self.end if self.end is not None else float("inf")
        b_end = other.end if other.end is not None else float("inf")
        return self.start <= b_end and other.start <= a_end

    def __str__(self) -> str:
        if self.end == self.start:
            return str(self.start)
        if self.end is None:
            return f"{self.start}-"
        return f"{self.start}-{self.end}"


def parse_run_list(text: str) -> list[RunRange]:
    """Parse a comma-separated list of ranges, e.g. ``"3-5, 9, 20-"``."""
    return [RunRange.parse(part) for part in str(text).split(",") if part.strip()]


def runs_in(text: str, run: int) -> bool:
    return any(run in r for r in parse_run_list(text))


def expand_closed(text: str) -> list[int]:
    """Expand a closed range list into run numbers. Open ranges are an error."""
    runs: list[int] = []
    for rng in parse_run_list(text):
        if rng.end is None:
            raise ValueError(f"Cannot expand open-ended range {rng}")
        runs.extend(range(rng.start, rng.end + 1))
    return runs


def expand(text: str, seen: Iterable[int], allow_empty: bool = False) -> list[int]:
    """Expand a range list into run numbers, an open range ("156-") to the runs
    in `seen` from its start on (none is an error unless `allow_empty`)."""
    runs: list[int] = []
    known = sorted(set(seen))
    for rng in parse_run_list(text):
        if rng.end is None:
            found = [r for r in known if r >= rng.start]
            if not found and not allow_empty:
                raise ValueError(f"No runs seen from {rng.start} on")
            runs.extend(found)
        else:
            runs.extend(range(rng.start, rng.end + 1))
    return list(dict.fromkeys(runs))


class RangeMap(Generic[T]):
    """A mapping of run ranges to values. Overlapping ranges are rejected."""

    def __init__(self, items: Mapping[Any, T] | None = None):
        self._items: list[tuple[RunRange, T]] = []
        for key, value in (items or {}).items():
            self.add(RunRange.parse(key), value)

    def add(self, rng: RunRange, value: T) -> None:
        for existing, _ in self._items:
            if existing.overlaps(rng):
                raise ValueError(f"Run range {rng} overlaps {existing}")
        self._items.append((rng, value))
        self._items.sort(key=lambda item: item[0])

    def get(self, run: int) -> T | None:
        for rng, value in self._items:
            if run in rng:
                return value
        return None

    def items(self) -> Iterable[tuple[RunRange, T]]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)


def compress_runs(runs: Iterable[int]) -> str:
    """The shortest range list for a set of runs, e.g. ``"1-3, 7, 9-10"``."""
    out: list[str] = []
    ordered = sorted(set(runs))
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        out.append(str(RunRange(ordered[i], ordered[j])))
        i = j + 1
    return ", ".join(out)
