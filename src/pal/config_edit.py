"""Editing the config file from the web UI.

The YAML file stays the source of truth: the UI edits it in place, the same as
a person with a text editor would. Each edit is a function applied to the
round-trip (comment-preserving) document. Every edit is previewed before it is
saved: the whole new config is validated, and the preview shows the diff and
what the change does to existing results. Saving refuses if the file changed
since the preview, keeps a backup, writes atomically, logs who did it and
optionally commits it to git.
"""

from __future__ import annotations

import difflib
import hashlib
import io
import logging
import os
import re
import statistics
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, LiteralScalarString

from .approaches import BUILTIN_CURRENT
from .config import (
    DATASET_STAGES,
    LEGACY_APPROACH_KEYS,
    RUN_STAGES,
    STAGES,
    Config,
    config_from_text,
    sample_sequence,
)
from .crystal import check_symmetry, override_space_group, space_group_name
from .db import Database
from .pipeline import (
    TargetState,
    all_targets,
    memoized,
    plan_integrate,
    split_stage_target,
    target_state,
)
from .ranges import RangeMap, RunRange, parse_run_list

logger = logging.getLogger(__name__)

KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")
SAMPLE_FIELDS = (
    "name",
    "space_group",
    "unit_cell",
    "pdb",
    "pdb_in_reduce",
    "mtz",
    "pdb_code",
    "sequence",
)
DATASET_FIELDS = (
    "note",
    "primary",
    "space_group",
    "unit_cell",
    "sample",
    "chips",
    "runs",
    "tags",
    "kind",
    "approaches",
)
DATASET_RULE_FIELDS = ("sample", "chips", "runs", "tags")
APPROACH_FIELDS = (
    "extends",
    "script",
    "series_repeat",
    "group_labels",
    "requires_pdb",
    "params",
)
HISTORY_DIR = ".pal-config-history"


class EditError(ValueError):
    """The edit is invalid; nothing was written."""

    def __init__(self, problems: str | list[str]):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


class ConflictError(Exception):
    """The file changed since the edit was started."""


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# Round-trip YAML


def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    # Write None as `null`, as people do, rather than as an empty value
    y.representer.add_representer(
        type(None),
        lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null"),
    )
    return y


def load_doc(text: str) -> CommentedMap:
    doc = _yaml().load(text)
    if doc is None:
        doc = CommentedMap()
    if not isinstance(doc, CommentedMap):
        raise EditError("The config file must be a mapping of sections")
    return doc


def dump_doc(doc: CommentedMap) -> str:
    out = io.StringIO()
    _yaml().dump(doc, out)
    return out.getvalue()


def _section(parent: CommentedMap, name: str) -> CommentedMap:
    """A block-style mapping at parent[name], created if missing or empty."""
    value = parent.get(name)
    if not isinstance(value, CommentedMap):
        value = CommentedMap()
        parent[name] = value
    value.fa.set_block_style()
    return value


def _flow(items: Iterable[Any]) -> CommentedSeq:
    seq = CommentedSeq(items)
    seq.fa.set_flow_style()
    return seq


def _flow_map(items: dict[str, Any]) -> CommentedMap:
    m = CommentedMap(items)
    m.fa.set_flow_style()
    return m


def _set_fields(
    entry: CommentedMap, values: dict[str, Any], fields: Iterable[str]
) -> None:
    """Set each field, or remove it when the value is None/empty."""
    for name in fields:
        if name not in values:
            continue
        value = values[name]
        if value is None or value == "" or value == []:
            entry.pop(name, None)
        elif isinstance(value, list):
            entry[name] = _flow(value)
        elif isinstance(value, dict):
            entry[name] = _flow_map(value) if value else _flow_map({})
        else:
            entry[name] = value


def _put(
    table: CommentedMap, key: str, original: str | None, entry: CommentedMap
) -> None:
    """Insert or replace table[key], keeping the position of `original`."""
    if original is not None and original != key and original in table:
        position = list(table).index(original)
        del table[original]
        table.insert(position, key, entry)
    else:
        table[key] = entry


