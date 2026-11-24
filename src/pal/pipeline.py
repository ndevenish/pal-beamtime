"""Resolve metadata and plan jobs for each stage.

A plan is everything needed to run one stage for one target, plus an input
hash. Two plans with the same hash would produce the same result, so a done
job with the current hash is up to date and any other done job is stale.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Approach, Config, DatasetRule
from .db import Database


class Unresolvable(Exception):
    """A target cannot be processed yet; `problems` says why."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def file_identity(path: Path | str | None) -> list[Any] | None:
    if path is None:
        return None
    p = Path(path)
    try:
        st = p.stat()
        return [str(p), st.st_size, int(st.st_mtime)]
    except FileNotFoundError:
        return [str(p), None, None]


def _hash(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, default=str).encode()
    ).hexdigest()


def run_target(run: int) -> str:
    return f"run:{run}"


def dataset_target(name: str) -> str:
    return f"dataset:{name}"


def product_target(dataset: str, label: str) -> str:
    return f"product:{dataset}/{label}"


def parse_target(target: str) -> tuple[str, str]:
    kind, _, rest = target.partition(":")
    return kind, rest


@dataclass
class Plan:
    stage: str
    target: str
    approach_name: str
    approach: Approach
    context: dict[str, Any]
    hash_inputs: dict[str, Any]
    inputs: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return self.approach.fingerprint()

    @property
    def input_hash(self) -> str:
        return _hash(
            {
                "stage": self.stage,
                "target": self.target,
                "approach": self.approach_name,
                "fingerprint": self.fingerprint,
                "inputs": self.hash_inputs,
            }
        )

    def workdir(self, config: Config) -> Path:
        _, name = parse_target(self.target)
        if self.stage == "integrate":
            leaf = f"{int(name):07d}"
        else:
            leaf = name.replace("/", "_")
        return (
            config.visit.proc_path()
            / self.stage
            / self.approach_name
            / f"{leaf}-{self.input_hash[:8]}"
        )


def sample_context(config: Config, key: str) -> dict[str, Any]:
    sample = config.samples[key]
    return {
        "key": key,
        "name": sample.name,
        "space_group": sample.space_group,
        "unit_cell": sample.unit_cell,
        "pdb": str(sample.pdb) if sample.pdb else None,
        "mtz": str(sample.mtz) if sample.mtz else None,
    }


def _software_context(config: Config) -> dict[str, Any]:
    return {
        "dials_python": config.software.dials_python,
        "pal_python": config.software.pal_python,
        "file_number_base": config.features.file_number_base,
    }


# Integrate


def plan_integrate(config: Config, db: Database, run: int) -> Plan:
    problems: list[str] = []
    row = db.run(run)
    if row is None:
        raise Unresolvable([f"run {run} has not been seen"])
    if row["ready_at"] is None:
        problems.append("data not ready")

    sample_key = row.get("sample")
    if not sample_key:
        problems.append("no sample assigned")
    elif sample_key not in config.samples:
        problems.append(f"unknown sample {sample_key!r}")

    geometry = config.geometry_for(run)
    if config.geometry and geometry is None:
        problems.append("no geometry covers this run")
    mask = config.mask_for(run)
    if config.mask and mask is None:
        problems.append("no mask covers this run")

    files = [
        f for f in db.files(run) if config.detectors[f["detector"]].role == "process"
    ]
    if not files:
        problems.append("no data files for a processing detector")
    if problems:
        raise Unresolvable(problems)
    assert sample_key  # no problems means a known sample

    images: list[str] = []
    make_nxs = False
    raw_file = nxs_file = None
    rayonix = [f for f in files if config.detectors[f["detector"]].kind == "rayonix"]
    if rayonix and config.nexus.enabled:
        if len(rayonix) > 1:
            raise Unresolvable([f"{len(rayonix)} Rayonix files; expected one"])
        raw = Path(rayonix[0]["path"])
        if config.nexus.location == "beside_raw":
            nxs = raw.with_suffix(".nxs")
        else:
            nxs = (
                config.visit.proc_path()
                / "nexus"
                / f"{run:07d}"
                / raw.with_suffix(".nxs").name
            )
        make_nxs, raw_file, nxs_file = True, str(raw), str(nxs)
        images = [str(nxs)]
    else:
        images = sorted(f["path"] for f in files)

    approach_name, approach = config.approach("integrate")
    hitfind = config.visit.hitfind_path()
    context = {
        "run": run,
        "sample": sample_context(config, sample_key),
        "geometry": str(geometry) if geometry else None,
        "mask": str(mask) if mask else None,
        "images": images,
        "make_nxs": make_nxs,
        "raw_file": raw_file,
        "nxs_file": nxs_file,
        "hitfind_dir": str(hitfind / str(run)) if hitfind else None,
        **_software_context(config),
    }
    hash_inputs = {
        "sample": {
            k: v
            for k, v in context["sample"].items()
            if k in ("space_group", "unit_cell")
        },
        "geometry": file_identity(geometry),
        "mask": file_identity(mask),
        "files": sorted([f["path"], f["size"], int(f["mtime"])] for f in files),
        "make_nxs": make_nxs,
    }
    return Plan(
        "integrate", run_target(run), approach_name, approach, context, hash_inputs
    )


