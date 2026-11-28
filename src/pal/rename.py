"""Renaming a dataset without losing its results.

A dataset's jobs are recorded against its name (`dataset:NAME` for reduce
and xes_reduce, `product:NAME/LABEL` for downstream), its products carry it,
and the name is part of every input hash (pipeline.Plan.input_hash). A
rename moves all of them to the new name, and gives the results that were
current under the old name the hash they have under the new one, so they
stay current: nothing is reprocessed for a rename alone. If the edit also
changed what the dataset is made from (its rule, its approaches), the new
plans differ and those results are stale as for any other change.

Workdirs keep the old name: jobs record their own workdir.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .config import Config
from .db import Database
from .pipeline import (
    Plan,
    Unresolvable,
    current_done,
    dataset_target,
    plan_downstream,
    plan_for_target,
)

DATASET_LEVEL = ("reduce", "xes_reduce")


@dataclass
class Renamed:
    moved: int  # jobs now under the new name
    kept_current: int  # results still current under it


def _dataset_plans(config: Config, db: Database, name: str) -> list[Plan]:
    """The plans of a dataset's reduce and xes_reduce, as they stand."""
    plans = []
    for stage in DATASET_LEVEL:
        try:
            plans.append(plan_for_target(config, db, stage, dataset_target(name)))
        except Unresolvable:
            pass
    return plans


def _downstream_plans(config: Config, db: Database, name: str) -> list[Plan]:
    """The plans of downstream on each product of the dataset's current
    reduce result."""
    try:
        reduce = plan_for_target(config, db, "reduce", dataset_target(name))
    except Unresolvable:
        return []
    job = current_done(db, reduce)
    if job is None:
        return []
    plans = []
    for product in db.products(job["id"]):
        try:
            plans.append(plan_downstream(config, db, name, product["label"]))
        except Unresolvable:
            pass
    return plans


def _same(before: Plan, after: Plan, hashes: dict[str, str]) -> bool:
    """Whether two plans make the same result, but for the target: the same
    approach and inputs, upstream hashes read through the rename's."""
    inputs = json.dumps(before.hash_inputs, sort_keys=True, default=str)
    for old, new in hashes.items():
        inputs = inputs.replace(old, new)
    return (
        before.stage == after.stage
        and before.approach_name == after.approach_name
        and before.fingerprint == after.fingerprint
        and inputs == json.dumps(after.hash_inputs, sort_keys=True, default=str)
    )


def _carry(
    db: Database, before: list[Plan], after: list[Plan], hashes: dict[str, str]
) -> int:
    kept = 0
    for b in before:
        for a in after:
            if _same(b, a, hashes):
                kept += db.rehash_jobs(a.stage, a.target, b.input_hash, a.input_hash)
                hashes[b.input_hash] = a.input_hash
    return kept


def rename_dataset(
    db: Database, before: Config, after: Config, old: str, new: str
) -> Renamed:
    """Move dataset `old`'s results to `new`. `before` and `after` are the
    config either side of the rename; call it once `after` is saved, before
    the scheduler sees it, so it doesn't start the new name from scratch."""
    with db.connect():  # one transaction
        reduces = _dataset_plans(before, db, old)
        downstream = _downstream_plans(before, db, old)
        moved = db.relabel_dataset(old, new)
        hashes: dict[str, str] = {}
        # Reduces first: downstream inputs include their hashes
        kept = _carry(db, reduces, _dataset_plans(after, db, new), hashes)
        kept += _carry(db, downstream, _downstream_plans(after, db, new), hashes)
    return Renamed(moved=moved, kept_current=kept)


def check_rename(before: Config, after: Config, old: str, new: str) -> list[str]:
    """Why a rename can't be applied to these configs, if it can't."""
    problems = []
    if old not in before.datasets:
        problems.append(f"There is no dataset {old!r} to rename")
    if new in before.datasets:
        problems.append(f"Dataset {new!r} already exists")
    if new not in after.datasets or old in after.datasets:
        problems.append(f"The change doesn't rename {old!r} to {new!r}")
    return problems