def _check_key(kind: str, key: str) -> str:
    key = (key or "").strip()
    if not KEY_RE.match(key):
        raise EditError(
            f"{kind} name {key!r} must start with a letter or digit and contain "
            "only letters, digits and _ . + -"
        )
    return key


def split_list(text: str | None) -> list[str]:
    return [p.strip() for p in re.split(r"[,\s]+", text or "") if p.strip()]


def parse_cell(text: str) -> list[float]:
    try:
        cell = [float(x) for x in split_list(text)]
    except ValueError:
        raise EditError(f"Unit cell {text!r} must be numbers") from None
    if len(cell) not in (3, 6):
        raise EditError("Unit cell needs 6 values (or 3 for right angles)")
    return [int(x) if x.is_integer() else x for x in cell]


# Edits. Each takes the document and changes it in place.

Edit = Callable[[CommentedMap], None]


def set_sample(key: str, values: dict[str, Any], original: str | None = None) -> Edit:
    key = _check_key("Sample", key)
    for required in ("name", "space_group", "unit_cell"):
        if not values.get(required):
            raise EditError(f"Sample {required.replace('_', ' ')} is required")
    cell = values["unit_cell"]
    cell = parse_cell(cell) if isinstance(cell, str) else cell
    full = cell if len(cell) == 6 else [*cell, 90, 90, 90]
    problems = check_symmetry(values["space_group"], full)
    if problems:
        raise EditError(problems)
    # A number or spaced name is saved as the short name: 19 → P212121
    values = {
        **values,
        "space_group": space_group_name(values["space_group"]),
        "unit_cell": cell,
    }

    if "sequence" in values:
        try:
            sequence = sample_sequence(values["sequence"])
            values["sequence"] = (
                DoubleQuotedScalarString(sequence) if sequence else None
            )
        except ValueError as e:
            raise EditError(str(e)) from e

    def edit(doc: CommentedMap) -> None:
        samples = _section(doc, "samples")
        if key in samples and key != original:
            raise EditError(f"Sample {key!r} already exists")
        existing = samples.get(original if original is not None else key)
        entry = existing if isinstance(existing, CommentedMap) else CommentedMap()
        _set_fields(entry, values, SAMPLE_FIELDS)
        _put(samples, key, original, entry)

    return edit


def delete_entry(section: str, key: str) -> Edit:
    def edit(doc: CommentedMap) -> None:
        table = doc.get(section)
        if not isinstance(table, CommentedMap) or key not in table:
            raise EditError(f"No {section} entry {key!r}")
        del table[key]

    return edit


def _check_dataset_name(name: str) -> str:
    """Dataset names are shown as written (Fe³⁺ TDO); directories use
    `pipeline.path_name`. Only what would break a target, URL or path is
    refused."""
    name = (name or "").strip()
    if not name or name in (".", ".."):
        raise EditError("A dataset needs a name")
    if "/" in name or any(unicodedata.category(c).startswith("C") for c in name):
        raise EditError(f"Dataset name {name!r} can't contain / or control characters")
    return name