def current_done(db: Database, plan: Plan) -> dict | None:
    job = db.job_for_hash(plan.stage, plan.target, plan.input_hash)
    return job if job and job["state"] == "done" else None


# Datasets and reduce


@dataclass
class DatasetStatus:
    name: str
    rule: DatasetRule
    members: list[int]
    complete: bool
    missing: dict[int, str]  # run -> why it is not complete
    integrate_jobs: dict[int, dict]


def dataset_members(config: Config, db: Database, rule: DatasetRule) -> list[int]:
    out = []
    for row in db.runs():
        if row["bad"] or row["confirmed_at"] is None:
            continue
        ann = {k: row.get(k) for k in ("sample", "chip", "condition", "tags")}
        if rule.matches(row["run"], ann):
            out.append(row["run"])
    return out


def dataset_status(config: Config, db: Database, name: str) -> DatasetStatus:
    rule = config.datasets[name]
    members = dataset_members(config, db, rule)
    missing: dict[int, str] = {}
    jobs: dict[int, dict] = {}
    for run in members:
        try:
            plan = plan_integrate(config, db, run)
        except Unresolvable as e:
            missing[run] = str(e)
            continue
        job = db.job_for_hash("integrate", plan.target, plan.input_hash)
        if job is None:
            missing[run] = "not integrated with current inputs"
        elif job["state"] != "done":
            missing[run] = f"integrate {job['state']}"
        else:
            jobs[run] = job
    complete = bool(members) and not missing
    return DatasetStatus(name, rule, members, complete, missing, jobs)


def plan_reduce(config: Config, db: Database, name: str) -> Plan:
    status = dataset_status(config, db, name)
    if not status.members:
        raise Unresolvable(["no confirmed runs match this dataset"])
    if not status.complete:
        raise Unresolvable(
            [f"{len(status.missing)} of {len(status.members)} runs not complete"]
        )
    rule = status.rule
    samples = {(db.run(r) or {}).get("sample") for r in status.members}
    sample_key = rule.sample or (samples.pop() if len(samples) == 1 else None)
    if sample_key is None:
        raise Unresolvable(
            [f"runs have different samples: {sorted(map(str, samples))}"]
        )

    approach_name, approach = config.approach("reduce", rule.approach)
    jobs = [status.integrate_jobs[r] for r in status.members]
    context = {
        "dataset": name,
        "members": status.members,
        "input_dirs": [j["workdir"] for j in jobs],
        "sample": sample_context(config, sample_key),
        "series_repeat": approach.series_repeat,
        "groups": approach.groups(),
        **_software_context(config),
    }
    hash_inputs = {
        "integrate": sorted([j["id"], j["input_hash"]] for j in jobs),
        "reference": file_identity(config.samples[sample_key].pdb),
    }
    return Plan(
        "reduce",
        dataset_target(name),
        approach_name,
        approach,
        context,
        hash_inputs,
        inputs={"integrate_jobs": [j["id"] for j in jobs]},
    )


def product_dir(approach: Approach, label: str) -> str:
    if label == "all":
        return "all"
    for group in approach.groups():
        if group["label"] == label:
            return group["dir"]
    raise KeyError(label)


# Downstream