def set_dataset(name: str, values: dict[str, Any], original: str | None = None) -> Edit:
    name = _check_dataset_name(name)
    if isinstance(values.get("unit_cell"), str):
        values = {**values, "unit_cell": parse_cell(values["unit_cell"])}
    if values.get("space_group"):
        try:
            values = {
                **values,
                "space_group": override_space_group(values["space_group"]),
            }
        except ValueError as e:
            raise EditError(str(e)) from e
    if values.get("runs"):
        try:
            parse_run_list(values["runs"])
        except ValueError as e:
            raise EditError(str(e)) from None
    if "approaches" in values:
        approaches = values["approaches"] or {}
        unknown = set(approaches) - set(DATASET_STAGES)
        if unknown:
            raise EditError(
                f"Approaches can't be chosen for {', '.join(sorted(unknown))}"
            )
        # In stage order, leaving out the ones that follow the current approach
        values = {
            **values,
            "approaches": {
                s: approaches[s] for s in DATASET_STAGES if approaches.get(s)
            },
        }
    if values.get("note"):
        note = str(values["note"]).strip()
        values = {**values, "note": LiteralScalarString(note) if "\n" in note else note}
    if not any(values.get(f) for f in DATASET_RULE_FIELDS):
        raise EditError("A dataset needs at least one of sample, chips, runs or tags")

    def edit(doc: CommentedMap) -> None:
        datasets = _section(doc, "datasets")
        if name in datasets and name != original:
            raise EditError(f"Dataset {name!r} already exists")
        existing = datasets.get(original if original is not None else name)
        entry = existing if isinstance(existing, CommentedMap) else CommentedMap()
        entry.fa.set_block_style()
        # Comments after the entry belong to its last key, so they go with it
        last = list(entry)[-1] if entry else None
        trailing = entry.ca.items.get(last) if last is not None else None
        if "approaches" in values:
            # The older keys are now in `approaches`, which takes their place
            keys = list(entry)
            legacy = [k for k, _ in LEGACY_APPROACH_KEYS if k in entry]
            if legacy and "approaches" not in entry:
                entry.insert(keys.index(legacy[0]), "approaches", None)
            for key in legacy:
                entry.pop(key)
        _set_fields(entry, values, DATASET_FIELDS)
        if trailing is not None and entry and list(entry)[-1] != last:
            entry.ca.items[list(entry)[-1]] = trailing
        _put(datasets, name, original, entry)

    return edit


def _set_note(entry: CommentedMap, note: str | None) -> None:
    """Set or (empty) remove an entry's `note`, first in the entry, leaving
    the rest as it is. A note of several lines is written as a YAML block."""
    text = (note or "").strip()
    entry.fa.set_block_style()
    value = LiteralScalarString(text) if "\n" in text else text
    if not text:
        entry.pop("note", None)
    elif "note" in entry:
        entry["note"] = value
    else:
        entry.insert(0, "note", value)


def set_dataset_note(name: str, note: str | None) -> Edit:
    def edit(doc: CommentedMap) -> None:
        entry = _section(doc, "datasets").get(name)
        if not isinstance(entry, CommentedMap):
            raise EditError(f"There is no dataset {name!r}")
        _set_note(entry, note)

    return edit


def set_approach_note(stage: str, name: str, note: str | None) -> Edit:
    """An approach's note, for one defined in the file (built-in ones have
    their own, in approaches.py)."""

    def edit(doc: CommentedMap) -> None:
        stage_map = (doc.get("approaches") or {}).get(stage) or {}
        entry = (stage_map.get("available") or {}).get(name)
        if not isinstance(entry, CommentedMap):
            raise EditError(f"{stage} approach {name!r} is not defined in the file")
        _set_note(entry, note)

    return edit


def set_watch(watch: bool) -> Edit:
    """Scan the data directories for files (`server.watch`), or not, once the
    visit is over. Left out when on, the default."""

    def edit(doc: CommentedMap) -> None:
        server = _section(doc, "server")
        if watch:
            server.pop("watch", None)
            if not server:
                del doc["server"]
        else:
            server["watch"] = False

    return edit


def set_runs_locked(locked: bool) -> Edit:
    """Lock the runs' metadata (`server.runs_locked`), or unlock it. Left out
    when unlocked, the default."""

    def edit(doc: CommentedMap) -> None:
        server = _section(doc, "server")
        if locked:
            server["runs_locked"] = True
        else:
            server.pop("runs_locked", None)
            if not server:
                del doc["server"]

    return edit


RANGE_KINDS = ("geometry", "mask", "distance", "xes_calibration")


def range_table(config: Config, kind: str) -> dict[str, Any]:
    """The config's table for a range kind: geometry/mask paths, or
    nexus.distance in mm."""
    if kind == "distance":
        return dict(config.nexus.distance)
    if kind == "xes_calibration":
        return dict(config.xes.calibration)
    return dict(getattr(config, kind))


def _parse_distance(text: str) -> float:
    try:
        mm = float(text)
    except ValueError:
        raise ValueError(f"Distance {text!r} is not a number of mm") from None
    if not mm > 0:
        raise ValueError(f"Distance {text!r} must be positive")
    return mm


def normalise_ranges(
    rows: Iterable[tuple[str, str]], kind: str = "geometry"
) -> list[tuple[str, Any]]:
    """Validated (range, value) rows, blank rows dropped, sorted by start run.
    Values are paths as text, or floats for distance."""
    what = "distance" if kind == "distance" else "file"
    out: list[tuple[RunRange, Any]] = []
    problems = []
    for key, value in rows:
        key, value = (key or "").strip(), (value or "").strip()
        if not key and not value:
            continue
        if not key or not value:
            problems.append(f"Row {key or value!r} needs both a run range and a {what}")
            continue
        try:
            rng = RunRange.parse(key)
            out.append((rng, _parse_distance(value) if kind == "distance" else value))
        except ValueError as e:
            problems.append(str(e))
    try:
        RangeMap({str(r): v for r, v in out})
    except ValueError as e:
        problems.append(str(e))
    if problems:
        raise EditError(problems)
    return [(str(r), v) for r, v in sorted(out, key=lambda item: item[0])]


def set_range_table(kind: str, rows: Iterable[tuple[str, str]]) -> Edit:
    if kind not in RANGE_KINDS:
        raise EditError(f"Unknown table {kind!r}")
    clean = normalise_ranges(rows, kind)

    def edit(doc: CommentedMap) -> None:
        if kind == "distance":
            table = _section(_section(doc, "nexus"), "distance")
        elif kind == "xes_calibration":
            table = _section(_section(doc, "xes"), "calibration")
        else:
            table = _section(doc, kind)
        wanted = dict(clean)
        existing = {str(RunRange.parse(k)): k for k in table}
        for norm, raw in existing.items():
            if norm not in wanted:
                del table[raw]
        for key, value in clean:
            raw = existing.get(key)
            if raw is not None:
                if table[raw] != value and str(table[raw]) != str(value):
                    table[raw] = value
                table.move_to_end(raw)
            else:
                table[key] = value
        if kind == "distance" and not table:
            del doc["nexus"]["distance"]
            if not doc["nexus"]:
                del doc["nexus"]

    return edit


def split_ranges(
    rows: Iterable[tuple[str, str]], start: int, end: int | None, path: str
) -> list[tuple[str, str]]:
    """Rows with runs start..end (end None: open) mapped to `path`, cutting
    any existing ranges that overlap."""
    new = RunRange(start, end)
    out: list[tuple[str, str]] = []
    for key, value in rows:
        rng = RunRange.parse(key)
        if not rng.overlaps(new):
            out.append((str(rng), value))
            continue
        if rng.start < new.start:
            out.append((str(RunRange(rng.start, new.start - 1)), value))
        if new.end is not None and (rng.end is None or rng.end > new.end):
            out.append((str(RunRange(new.end + 1, rng.end)), value))
    out.append((str(new), path))
    return out


def remove_ranges(rows: Iterable[tuple[str, str]], path: str) -> list[tuple[str, str]]:
    """Rows without those mapped to `path`, each taken over by the range just
    before it, else the one just after it (when they meet), else left a
    gap: as when a calibration is dropped, the one before it carries on."""
    kept = sorted(
        ((RunRange.parse(k), v) for k, v in rows), key=lambda item: item[0].start
    )
    i = 0
    while i < len(kept):
        rng, value = kept[i]
        if value != path:
            i += 1
            continue
        del kept[i]
        before = kept[i - 1] if i > 0 else None
        after = kept[i] if i < len(kept) else None
        if before and before[1] != path and before[0].end == rng.start - 1:
            kept[i - 1] = (RunRange(before[0].start, rng.end), before[1])
        elif (
            after
            and after[1] != path
            and rng.end is not None
            and (after[0].start == rng.end + 1)
        ):
            kept[i] = (RunRange(rng.start, after[0].end), after[1])
    return [(str(rng), value) for rng, value in kept]