def plan_downstream(config: Config, db: Database, dataset: str, label: str) -> Plan:
    try:
        reduce_plan = plan_reduce(config, db, dataset)
    except Unresolvable as e:
        raise Unresolvable([f"dataset not reducible: {e}"]) from e
    reduce_job = current_done(db, reduce_plan)
    if reduce_job is None:
        raise Unresolvable(["no current reduce result"])
    product = next(
        (p for p in db.products(reduce_job["id"]) if p["label"] == label), None
    )
    if product is None:
        raise Unresolvable([f"reduce result has no product {label!r}"])
    approach_name, approach = config.approach("downstream")
    sample = reduce_plan.context["sample"]
    if approach.requires_pdb and not sample["pdb"]:
        raise Unresolvable([f"sample {sample['key']} has no pdb"])
    context = {
        "dataset": dataset,
        "label": label,
        "mtz": product["path"],
        "sample": sample,
        **_software_context(config),
    }
    hash_inputs = {
        "reduce": [reduce_job["id"], reduce_job["input_hash"]],
        "mtz": file_identity(product["path"]),
        "pdb": file_identity(sample["pdb"]),
    }
    return Plan(
        "downstream",
        product_target(dataset, label),
        approach_name,
        approach,
        context,
        hash_inputs,
        inputs={"reduce_job": reduce_job["id"], "product": product["id"]},
    )


def current_products(config: Config, db: Database) -> list[tuple[str, str]]:
    """(dataset, label) for every product of a current reduce result."""
    out: list[tuple[str, str]] = []
    for name in config.datasets:
        try:
            plan = plan_reduce(config, db, name)
        except Unresolvable:
            continue
        job = current_done(db, plan)
        if job:
            out.extend((name, p["label"]) for p in db.products(job["id"]))
    return out


def plan_for_target(config: Config, db: Database, stage: str, target: str) -> Plan:
    kind, name = parse_target(target)
    if stage == "integrate" and kind == "run":
        return plan_integrate(config, db, int(name))
    if stage == "reduce" and kind == "dataset":
        if name not in config.datasets:
            raise Unresolvable([f"unknown dataset {name!r}"])
        return plan_reduce(config, db, name)
    if stage == "downstream" and kind == "product":
        dataset, _, label = name.partition("/")
        return plan_downstream(config, db, dataset, label)
    raise ValueError(f"Target {target!r} does not belong to stage {stage!r}")


# Staleness


@dataclass
class TargetState:
    stage: str
    target: str
    status: str  # current | stale | running | failed | never | unresolvable
    detail: str = ""
    latest_job: dict | None = None
    plan: Plan | None = None


def target_state(config: Config, db: Database, stage: str, target: str) -> TargetState:
    latest = db.jobs(stage=stage, target=target, limit=1)
    latest_job = latest[0] if latest else None
    try:
        plan = plan_for_target(config, db, stage, target)
    except Unresolvable as e:
        return TargetState(stage, target, "unresolvable", str(e), latest_job)
    job = db.job_for_hash(stage, target, plan.input_hash)
    if job is not None:
        if job["state"] == "done":
            return TargetState(stage, target, "current", "", job, plan)
        if job["state"] == "failed":
            return TargetState(
                stage, target, "failed", job.get("message") or "", job, plan
            )
        return TargetState(stage, target, "running", job["state"], job, plan)
    if latest_job is None:
        return TargetState(stage, target, "never", "", None, plan)
    if (
        latest_job["fingerprint"] != plan.fingerprint
        or latest_job["approach"] != plan.approach_name
    ):
        why = f"approach changed ({latest_job['approach']} -> {plan.approach_name})"
    else:
        why = "inputs changed"
    return TargetState(stage, target, "stale", why, latest_job, plan)


def all_targets(config: Config, db: Database) -> dict[str, list[str]]:
    integrate = [
        run_target(r["run"])
        for r in db.runs()
        if r["confirmed_at"] is not None and not r["bad"]
    ]
    reduce = [dataset_target(name) for name in config.datasets]
    downstream = [product_target(d, label) for d, label in current_products(config, db)]
    return {"integrate": integrate, "reduce": reduce, "downstream": downstream}


def stale_summary(config: Config, db: Database) -> dict[str, list[TargetState]]:
    """Every target that has a result, but not one for its current inputs."""
    out: dict[str, list[TargetState]] = {}
    for stage, targets in all_targets(config, db).items():
        states = [target_state(config, db, stage, t) for t in targets]
        out[stage] = [s for s in states if s.status == "stale"]
    return out