def add_ranges(
    rows: Iterable[tuple[str, str]], added: Iterable[tuple[str, str]]
) -> list[tuple[str, str]]:
    """`rows` with each of `added` put in (blank ones skipped), cutting back
    the rows it overlaps (split_ranges): a new range from a run onwards needs
    no change to the open range before it. The new rows go in by first run,
    whatever order they came in, so new open ranges 10- and 100- give 10-99
    and 100-: each new row cuts back the earlier-starting ones. Overlaps
    within `rows` are still for normalise_ranges to refuse."""
    out = [(k.strip(), v.strip()) for k, v in rows if k.strip() or v.strip()]
    new_rows: list[tuple[RunRange, str]] = []
    for key, value in added:
        key, value = key.strip(), value.strip()
        if not key and not value:
            continue
        if not key or not value:
            raise EditError(
                f"New row {key or value!r} needs both a run range and a value"
            )
        try:
            new_rows.append((RunRange.parse(key), value))
        except ValueError as e:
            raise EditError(str(e)) from e
    for new, value in sorted(new_rows, key=lambda r: r[0].start):
        try:
            out = split_ranges(out, new.start, new.end, value)
        except ValueError as e:
            raise EditError(str(e)) from e
    return out


def set_current_approach(stage: str, name: str) -> Edit:
    def edit(doc: CommentedMap) -> None:
        stage_map = _section(_section(doc, "approaches"), stage)
        stage_map["current"] = name
        if list(stage_map)[0] != "current":
            stage_map.move_to_end("current", last=False)

    return edit


def set_approach(
    stage: str, name: str, values: dict[str, Any], original: str | None = None
) -> Edit:
    name = _check_key("Approach", name)
    if stage not in STAGES:
        raise EditError(f"Unknown stage {stage!r}")

    def edit(doc: CommentedMap) -> None:
        stage_map = _section(_section(doc, "approaches"), stage)
        # A new section keeps the built-in current approach: adding one
        # doesn't make it current (set_current_approach does)
        stage_map.setdefault("current", BUILTIN_CURRENT[stage])
        available = _section(stage_map, "available")
        if name in available and name != original:
            raise EditError(f"{stage} approach {name!r} already exists")
        existing = available.get(original if original is not None else name)
        entry = existing if isinstance(existing, CommentedMap) else CommentedMap()
        _set_fields(entry, values, APPROACH_FIELDS)
        if "note" in values:
            _set_note(entry, values["note"])
        _put(available, name, original, entry)
        if original is not None and original != name:
            if stage_map.get("current") == original:
                stage_map["current"] = name

    return edit


def move_datasets(stage: str, source: str, target: str | None) -> Edit:
    """Make every dataset that picks `source` for `stage` pick `target`, or
    with none, follow the current approach."""
    if stage not in DATASET_STAGES:
        raise EditError(f"Approaches can't be chosen for {stage}")
    if source == target:
        raise EditError(f"The datasets already use {source!r}")
    legacy = [key for key, s in LEGACY_APPROACH_KEYS if s == stage]

    def edit(doc: CommentedMap) -> None:
        moved = 0
        for entry in (doc.get("datasets") or {}).values():
            approaches = entry.get("approaches")
            if approaches and approaches.get(stage) == source:
                if target is None:
                    del approaches[stage]
                else:
                    approaches[stage] = target
                moved += 1
            for key in legacy:
                if entry.get(key) == source:
                    if target is None:
                        del entry[key]
                    else:
                        entry[key] = target
                    moved += 1
        if not moved:
            raise EditError(f"No dataset uses {stage} approach {source!r}")

    return edit


def retire_approach(stage: str, name: str, retired: bool) -> Edit:
    def edit(doc: CommentedMap) -> None:
        stage_map = _section(_section(doc, "approaches"), stage)
        stage_map.setdefault("current", BUILTIN_CURRENT[stage])
        available = _section(stage_map, "available")
        if name not in available:
            available[name] = CommentedMap(extends=name)
        if retired:
            available[name]["retired"] = True
        else:
            available[name].pop("retired", None)
            if dict(available[name]) == {"extends": name}:
                del available[name]

    return edit


def check_retired_selections(
    before: Config, after: Config, renames: dict[str, str] | None = None
) -> None:
    """Existing references survive retirement; new selections require an active recipe."""

    def check(stage: str, name: str | None, previous: str | None) -> None:
        if name is not None and name != previous:
            approach = after.approaches[stage].available.get(name)
            if approach is not None and approach.retired:
                raise EditError(f"{stage} approach {name!r} is retired")

    for stage, choices in after.approaches.items():
        old = before.approaches[stage]
        check(stage, choices.current, old.current)
        for name, approach in choices.available.items():
            previous = old.available.get(name)
            if approach.extends != name:  # built-in override
                check(stage, approach.extends, previous.extends if previous else None)
    old_names = {new: old for old, new in (renames or {}).items()}
    for name, rule in after.datasets.items():
        previous_rule = before.datasets.get(old_names.get(name, name))
        for stage, approach_name in rule.approaches.items():
            check(
                stage,
                approach_name,
                previous_rule.approaches.get(stage) if previous_rule else None,
            )


def delete_approach(stage: str, name: str) -> Edit:
    def edit(doc: CommentedMap) -> None:
        stage_map = (doc.get("approaches") or {}).get(stage) or {}
        available = stage_map.get("available") or {}
        if name not in available:
            raise EditError(f"{stage} approach {name!r} is not defined in the file")
        if stage_map.get("current") == name:
            raise EditError(f"{name!r} is the current {stage} approach")
        del available[name]

    return edit


# Impact of a change on existing results


@dataclass
class Change:
    stage: str
    target: str
    before: str
    after: str
    detail: str = ""


@dataclass
class Impact:
    rerun: dict[str, list[Change]] = field(default_factory=dict)
    restored: dict[str, list[Change]] = field(default_factory=dict)
    blocked: list[Change] = field(default_factory=list)
    added: dict[str, list[str]] = field(default_factory=dict)
    removed: dict[str, list[str]] = field(default_factory=dict)
    pending_blocked: list[int] = field(default_factory=list)
    pending_unblocked: list[int] = field(default_factory=list)
    mean_seconds: dict[str, float] = field(default_factory=dict)
    warnings_added: list[str] = field(default_factory=list)
    warnings_removed: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not any(
            [
                *self.rerun.values(),
                *self.restored.values(),
                self.blocked,
                *self.added.values(),
                *self.removed.values(),
                self.pending_blocked,
                self.pending_unblocked,
            ]
        )

    def job_hours(self, stage: str) -> float | None:
        mean = self.mean_seconds.get(stage)
        n = len(self.rerun.get(stage, []))
        return None if mean is None or not n else n * mean / 3600


def compute_impact(old: Config, new: Config, db: Database) -> Impact:
    # Both configs plan over the same files and jobs: read them once
    with memoized():
        return _compute_impact(old, new, db)


def _compute_impact(old: Config, new: Config, db: Database) -> Impact:
    impact = Impact()
    old_targets = all_targets(old, db)
    new_targets = all_targets(new, db)
    for stage in STAGES:
        before = _states(old, db, stage, old_targets[stage])
        after = _states(new, db, stage, new_targets[stage])
        # A run's integrations, by approach whichever is current
        runs_before = {_run_of(t) for t in before if stage in RUN_STAGES}
        runs_after = {_run_of(t) for t in after if stage in RUN_STAGES}
        rerun, restored, removed = [], [], []
        for target, b in before.items():
            a = after.get(target)
            if a is None and stage in RUN_STAGES and _run_of(target) in runs_after:
                continue  # no longer needed with this approach: kept, not rerun
            if a is None and stage != "downstream":
                removed.append(b.target)  # dataset deleted or renamed, run unconfirmed
                continue
            # A downstream target exists only while its reduce result is current
            a_status = a.status if a else "waiting"
            a_detail = a.detail if a else "redone after its reduce result"
            if b.status == "current" and a_status != "current":
                change = Change(stage, b.target, b.status, a_status, a_detail)
                rerun.append(change)
                if stage == "integrate" and a_status == "unresolvable":
                    impact.blocked.append(change)
            elif b.status != "current" and a_status == "current":
                restored.append(Change(stage, b.target, b.status, a_status))
        added = [t for t in after if t not in before]
        if stage in RUN_STAGES:
            # A run already processed, now needed with another approach
            again = [t for t in added if _run_of(t) in runs_before]
            added = [t for t in added if t not in again]
            for target in again:
                a = after[target]
                if a.status == "current":
                    restored.append(Change(stage, a.target, "not needed", a.status))
                else:
                    rerun.append(
                        Change(stage, a.target, "not needed", a.status, a.detail)
                    )
                    if stage == "integrate" and a.status == "unresolvable":
                        impact.blocked.append(rerun[-1])
        impact.rerun[stage] = rerun
        impact.restored[stage] = restored
        impact.added[stage] = [after[k].target for k in added]
        impact.removed[stage] = removed
        durations = db.stage_durations(stage)
        if durations:
            impact.mean_seconds[stage] = statistics.mean(durations)

    # Ready runs waiting for confirmation
    for row in db.runs():
        if row["ready_at"] is None or row["confirmed_at"] is not None or row["bad"]:
            continue
        ok_before = _resolvable(old, db, row["run"])
        ok_after = _resolvable(new, db, row["run"])
        if ok_before and not ok_after:
            impact.pending_blocked.append(row["run"])
        elif ok_after and not ok_before:
            impact.pending_unblocked.append(row["run"])

    old_w, new_w = set(old.file_warnings()), set(new.file_warnings())
    impact.warnings_added = sorted(new_w - old_w)
    impact.warnings_removed = sorted(old_w - new_w)
    return impact


def _states(
    config: Config, db: Database, stage: str, targets: list[str]
) -> dict[Any, TargetState]:
    """Each target's state, keyed so that the same target compares equal in
    two configs: per-run handles as (run, approach), since `run:N` names
    whichever approach is current."""
    out: dict[Any, TargetState] = {}
    for t in targets:
        key: Any = split_stage_target(config, stage, t) if stage in RUN_STAGES else t
        out[key] = target_state(config, db, stage, t)
    return out


def _run_of(key: Any) -> Any:
    return key[0] if isinstance(key, tuple) else key


def _resolvable(config: Config, db: Database, run: int) -> bool:
    from .pipeline import Unresolvable

    try:
        plan_integrate(config, db, run)
        return True
    except Unresolvable:
        return False


# Proposals and saving


@dataclass
class Proposal:
    message: str
    base_hash: str
    old_text: str
    new_text: str
    config: Config
    impact: Impact

    @property
    def new_hash(self) -> str:
        return text_hash(self.new_text)

    @property
    def unchanged(self) -> bool:
        return self.old_text == self.new_text

    def diff(self) -> list[str]:
        return list(
            difflib.unified_diff(
                self.old_text.splitlines(),
                self.new_text.splitlines(),
                "before",
                "after",
                lineterm="",
                n=2,
            )
        )


class ConfigEditor:
    def __init__(self, path: Path, db: Database, git_commit: bool = False):
        self.path = Path(path).resolve()
        self.db = db
        self.git_commit = git_commit

    def read(self) -> tuple[str, str]:
        text = self.path.read_text()
        return text, text_hash(text)

    def validate(self, text: str) -> Config:
        try:
            return config_from_text(text, self.path)
        except EditError:
            raise
        except Exception as e:  # noqa: BLE001 - yaml and pydantic errors
            raise EditError(_describe(e)) from None

    def propose(
        self,
        change: Edit | str,
        base_hash: str | None,
        message: str,
        current: Config | None = None,
        renames: dict[str, str] | None = None,
    ) -> Proposal:
        """Apply an edit (or replace the whole text) without saving it."""
        old_text, old_hash = self.read()
        if base_hash and base_hash != old_hash:
            raise ConflictError(
                "The config file changed since this page was loaded. "
                "Reload the page and make the change again."
            )
        if isinstance(change, str):
            new_text = change.replace("\r\n", "\n")
        else:
            doc = load_doc(old_text)
            change(doc)
            new_text = dump_doc(doc)
        new_config = self.validate(new_text)
        try:
            old_config = config_from_text(old_text, self.path)
        except Exception:  # noqa: BLE001 - the file on disk is broken: compare to what's running
            old_config = current or new_config
        check_retired_selections(old_config, new_config, renames)
        impact = compute_impact(old_config, new_config, self.db)
        return Proposal(message, old_hash, old_text, new_text, new_config, impact)

    def commit(
        self,
        new_text: str,
        base_hash: str,
        who: str,
        message: str,
        renames: dict[str, str] | None = None,
    ) -> str:
        """Write previewed text, if the file is still what was previewed."""
        new_text = new_text.replace("\r\n", "\n")
        new_config = self.validate(new_text)
        old_text, old_hash = self.read()
        if old_hash != base_hash:
            raise ConflictError(
                "The config file changed since the preview (someone else saved, "
                "or it was edited by hand). Nothing was written: make the change again."
            )
        if old_text == new_text:
            return old_hash
        try:
            old_config = self.validate(old_text)
        except EditError:
            pass  # Allow repairing invalid YAML.
        else:
            check_retired_selections(old_config, new_config, renames)
        self._backup(old_text)
        self._atomic_write(new_text)
        new_hash = text_hash(new_text)
        diff = "\n".join(
            difflib.unified_diff(
                old_text.splitlines(), new_text.splitlines(), lineterm="", n=1
            )
        )
        self.db.log_config_edit(who, message, old_hash, new_hash, diff)
        if self.git_commit:
            self._git_commit(who, message)
        logger.info("Config edited by %s: %s", who, message)
        return new_hash

    def _backup(self, text: str) -> None:
        history = self.path.parent / HISTORY_DIR
        history.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (history / f"{self.path.stem}.{stamp}.{text_hash(text)}.yaml").write_text(text)

    def _atomic_write(self, text: str) -> None:
        mode = self.path.stat().st_mode & 0o777
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _git_commit(self, who: str, message: str) -> None:
        cwd = self.path.parent
        result = subprocess.run(
            [
                "git",
                "commit",
                "-q",
                "-m",
                f"{message}\n\nEdited in pal by {who}",
                "--",
                self.path.name,
            ],
            cwd=cwd,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            # Possibly untracked: add it once, then commit
            add = subprocess.run(
                ["git", "add", "--", self.path.name],
                cwd=cwd,
                capture_output=True,
                text=True,
            )
            if add.returncode == 0:
                result = subprocess.run(
                    [
                        "git",
                        "commit",
                        "-q",
                        "-m",
                        f"{message}\n\nEdited in pal by {who}",
                        "--",
                        self.path.name,
                    ],
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                )
        if result.returncode != 0:
            logger.warning("git commit of config failed: %s", result.stderr.strip())


def _describe(error: Exception) -> list[str]:
    """Readable problems from a pydantic ValidationError or a YAML error."""
    errors = getattr(error, "errors", None)
    if callable(errors):
        out = []
        for e in errors():
            where = ".".join(str(p) for p in e.get("loc", ()))
            msg = str(e.get("msg", "")).removeprefix("Value error, ")
            out.append(f"{where}: {msg}" if where else msg)
        return out
    return [str(error)]


# Usage, to refuse edits that would orphan runs


def sample_usage(config: Config, db: Database, key: str) -> dict[str, list]:
    runs = sorted(r for r, a in db.annotations().items() if a.get("sample") == key)
    datasets = sorted(n for n, d in config.datasets.items() if d.sample == key)
    return {"runs": runs, "datasets": datasets}


def approach_usage(
    config: Config, db: Database, stage: str, name: str
) -> dict[str, Any]:
    datasets = sorted(
        n for n, d in config.datasets.items() if d.approaches.get(stage) == name
    )
    with db.connect() as conn:
        n_jobs = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE stage=? AND approach=?", (stage, name)
        ).fetchone()[0]
    return {
        "current": config.approaches[stage].current == name,
        "datasets": datasets,
        "extends": sorted(
            child
            for child, approach in config.approaches[stage].available.items()
            if child != name and approach.extends == name
        ),
        "jobs": n_jobs,
    }
