"""Resolve metadata and plan jobs for each stage.

A plan is everything needed to run one stage for one target, plus an input
hash. Two plans with the same hash would produce the same result, so a done
job with the current hash is up to date and any other done job is stale.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .approaches import XES_MIXED_REDUCE, XES_PROCESS
from .binaries import program_version, version_number
from .config import FROZEN, RUN_STAGES, Approach, Config, DatasetRule
from .crystal import (
    check_symmetry,
    find_space_group,
    reference_space_group,
    symmetry_reintegration_reason,
)
from .db import Database
from .geometry import DetectorGeometry, GeometryError, read_refined
from .ranges import RangeMap

logger = logging.getLogger(__name__)


class Unresolvable(Exception):
    """A target cannot be processed yet; `problems` says why."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


# Within `memoized()`, work that only reads (file stats, dataset statuses)
# is done once per key: for an API request that plans many targets over the
# same files and datasets. Never around the scheduler, which changes what it
# reads as it goes.
_memo: ContextVar[dict[Any, Any] | None] = ContextVar("pipeline_memo", default=None)


@contextmanager
def memoized(*, bulk: bool = False) -> Generator[None]:
    """Reuse read-only results for the rest of this block (see _memo)."""
    if _memo.get() is not None:
        yield
        return
    token = _memo.set({"bulk": bulk})
    try:
        yield
    finally:
        _memo.reset(token)


def _once[T](key: Any, compute: Callable[[], T]) -> T:
    memo = _memo.get()
    if memo is None:
        return compute()
    if key not in memo:
        memo[key] = compute()
    return memo[key]


def file_identity(path: Path | str | None) -> list[Any] | None:
    if path is None:
        return None
    return _once(("file_identity", str(path)), lambda: _file_identity(Path(path)))


def _file_identity(p: Path) -> list[Any]:
    try:
        st = p.stat()
        return [str(p), st.st_size, int(st.st_mtime)]
    except FileNotFoundError:
        return [str(p), None, None]


# Database reads, memoized like the rest (shared lists: callers only read them)


def _runs(db: Database) -> list[dict]:
    return _once(("runs", id(db)), db.runs)


def _bulk_reads() -> bool:
    memo = _memo.get()
    return memo is not None and memo["bulk"]


def _run(db: Database, run: int) -> dict | None:
    if not _bulk_reads():
        return db.run(run)
    rows = _once(("runs_by_number", id(db)), lambda: {r["run"]: r for r in _runs(db)})
    return rows.get(run)


def _files_by_run(db: Database) -> dict[int, list[dict]]:
    rows: dict[int, list[dict]] = defaultdict(list)
    for row in db.files():
        rows[row["run"]].append(row)
    return rows


def _files(db: Database, run: int) -> list[dict]:
    if _bulk_reads():
        return _once(("files_by_run", id(db)), lambda: _files_by_run(db)).get(run, [])
    return _once(("files", id(db), run), lambda: db.files(run))


def _jobs_by_target(db: Database, stage: str) -> dict[str, list[dict]]:
    rows: dict[str, list[dict]] = defaultdict(list)
    for row in db.jobs(stage=stage):
        rows[row["target"]].append(row)
    return rows


def _jobs(
    db: Database,
    stage: str,
    target: str,
    states: tuple[str, ...] | None = None,
    limit: int | None = None,
) -> list[dict]:
    if _bulk_reads() and stage in RUN_STAGES:
        rows = _once(
            ("jobs_by_target", id(db), stage), lambda: _jobs_by_target(db, stage)
        )
        jobs = rows.get(target, [])
        if states is not None:
            jobs = [job for job in jobs if job["state"] in states]
        return jobs[:limit] if limit else jobs
    return _once(
        ("jobs", id(db), stage, target, states, limit),
        lambda: db.jobs(stage=stage, target=target, states=states, limit=limit),
    )


def _job_for_hash(
    db: Database, stage: str, target: str, input_hash: str
) -> dict | None:
    if _bulk_reads() and stage in RUN_STAGES:
        return next(
            (
                job
                for job in _jobs(db, stage, target)
                if job["input_hash"] == input_hash and job["state"] != "cancelled"
            ),
            None,
        )
    return db.job_for_hash(stage, target, input_hash)


def _hash(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, default=str).encode()
    ).hexdigest()


def run_target(run: int) -> str:
    return f"run:{run}"


# A run's alternate integrate inputs, in the output HKL basis.
type IntegrationCrystal = tuple[str, tuple[float, ...]]


def stage_target(
    config: Config,
    stage: str,
    run: int,
    approach: str | None = None,
    crystal: IntegrationCrystal | None = None,
) -> str:
    """The handle for one per-run variant. Jobs are recorded against run:N."""
    current = config.approaches[stage].current
    approach = approach or current
    if crystal is not None:
        group, cell = crystal
        return f"{run_target(run)}@{approach}@{group}@{','.join(map(str, cell))}"
    return run_target(run) if approach == current else f"{run_target(run)}@{approach}"


def split_stage_target(
    config: Config, stage: str, target: str
) -> tuple[int, str, IntegrationCrystal | None]:
    kind, name = parse_target(target)
    run, _, variant = name.partition("@")
    if kind != "run":
        raise ValueError(f"Target {target!r} is not a run")
    approach, sep, symmetry = variant.partition("@")
    crystal: IntegrationCrystal | None = None
    if sep:
        if stage != "integrate":
            raise ValueError(f"Target {target!r} has a crystal outside integration")
        group, _, cell = symmetry.partition("@")
        crystal = group, tuple(map(float, cell.split(",")))
    return int(run), approach or config.approaches[stage].current, crystal


def job_crystal(job: dict) -> IntegrationCrystal | None:
    crystal = (job.get("inputs") or {}).get("integration_crystal")
    return (crystal[0], tuple(crystal[1])) if crystal else None


def job_stage_target(config: Config, job: dict) -> str:
    stage = job["stage"]
    if stage not in RUN_STAGES:
        return job["target"]
    _, run = parse_target(job["target"])
    return stage_target(config, stage, int(run), job["approach"], job_crystal(job))


def dataset_approach(config: Config, rule: DatasetRule, stage: str) -> str:
    """The approach of a stage a dataset uses: its pin, else the current one."""
    return rule.approaches.get(stage) or config.approaches[stage].current


def run_demands(
    config: Config, row: dict[str, Any], stage: str
) -> dict[str, list[str]]:
    """Each approach of a per-run stage that datasets need for a run, with the
    names of the datasets that need it (those it matches that use the stage,
    by their pin or else the current approach)."""
    ann = {k: row.get(k) for k in ("sample", "chip", "tags")}
    demands: dict[str, list[str]] = {}
    for name, rule in config.datasets.items():
        if rule.uses(stage) and rule.matches(row["run"], ann):
            demands.setdefault(dataset_approach(config, rule, stage), []).append(name)
    return demands


def run_approaches(config: Config, row: dict[str, Any], stage: str) -> list[str]:
    """The approaches of a per-run stage a run is needed with: that of every
    dataset it matches (the current one first), or the current one if it
    matches none."""
    current = config.approaches[stage].current
    needed = set(run_demands(config, row, stage)) or {current}
    return sorted(needed, key=lambda a: (a != current, a))


def _newest_done(
    db: Database, stage: str, run: int, approach: str | None
) -> dict | None:
    """A frozen run's result in a per-run stage: its newest finished job,
    whatever its inputs; with `approach`, its newest with that approach if it
    has one. Frozen runs are never processed again, so this never waits."""
    jobs = _jobs(db, stage, run_target(run), states=("done",))
    if approach is not None:
        jobs = [j for j in jobs if j["approach"] == approach] or jobs
    return jobs[0] if jobs else None


_PATH_UNSAFE = re.compile(r"[^A-Za-z0-9_.+\-\u2212]")


def path_name(name: str) -> str:
    """A name as it appears in a directory name. Superscript and subscript
    digits and signs become their plain forms (NFKD: Fe³⁺ -> Fe3+, and ⁻ ->
    U+2212 MINUS SIGN, which is kept), accents are dropped (Å -> A), and
    anything else outside letters, digits and _ . + - becomes _. Names
    already in that set are unchanged."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c)
    )
    return _PATH_UNSAFE.sub("_", plain)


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
        if parse_target(self.target)[0] == "run":
            leaf = f"{int(name):07d}"
        else:
            leaf = path_name(name.replace("/", "_"))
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
        "file_number_base": config.features.file_number_base,
    }


# Integrate


def plan_integrate(
    config: Config,
    db: Database,
    run: int,
    approach: str | None = None,
    crystal: IntegrationCrystal | None = None,
) -> Plan:
    return _once(
        ("integrate", id(config), id(db), run, approach, crystal),
        lambda: _plan_integrate(config, db, run, approach, crystal),
    )


def _plan_integrate(
    config: Config,
    db: Database,
    run: int,
    approach: str | None,
    crystal: IntegrationCrystal | None,
) -> Plan:
    """`approach`: the integrate approach to plan with, default the current
    one. The job target is `run:N` whichever it is."""
    problems: list[str] = []
    _check_approach(config, "integrate", approach)
    row = _run(db, run)
    if row is None:
        raise Unresolvable([f"run {run} has not been seen"])
    if row["ready_at"] is None:
        problems.append("data not ready")

    sample_key = row.get("sample")
    if not sample_key:
        problems.append("no sample assigned")
    elif sample_key not in config.samples:
        problems.append(f"unknown sample {sample_key!r}")

    data = _run_data(config, db, run, problems)
    if problems:
        raise Unresolvable(problems)
    assert sample_key  # no problems means a known sample
    assert data is not None

    approach_name, approach_def = config.approach("integrate", approach)
    hitfind = config.visit.hitfind_path()
    sample = sample_context(config, sample_key)
    if crystal is not None:
        sample.update(space_group=crystal[0], unit_cell=list(crystal[1]))
    context = {
        "run": run,
        "sample": sample,
        **data.context,
        "hitfind_dir": str(hitfind / str(run)) if hitfind else None,
        **_software_context(config),
    }
    hash_inputs: dict[str, Any] = {
        "sample": {
            k: v
            for k, v in context["sample"].items()
            if k in ("space_group", "unit_cell")
        },
        **data.hash_inputs,
    }
    return Plan(
        "integrate",
        run_target(run),
        approach_name,
        approach_def,
        context,
        hash_inputs,
        inputs={"integration_crystal": crystal} if crystal is not None else {},
    )


def _check_approach(config: Config, stage: str, approach: str | None) -> None:
    if approach is not None and approach not in config.approaches[stage].available:
        raise Unresolvable([f"unknown {stage} approach {approach!r}"])


@dataclass
class RunData:
    """A run's images, geometry and mask, shared by characterise and integrate."""

    context: dict[str, Any]
    hash_inputs: dict[str, Any]


@dataclass
class NexusTarget:
    """A run's .nxs, made once from its Rayonix h5 (and remade only if the h5
    changes) by pal itself, with the best geometry known when it is made: the
    refined reference geometry's distance and beam centre, else the measured
    distance (nexus.distance), else the h5's own values. Jobs still apply the
    refined geometry or distance at import, so their results never depend on
    what the file was made with."""

    raw: Path
    nxs: Path
    distance: float | None = None  # mm
    beam_centre: tuple[float, float] | None = None  # fast, slow, pixels
    source: str = "file header"

    def args(self) -> list[str]:
        """rayonix2nxs options for the corrections."""
        out = []
        if self.distance is not None:
            out.append(f"--distance={self.distance:g}")
        if self.beam_centre is not None:
            fast, slow = self.beam_centre
            out.append(f"--beam-centre={fast:.3f},{slow:.3f}")
        return out

    def current(self) -> bool:
        """Whether the .nxs exists and was made after the h5 last changed."""
        try:
            return self.nxs.stat().st_mtime > self.raw.stat().st_mtime
        except OSError:
            return False


def _rayonix_files(config: Config, files: list[dict[str, Any]]) -> list[dict]:
    return [f for f in files if config.detectors[f["detector"]].kind == "rayonix"]


def _nexus_target(
    config: Config, run: int, files: list[dict[str, Any]], problems: list[str]
) -> NexusTarget | None:
    rayonix = _rayonix_files(config, files)
    if len(rayonix) != 1:
        problems.append(
            f"{len(rayonix)} Rayonix files; expected one"
            if rayonix
            else "no Rayonix file"
        )
        return None
    raw = Path(rayonix[0]["path"])
    name = raw.stem + ".nxs"
    if config.nexus.location == "beside_raw":
        nxs = raw.with_name(name)
    else:
        nxs = config.visit.proc_path() / "nexus" / f"{run:07d}" / name
    return NexusTarget(raw, nxs, **_nexus_corrections(config, run))


def _read_refined(path: Path) -> DetectorGeometry:
    """geometry.read_refined, memoized; raises GeometryError as it does."""
    result = _once(("read_refined", str(path)), lambda: _try_read_refined(path))
    if isinstance(result, GeometryError):
        raise result
    return result


def _try_read_refined(path: Path) -> DetectorGeometry | GeometryError:
    try:
        return read_refined(path)
    except GeometryError as e:
        return e


def _nexus_corrections(config: Config, run: int) -> dict[str, Any]:
    """The best geometry known now for a run's .nxs (see NexusTarget)."""
    if refined := config.geometry_for(run):
        try:
            g = _read_refined(refined)
            return {
                "distance": g.distance,
                "beam_centre": g.beam_centre,
                "source": f"refined {refined.name}",
            }
        except GeometryError as e:
            logger.debug("Run %d: not using refined geometry for the .nxs: %s", run, e)
    if (distance := config.nexus_distance_for(run)) is not None:
        return {"distance": distance, "source": "nexus.distance"}
    return {}


def nexus_target(config: Config, db: Database, run: int) -> NexusTarget:
    """Where the integrate job would make this run's .nxs. Needs only the
    run's files, not its sample or confirmation."""
    row = _run(db, run)
    if row is None:
        raise Unresolvable([f"run {run} has not been seen"])
    if row["ready_at"] is None:
        # Its h5 may still be being written
        raise Unresolvable(["data not ready"])
    problems: list[str] = []
    files = [
        f for f in _files(db, run) if config.detectors[f["detector"]].role == "process"
    ]
    target = _nexus_target(config, run, files, problems)
    if target is None:
        raise Unresolvable(problems)
    return target


def write_nexus(target: NexusTarget) -> None:
    """Make the .nxs here, as the integrate job would. Raises RuntimeError."""
    from . import rayonix2nxs

    argv = [str(target.raw), "-o", str(target.nxs), *target.args()]
    try:
        # rayonix2nxs writes under a temporary name and renames
        target.nxs.parent.mkdir(parents=True, exist_ok=True)
        rayonix2nxs.main(argv)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        raise RuntimeError(str(e) or type(e).__name__) from e


def _run_data(
    config: Config, db: Database, run: int, problems: list[str]
) -> RunData | None:
    """Resolve a run's data; appends to `problems` and returns None if it can't."""
    geometry = config.geometry_for(run)
    if config.geometry and geometry is None:
        problems.append("no geometry covers this run")
    mask = config.mask_for(run)
    if config.mask and mask is None:
        problems.append("no mask covers this run")

    files = [
        f for f in _files(db, run) if config.detectors[f["detector"]].role == "process"
    ]
    if not files:
        problems.append("no data files for a processing detector")
    if problems:
        return None

    images: list[str] = []
    nxs_file: str | None = None
    distance: float | None = None
    if _rayonix_files(config, files) and config.nexus.enabled:
        target = _nexus_target(config, run, files, problems)
        if target is None:
            return None
        nexus_distance = config.nexus_distance_for(run)
        if config.nexus.distance and nexus_distance is None:
            problems.append("no nexus distance covers this run")
            return None
        if geometry is None:
            # Given to dials.import; a refined reference geometry has its own
            distance = nexus_distance
        nxs_file = str(target.nxs)
        images = [nxs_file]
    else:
        images = sorted(f["path"] for f in files)

    hash_inputs: dict[str, Any] = {
        "geometry": file_identity(geometry),
        "mask": file_identity(mask),
        "files": sorted([f["path"], f["size"], int(f["mtime"])] for f in files),
        "nexus": nxs_file is not None,
    }
    if distance is not None:
        hash_inputs["distance"] = distance
    return RunData(
        context={
            "geometry": str(geometry) if geometry else None,
            "mask": str(mask) if mask else None,
            "images": images,
            "nxs_file": nxs_file,
            "distance": distance,
        },
        hash_inputs=hash_inputs,
    )


# Characterise


def plan_characterise(
    config: Config, db: Database, run: int, cells: bool | None = None
) -> Plan:
    """Screen a run and, with `cells`, decide between the candidate samples'
    cells. `cells` defaults to whether the run has no sample now; a job keeps
    the choice it was made with (`inputs["cells"]`), so a sample assigned
    while it waits doesn't change it, and its cell result is then ignored.

    Doesn't depend on the run's annotations otherwise, so it can run before
    anyone has said which sample it is."""
    problems: list[str] = []
    row = _run(db, run)
    if row is None:
        raise Unresolvable([f"run {run} has not been seen"])
    if row["ready_at"] is None:
        problems.append("data not ready")
    settings = config.characterise
    if cells is None:
        cells = not row.get("sample")
    candidates = config.characterise_candidates() if cells else []
    data = _run_data(config, db, run, problems)
    if problems:
        raise Unresolvable(problems)
    assert data is not None

    approach_name, approach = config.approach("characterise")
    context = {
        "run": run,
        "candidates": [sample_context(config, key) for key in candidates],
        **data.context,
        "max_images": settings.max_images,
        "index_without_cell": settings.index_without_cell,
        "quicken": config.quicken_command(),
        # Threads, when pal runs the job itself; else the batch allocation
        "nproc": (
            config.frontend.nproc
            if config.cluster_for("characterise") == "frontend"
            else None
        ),
        **_software_context(config),
    }
    hash_inputs: dict[str, Any] = {
        "candidates": [
            [c["key"], c["space_group"], c["unit_cell"]] for c in context["candidates"]
        ],
        "max_images": settings.max_images,
        "index_without_cell": settings.index_without_cell,
        **data.hash_inputs,
    }
    return Plan(
        "characterise",
        run_target(run),
        approach_name,
        approach,
        context,
        hash_inputs,
        inputs={"cells": cells},
    )


@dataclass
class Suggestion:
    """What a characterise result says about a run's sample."""

    sample: str | None  # the suggested sample, if there is a clear one
    verdict: str  # suggested | uncertain | mixed | none | no_hits
    summary: str
    # (sample, score), best first: the posterior probability from quicken,
    # or the indexed fraction of hits from DIALS
    rates: list[tuple[str, float]]


def suggest_sample(config: Config, stats: dict | None) -> Suggestion | None:
    """What a characterise job's stats say about its run's sample; None if
    it decided nothing. Callers ignore it for a run that has a sample."""
    if not stats:
        return None
    if "cells" in stats:
        return _suggest_from_cells(config, stats)
    if "candidates" not in stats:
        return None
    settings = config.characterise
    n_hits = stats.get("n_hits") or 0
    n_images = stats.get("n_images") or 0
    no_cell = stats.get("no_cell") or {}
    cell_note = ""
    if no_cell.get("median_cell"):
        cell = ", ".join(f"{x:g}" for x in no_cell["median_cell"])
        cell_note = f"; with no cell, {no_cell['n_indexed_images']} indexed, median reduced cell ({cell})"
    if not n_hits:
        return Suggestion(None, "no_hits", f"no hits in {n_images} images", [])
    rates = sorted(
        (
            (key, c["n_indexed_images"] / n_hits)
            for key, c in stats["candidates"].items()
        ),
        key=lambda kv: -kv[1],
    )
    rate_text = ", ".join(f"{k} {r:.0%}" for k, r in rates)
    summary = (
        f"{n_hits} hits in {n_images} images; indexed: {rate_text or 'no candidates'}"
    )
    if not rates or rates[0][1] < settings.min_indexed_fraction:
        return Suggestion(None, "none", summary + cell_note, rates)
    best_key, best = rates[0]
    if len(rates) > 1:
        second = rates[1][1]
        if (
            second >= settings.min_indexed_fraction
            and second >= settings.mixed_ratio * best
        ):
            return Suggestion(None, "mixed", summary + cell_note, rates)
    return Suggestion(best_key, "suggested", summary, rates)


def _suggest_from_cells(config: Config, stats: dict) -> Suggestion | None:
    """From quicken's cell decision (jobs.screen_stats)."""
    cells = stats.get("cells")
    if not cells:
        return None  # screened without candidates
    hits = stats.get("hits") or 0
    summary = f"{hits} hits in {stats.get('frames') or 0} frames; {cells['summary']}"
    rates = sorted(
        ((c["name"], c.get("posterior") or 0.0) for c in cells.get("candidates", [])),
        key=lambda kv: -kv[1],
    )
    status = cells["status"]
    best = cells.get("best")
    if status == "decisive" and best in config.samples:
        return Suggestion(best, "suggested", summary, rates)
    if status == "not_decisive":
        return Suggestion(None, "uncertain", summary, rates)
    if not hits or status == "no_spots":
        return Suggestion(None, "no_hits", summary, rates)
    return Suggestion(None, "none", summary, rates)


# Datasets and reduce


@dataclass
class DatasetStatus:
    name: str
    rule: DatasetRule
    members: list[int]
    complete: bool
    missing: dict[int, str]  # run -> why it is not complete
    integrate_jobs: dict[int, dict]
    # Handles (stage_target) of the missing runs' integrations that are stale,
    # so wait for a person to reprocess them
    stale: list[str] = field(default_factory=list)
    # Handles of the missing runs whose job with the current inputs failed:
    # nothing reruns those by itself, so a person retries them
    failed: list[str] = field(default_factory=list)


def _not_current(
    config: Config,
    db: Database,
    stage: str,
    run: int,
    approach: str,
    crystal: IntegrationCrystal | None = None,
) -> tuple[str, str | None]:
    """Why a member run has no result of a per-run stage for its current
    inputs, and its handle if that is because its result is stale (which
    waits for a person: the scheduler only runs a stage once by itself)."""
    jobs = [j for j in _jobs(db, stage, run_target(run)) if j["state"] != "cancelled"]
    if not jobs:
        return f"waiting for its first {stage} job", None
    why = (
        "inputs changed since its last result"
        if any(j["approach"] == approach for j in jobs)
        else f"no result with {approach} yet"
    )
    return (
        f"stale ({why}): waiting to be reprocessed from the Stale page",
        stage_target(config, stage, run, approach, crystal),
    )


def frozen_integrate(
    db: Database, run: int, approach: str | None = None
) -> dict | None:
    """A frozen run's integrate result (_newest_done)."""
    return _newest_done(db, "integrate", run, approach)


def _done_targets(db: Database, stage: str) -> set[str]:
    """Targets with a finished job in a stage: one query, not one per run
    (the scheduler asks for every dataset's members on each tick)."""
    return _once(("done_targets", id(db), stage), lambda: db.done_targets(stage))


def dataset_members(config: Config, db: Database, rule: DatasetRule) -> list[int]:
    """Confirmed runs that match, leaving out marked ones, except frozen runs
    with a finished integrate."""
    out = []
    done: set[str] | None = None
    for row in _runs(db):
        if row["confirmed_at"] is None:
            continue
        if row["bad"]:
            if row.get("mark") != FROZEN:
                continue
            if done is None:
                done = _done_targets(db, "integrate")
            if run_target(row["run"]) not in done:
                continue
        ann = {k: row.get(k) for k in ("sample", "chip", "tags")}
        if rule.matches(row["run"], ann):
            out.append(row["run"])
    return out


def xes_processed(config: Config, row: dict[str, Any]) -> bool:
    """Whether a run gets XES processing: it isn't marked, or its mark is one
    of xes.process_marks (non-diffracting runs still have spectra)."""
    return not row["bad"] or row.get("mark") in config.xes.process_marks


def xes_members(config: Config, db: Database, rule: DatasetRule) -> list[int]:
    """The runs a dataset's XES reduce is over: confirmed runs that match, as
    for dataset_members, and also matching runs marked with one of
    xes.process_marks, confirmed or not. Frozen runs with an XES result use
    it."""
    out = []
    done: set[str] | None = None
    for row in _runs(db):
        if row["bad"]:
            if row.get("mark") == FROZEN:
                if row["confirmed_at"] is None:
                    continue
                if done is None:
                    done = _done_targets(db, "xes")
                if run_target(row["run"]) not in done:
                    continue
            elif row.get("mark") not in config.xes.process_marks:
                continue
        elif row["confirmed_at"] is None:
            continue
        ann = {k: row.get(k) for k in ("sample", "chip", "tags")}
        if rule.matches(row["run"], ann):
            out.append(row["run"])
    return out


def _crystal_reason(space_group: str, cell: list[float], source: dict) -> str | None:
    symmetry = symmetry_reintegration_reason(
        source.get("space_group") or "", space_group
    )
    if list(source.get("unit_cell") or []) != cell:
        return (
            f"the indexing unit cell changes and {symmetry}"
            if symmetry
            else "the indexing unit cell changes"
        )
    return symmetry


def dataset_crystal_change(config: Config, key: str, rule: DatasetRule) -> str | None:
    """The override compared with this sample's default integration."""
    group, cell = rule.crystal(config.samples[key])
    if problems := check_symmetry(group, cell):
        raise Unresolvable(problems)
    return _crystal_reason(group, cell, sample_context(config, key))


def _job_sample(job: dict) -> dict:
    return ((job.get("inputs") or {}).get("context") or {}).get("sample") or {}


def dataset_integration(
    config: Config, db: Database, row: dict, rule: DatasetRule
) -> tuple[IntegrationCrystal | None, str | None]:
    """The alternate inputs a dataset needs for a run, and why it needs them.

    A current compatible integration can be shared. Check the producing
    job's crystal parameters and its hash with today's non-crystal inputs.
    """
    key = row.get("sample")
    if not rule.overrides_crystal or key not in config.samples:
        return None, None
    return _once(
        ("dataset_integration", id(config), id(db), row["run"], id(rule)),
        lambda: _dataset_integration(config, db, row["run"], key, rule),
    )


def _dataset_integration(
    config: Config, db: Database, run: int, key: str, rule: DatasetRule
) -> tuple[IntegrationCrystal | None, str | None]:
    approach = dataset_approach(config, rule, "integrate")
    group, cell = rule.crystal(config.samples[key])
    reason = dataset_crystal_change(config, key, rule)
    # Prefer the normal inputs when they are compatible and current. In
    # particular, adding an override to one dataset doesn't stale another.
    current = None
    if reason is None:
        try:
            standard = plan_integrate(config, db, run, approach)
            current = _job_for_hash(
                db, "integrate", standard.target, standard.input_hash
            )
        except Unresolvable:
            pass
        if current and current["state"] == "done":
            return None, None
    earlier_reason = None
    for job in reversed(_jobs(db, "integrate", run_target(run), states=("done",))):
        if job["approach"] != approach:
            continue
        if incompatible := _crystal_reason(group, cell, _job_sample(job)):
            earlier_reason = incompatible
            continue
        variant = job_crystal(job)
        try:
            plan = plan_integrate(config, db, run, approach, variant)
        except Unresolvable:
            continue
        if job["input_hash"] == plan.input_hash:
            return variant, None
    return ((group, tuple(cell)), reason) if reason else (None, earlier_reason)


def frozen_dataset_integration(
    config: Config, db: Database, row: dict, rule: DatasetRule
) -> tuple[dict | None, str | None]:
    """Use the preferred frozen result, or a compatible older one for an override."""
    run = row["run"]
    approach = dataset_approach(config, rule, "integrate")
    preferred = frozen_integrate(db, run, approach)
    sample = config.samples.get(row.get("sample") or "")
    if not (preferred and rule.overrides_crystal and sample):
        return preferred, None
    group, cell = rule.crystal(sample)
    why = _crystal_reason(group, cell, _job_sample(preferred))
    if not why:
        return preferred, None
    candidates = _jobs(db, "integrate", run_target(run), states=("done",))
    for job in sorted(candidates, key=lambda job: job["approach"] != approach):
        if _crystal_reason(group, cell, _job_sample(job)) is None:
            return job, None
    return None, why


def integration_demands(
    config: Config, db: Database, row: dict
) -> dict[str, list[str]]:
    """The integrate handles requested by the datasets that match a run."""
    demands: dict[str, list[str]] = {}
    for approach, names in run_demands(config, row, "integrate").items():
        for name in names:
            rule = config.datasets[name]
            try:
                crystal, _ = dataset_integration(config, db, row, rule)
            except Unresolvable:
                continue  # reported on the dataset and its editor
            handle = stage_target(config, "integrate", row["run"], approach, crystal)
            demands.setdefault(handle, []).append(name)
    return demands


def run_stage_targets(config: Config, db: Database, row: dict, stage: str) -> list[str]:
    run = row["run"]
    if stage == "integrate":
        demands = integration_demands(config, db, row)
        current = run_target(run)
        return (
            sorted(demands, key=lambda t: (t != current, t)) if demands else [current]
        )
    return [
        stage_target(config, stage, run, a) for a in run_approaches(config, row, stage)
    ]


def dataset_status(config: Config, db: Database, name: str) -> DatasetStatus:
    return _once(
        ("dataset_status", id(config), id(db), name),
        lambda: _dataset_status(config, db, name),
    )


def _dataset_status(config: Config, db: Database, name: str) -> DatasetStatus:
    rule = config.datasets[name]
    approach = dataset_approach(config, rule, "integrate")
    members = dataset_members(config, db, rule)
    missing: dict[int, str] = {}
    jobs: dict[int, dict] = {}
    stale: list[str] = []
    failed: list[str] = []
    rows = {r["run"]: r for r in _runs(db)}
    for run in members:
        row = rows[run]
        if row.get("mark") == FROZEN:
            job, why = frozen_dataset_integration(config, db, row, rule)
            if why:
                missing[run] = (
                    f"Frozen run needs reintegration because {why}. Unfreeze it to proceed."
                )
                continue
            assert job is not None  # frozen members have a finished job
            jobs[run] = job
            continue
        try:
            crystal, why = dataset_integration(config, db, row, rule)
            plan = plan_integrate(config, db, run, approach, crystal)
        except Unresolvable as e:
            missing[run] = str(e)
            continue
        job = _job_for_hash(db, "integrate", plan.target, plan.input_hash)
        if job is None:
            missing[run], handle = _not_current(
                config, db, "integrate", run, approach, crystal
            )
            if why:
                missing[run] = f"Reintegration required because {why}. {missing[run]}"
            if handle:
                stale.append(handle)
        elif job["state"] != "done":
            missing[run] = f"integrate {job['state']}"
            if job["state"] == "failed":
                failed.append(stage_target(config, "integrate", run, approach, crystal))
        else:
            jobs[run] = job
    complete = bool(members) and not missing
    return DatasetStatus(name, rule, members, complete, missing, jobs, stale, failed)


def plan_reduce(config: Config, db: Database, name: str, partial: bool = False) -> Plan:
    """`partial`: an early reduce of an incomplete dataset, over the member
    runs that have a current integrate so far (only a person asks for one).
    Its inputs differ from the complete dataset's, so once the dataset is
    complete the usual reduce still runs."""
    if not config.datasets[name].uses("reduce"):
        raise Unresolvable([f"{name} is an XES-only dataset"])
    status = dataset_status(config, db, name)
    if not status.members:
        raise Unresolvable(["no confirmed runs match this dataset"])
    members = status.members
    if not status.complete:
        if not partial:
            raise Unresolvable(
                [f"{len(status.missing)} of {len(status.members)} runs not complete"]
            )
        members = [r for r in status.members if r in status.integrate_jobs]
        if not members:
            raise Unresolvable(["no runs integrated yet"])
    rule = status.rule
    samples = {(_run(db, r) or {}).get("sample") for r in members}
    sample_key = rule.sample or (samples.pop() if len(samples) == 1 else None)
    if sample_key is None:
        raise Unresolvable(
            [f"runs have different samples: {sorted(map(str, samples))}"]
        )

    approach_name, approach = config.approach(
        "reduce", dataset_approach(config, rule, "reduce")
    )
    jobs = [status.integrate_jobs[r] for r in members]
    sample = sample_context(config, sample_key)
    sample["space_group"], sample["unit_cell"] = rule.crystal(
        config.samples[sample_key]
    )
    sample_config = config.samples[sample_key]
    reference = sample_config.pdb if sample_config.pdb_in_reduce else None
    override_context: dict[str, Any] = {}
    if reference is None and sample_config.pdb is not None:
        # The PDB is for downstream (dimple) only: keep it in the recorded
        # context, and leave it out of the script and the input hash.
        override_context["skip_symmetry_reference"] = True
        override_context["reference_note"] = (
            "the sample only uses its PDB for downstream"
        )
    if rule.space_group:
        override_context["space_group_override"] = rule.space_group
        if reference_path := reference:
            identity = file_identity(reference_path)
            group = _once(
                ("reference_symmetry", repr(identity)),
                lambda: reference_space_group(reference_path),
            )
            if find_space_group(group or sample_config.space_group) != find_space_group(
                rule.space_group
            ):
                # DIALS' intensity reference must have the same symmetry. Keep
                # the sample PDB in the recorded context for downstream fitting.
                reference = None
                override_context["skip_symmetry_reference"] = True
                override_context["reference_note"] = (
                    "its space group differs from the dataset's"
                )
    context = {
        "dataset": name,
        "members": members,
        "input_dirs": [j["workdir"] for j in jobs],
        "sample": sample,
        **override_context,
        "series_repeat": approach.series_repeat,
        "groups": approach.groups(),
        **_software_context(config),
    }
    hash_inputs: dict[str, Any] = {
        "integrate": sorted([j["id"], j["input_hash"]] for j in jobs),
        "reference": file_identity(reference),
        **override_context,
    }
    return Plan(
        "reduce",
        dataset_target(name),
        approach_name,
        approach,
        context,
        hash_inputs,
        inputs={
            "integrate_jobs": [j["id"] for j in jobs],
            **({"partial_of": len(status.members)} if not status.complete else {}),
        },
    )


def product_dir(approach: Approach, label: str) -> str:
    if label == "all":
        return "all"
    for group in approach.groups():
        if group["label"] == label:
            return group["dir"]
    raise KeyError(label)


# Downstream


def reduce_result(config: Config, db: Database, name: str) -> dict | None:
    """The reduce result that drives the dataset's downstream: its newest done
    reduce, the one the Datasets page shows, whether it is partial, complete,
    or out of date (the dataset has grown or changed since). Downstream runs
    on it, and again on the next one when a newer reduce finishes."""
    if not config.datasets[name].uses("reduce"):
        return None
    jobs = _jobs(db, "reduce", dataset_target(name), states=("done",), limit=1)
    return jobs[0] if jobs else None


def plan_downstream(config: Config, db: Database, dataset: str, label: str) -> Plan:
    reduce_job = reduce_result(config, db, dataset)
    if reduce_job is None:
        raise Unresolvable(["no reduce result yet"])
    product = next(
        (p for p in db.products(reduce_job["id"]) if p["label"] == label), None
    )
    if product is None:
        raise Unresolvable([f"reduce result has no product {label!r}"])
    sample = ((reduce_job["inputs"] or {}).get("context") or {}).get("sample") or {}
    configured_sample = config.samples.get(sample.get("key", ""))
    sequence = configured_sample.sequence if configured_sample else None
    if sequence:
        sample = {**sample, "sequence": sequence}
    approach_name, approach = config.approach("downstream")
    if approach.requires_pdb and not sample.get("pdb"):
        raise Unresolvable([f"sample {sample.get('key')!r} has no pdb"])
    context = {
        "dataset": dataset,
        "label": label,
        "mtz": product["path"],
        "sample": sample,
        **_software_context(config),
    }
    hash_inputs: dict[str, Any] = {
        "reduce": [reduce_job["id"], reduce_job["input_hash"]],
        "mtz": file_identity(product["path"]),
        "pdb": file_identity(sample.get("pdb")),
    }
    if sequence:
        hash_inputs["sequence"] = sequence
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
    """(dataset, label) for every product of a finished reduce result,
    partial or complete: these drive downstream."""
    out: list[tuple[str, str]] = []
    for name in config.datasets:
        job = reduce_result(config, db, name)
        if job:
            out.extend((name, p["label"]) for p in db.products(job["id"]))
    return out


# XES (Jungfrau): xes per run, xes_reduce per dataset


def jungfrau_files(config: Config, db: Database, run: int) -> list[dict]:
    return [
        f
        for f in _files(db, run)
        if (det := config.detectors.get(f["detector"])) and det.kind == "jungfrau"
    ]


def plan_xes(
    config: Config, db: Database, run: int, approach: str | None = None
) -> Plan:
    """A run's spectra from its Jungfrau file. Needs only that file and a
    calibration, so it doesn't wait for the run to be confirmed (or for its
    Rayonix file). `approach`: as for plan_integrate."""
    _check_approach(config, "xes", approach)
    row = _run(db, run)
    if row is None:
        raise Unresolvable([f"run {run} has not been seen"])
    problems: list[str] = []
    files = jungfrau_files(config, db, run)
    if not files:
        problems.append("no Jungfrau file")
    elif len(files) > 1:
        problems.append(
            f"{len(files)} Jungfrau files; xes reads one (multi-module runs "
            "aren't supported)"
        )
    elif files[0]["ready_at"] is None:
        problems.append("Jungfrau file not ready")
    calibration = config.xes_calibration_for(run)
    if calibration is None:
        problems.append("no xes calibration covers this run")
    if problems:
        raise Unresolvable(problems)
    assert calibration is not None
    approach_name, approach_def = config.approach("xes", approach)
    context = {
        "run": run,
        "files": [f["path"] for f in files],
        "calibration": str(calibration),
        "combine": False,
        "xes": config.xes_command(),
        "nproc": None,
    }
    version = xes_version(config)
    hash_inputs = {
        "calibration": file_identity(calibration),
        "files": sorted([f["path"], f["size"], int(f["mtime"])] for f in files),
        **_version_input(version),
    }
    return Plan(
        "xes",
        run_target(run),
        approach_name,
        approach_def,
        context,
        hash_inputs,
        inputs={"xes_version": version},
    )


# XES results made before pal tracked xes's version are taken to be from
# this one, which therefore isn't part of the input hash: tracking it changed
# no results. Any other version is, so bumping it makes them stale.
XES_UNTRACKED_VERSION = "0.1.0"


def xes_version(config: Config) -> str | None:
    """What the configured xes says its version is (binaries.program_version)."""
    command = config.xes_command()
    return _once(("xes_version", command), lambda: program_version(command))


def _version_input(version: str | None) -> dict[str, str]:
    number = version_number(version)
    if number is None or number == XES_UNTRACKED_VERSION:
        return {}
    return {"xes_version": number}


def recorded_xes_version(job: dict) -> str | None:
    """The xes version a job recorded: in its inputs, or (older jobs) the
    xes_version.txt it wrote."""
    version = (job.get("inputs") or {}).get("xes_version")
    if version:
        return version
    try:
        return (Path(job["workdir"]) / "xes_version.txt").read_text().strip() or None
    except OSError:
        return None


def made_with_xes(job: dict) -> str | None:
    """The xes version number a done job was made with (XES_UNTRACKED_VERSION
    when it didn't record one); None for a job that hasn't finished."""
    if job["state"] != "done":
        return None
    return version_number(recorded_xes_version(job)) or XES_UNTRACKED_VERSION


def older_xes(config: Config, job: dict) -> bool:
    """Whether a done job was made with another xes version number than the
    configured xes's. For a calibration this is only a flag for a person:
    calibrations are made on request and applied by hand, so never go stale."""
    made = made_with_xes(job)
    now = version_number(xes_version(config))
    return made is not None and now is not None and made != now


@dataclass
class XesDatasetStatus:
    name: str
    members: list[int]  # the dataset's runs that have Jungfrau data
    complete: bool
    missing: dict[int, str]
    jobs: dict[int, dict]
    sums: dict[int, Path]  # each run's saved detector sum, from its xes job
    stale: list[str] = field(default_factory=list)  # as DatasetStatus.stale
    failed: list[str] = field(default_factory=list)  # as DatasetStatus.failed


def xes_sum(job: dict) -> Path | None:
    """The detector sum an xes job saved (`spectra/run_<label>_sum.h5`),
    which xes_reduce combines instead of rereading the raw frames. xes
    builds from before it saved sums didn't write one."""

    def find() -> Path | None:
        sums = sorted((Path(job["workdir"]) / "spectra").glob("run_*_sum.h5"))
        return sums[0] if len(sums) == 1 else None

    return _once(("xes_sum", job["workdir"]), find)


def frozen_xes(db: Database, run: int, approach: str | None = None) -> dict | None:
    """A frozen run's xes result (_newest_done)."""
    return _newest_done(db, "xes", run, approach)


def xes_dataset_status(config: Config, db: Database, name: str) -> XesDatasetStatus:
    return _once(
        ("xes_dataset_status", id(config), id(db), name),
        lambda: _xes_dataset_status(config, db, name),
    )


def _xes_dataset_status(config: Config, db: Database, name: str) -> XesDatasetStatus:
    """Like dataset_status, for XES: the dataset's runs with a Jungfrau file
    (others have no XES to add), each needing a current xes result. A frozen
    run uses its newest finished one. That result has to include the saved
    detector sum (xes_sum)."""
    rule = config.datasets[name]
    approach = dataset_approach(config, rule, "xes")
    frozen = {r["run"] for r in _runs(db) if r.get("mark") == FROZEN}
    members: list[int] = []
    missing: dict[int, str] = {}
    jobs: dict[int, dict] = {}
    sums: dict[int, Path] = {}
    stale: list[str] = []
    failed: list[str] = []
    for run in xes_members(config, db, rule):
        if not jungfrau_files(config, db, run):
            continue
        members.append(run)
        job: dict | None
        if run in frozen:
            job = frozen_xes(db, run, approach)
            if job is None:
                missing[run] = "frozen with no XES result"
                continue
        else:
            try:
                plan = plan_xes(config, db, run, approach)
            except Unresolvable as e:
                missing[run] = str(e)
                continue
            job = _job_for_hash(db, "xes", plan.target, plan.input_hash)
            if job is None:
                missing[run], handle = _not_current(config, db, "xes", run, approach)
                if handle:
                    stale.append(handle)
                continue
            if job["state"] != "done":
                missing[run] = f"xes {job['state']}"
                if job["state"] == "failed":
                    failed.append(stage_target(config, "xes", run, approach))
                continue
        path = xes_sum(job)
        if path is None:
            missing[run] = (
                f"xes job {job['id']} saved no detector sum (an older xes): "
                "rerun xes for this run"
            )
            continue
        jobs[run] = job
        sums[run] = path
    complete = bool(members) and not missing
    return XesDatasetStatus(name, members, complete, missing, jobs, sums, stale, failed)


def plan_xes_reduce(
    config: Config, db: Database, name: str, partial: bool = False
) -> Plan:
    """A dataset's summed spectra, from the detector sums its runs' xes jobs
    saved (xes_sum; the same result as rereading their Jungfrau files, at a
    fraction of the reading). Sum detector images within a calibration, then
    combine the extracted spectra in energy space if there are several.
    `partial`: as for plan_reduce, over the runs with spectra so far."""
    if not config.datasets[name].uses("xes_reduce"):
        raise Unresolvable([f"{name} is a diffraction-only dataset"])
    status = xes_dataset_status(config, db, name)
    if not status.members:
        raise Unresolvable(["no confirmed runs with Jungfrau data match this dataset"])
    members = status.members
    if not status.complete:
        if not partial:
            raise Unresolvable(
                [
                    f"{len(status.missing)} of {len(status.members)} runs "
                    "have no XES result"
                ]
            )
        members = [r for r in status.members if r in status.jobs]
        if not members:
            raise Unresolvable(["no runs have XES results yet"])
    jobs = [status.jobs[r] for r in members]
    contexts = [(j.get("inputs") or {}).get("context") or {} for j in jobs]
    groups: dict[str, list[int]] = {}
    for run, context in zip(members, contexts, strict=True):
        calibration = context.get("calibration")
        if not calibration:
            raise Unresolvable([f"run {run} has no recorded XES calibration"])
        groups.setdefault(calibration, []).append(run)
    approach_name, approach = config.approach(
        "xes_reduce", dataset_approach(config, config.datasets[name], "xes_reduce")
    )
    context = {
        "dataset": name,
        "members": members,
        "files": [str(status.sums[r]) for r in members],
        "combine": True,
        "xes": config.xes_command(),
        "nproc": None,
    }
    version = xes_version(config)
    hash_inputs: dict[str, Any] = {
        "xes": sorted([j["id"], j["input_hash"]] for j in jobs),
        **_version_input(version),
    }
    if len(groups) == 1:
        (calibration,) = groups
        context["calibration"] = calibration
        hash_inputs["calibration"] = file_identity(calibration)
    else:
        if not config.xes.merge_calibrations:
            raise Unresolvable(
                [f"runs span {len(groups)} XES calibrations and merging is disabled"]
            )
        if approach.script != XES_PROCESS:
            raise Unresolvable(
                [
                    "mixed XES calibrations require an approach extending the built-in script"
                ]
            )
        context["pal_python"] = config.pal_python_command()
        context["calibration_groups"] = [
            {
                "calibration": calibration,
                "members": runs,
                "files": [str(status.sums[r]) for r in runs],
            }
            for calibration, runs in groups.items()
        ]
        hash_inputs["calibrations"] = [file_identity(path) for path in groups]
        hash_inputs["merge_script"] = _hash(XES_MIXED_REDUCE)
    return Plan(
        "xes_reduce",
        dataset_target(name),
        approach_name,
        approach,
        context,
        hash_inputs,
        inputs={
            "xes_version": version,
            "xes_jobs": [j["id"] for j in jobs],
            **({"partial_of": len(status.members)} if not status.complete else {}),
        },
    )


# XES calibration: a calibration made from a reference foil run, on request


XES_ELEMENT = re.compile(r"[A-Z][a-z]?")


def previous_xes_calibration(config: Config, run: int) -> Path | None:
    """The calibration a new one from `run` starts from (and is compared
    with): the one covering the run, else that of the nearest range before
    it, else that of the first range after it."""
    covering = config.xes_calibration_for(run)
    if covering is not None:
        return covering
    ranges = sorted(RangeMap(config.xes.calibration).items(), key=lambda i: i[0].start)
    before = [path for rng, path in ranges if rng.start <= run]
    if before:
        return before[-1]
    return ranges[0][1] if ranges else None


def calibrate_options(options: dict[str, Any] | None) -> dict[str, Any]:
    """An xes_calibrate job's options (recorded in its inputs as
    `calibrate`), with defaults: find the crystals again or not, and the
    foil's element for finding them."""
    options = options or {}
    return {
        "find_rois": bool(options.get("find_rois", False)),
        "element": options.get("element") or "Fe",
    }


def plan_xes_calibrate(
    config: Config, db: Database, run: int, options: dict[str, Any] | None = None
) -> Plan:
    """An XES calibration from a run's Jungfrau file (`options`:
    calibrate_options). Without find_rois, it recalibrates the crystals of
    the previous calibration (previous_xes_calibration), so needs one."""
    opts = calibrate_options(options)
    if not XES_ELEMENT.fullmatch(opts["element"]):
        raise Unresolvable([f"not an element symbol: {opts['element']!r}"])
    row = _run(db, run)
    if row is None:
        raise Unresolvable([f"run {run} has not been seen"])
    if not xes_processed(config, row):
        raise Unresolvable([f"run {run} is marked {row.get('mark') or 'bad'}"])
    problems: list[str] = []
    files = jungfrau_files(config, db, run)
    if not files:
        problems.append("no Jungfrau file")
    elif len(files) > 1:
        problems.append(f"{len(files)} Jungfrau files; xes reads one")
    elif files[0]["ready_at"] is None:
        problems.append("Jungfrau file not ready")
    previous = previous_xes_calibration(config, run)
    if previous is None and not opts["find_rois"]:
        problems.append("no previous calibration to start from: find the crystals")
    if problems:
        raise Unresolvable(problems)
    approach_name, approach_def = config.approach("xes_calibrate")
    context = {
        "run": run,
        "file": files[0]["path"],
        "previous": str(previous) if previous else None,
        "find_rois": opts["find_rois"],
        "element": opts["element"],
        "xes": config.xes_command(),
        "nproc": None,
    }
    hash_inputs = {
        "file": [files[0]["path"], files[0]["size"], int(files[0]["mtime"])],
        "previous": file_identity(previous),
        "find_rois": opts["find_rois"],
        **({"element": opts["element"]} if opts["find_rois"] else {}),
        # So a newer xes can calibrate the same run again
        **_version_input(version := xes_version(config)),
    }
    return Plan(
        "xes_calibrate",
        run_target(run),
        approach_name,
        approach_def,
        context,
        hash_inputs,
        inputs={"calibrate": opts, "xes_version": version},
    )


def plan_for_target(
    config: Config,
    db: Database,
    stage: str,
    target: str,
    cells: bool | None = None,
    partial: bool = False,
    approach: str | None = None,
    calibrate: dict[str, Any] | None = None,
) -> Plan:
    """`cells`: for characterise, see plan_characterise; `partial`: for
    reduce and xes_reduce, see plan_reduce; `approach`: for integrate and
    xes, the approach, overriding any in the target (stage_target);
    `calibrate`: for xes_calibrate, its options (calibrate_options)."""
    kind, name = parse_target(target)
    if stage == "xes_calibrate" and kind == "run":
        return plan_xes_calibrate(config, db, int(name), calibrate)
    if stage == "characterise" and kind == "run":
        return plan_characterise(config, db, int(name), cells)
    if stage in RUN_STAGES and kind == "run":
        run, named, crystal = split_stage_target(config, stage, target)
        if stage == "integrate":
            if crystal is not None:
                row = _run(db, run)
                if row is None or target not in integration_demands(config, db, row):
                    raise Unresolvable(
                        ["this integration is no longer needed by a dataset"]
                    )
            return plan_integrate(config, db, run, approach or named, crystal)
        return plan_xes(config, db, run, approach or named)
    if stage == "reduce" and kind == "dataset":
        if name not in config.datasets:
            raise Unresolvable([f"unknown dataset {name!r}"])
        return plan_reduce(config, db, name, partial)
    if stage == "xes_reduce" and kind == "dataset":
        if name not in config.datasets:
            raise Unresolvable([f"unknown dataset {name!r}"])
        return plan_xes_reduce(config, db, name, partial)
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
    """For a per-run stage (integrate, xes), `target` is a handle
    (stage_target), and the state is that of the run's processing with its
    approach: judged by its own latest job, so one approach's result doesn't
    make another's look stale."""
    latest_job: dict | None
    crystal = None
    if stage in RUN_STAGES:
        run, approach, crystal = split_stage_target(config, stage, target)
        jobs = _jobs(db, stage, run_target(run))
        own = [
            j for j in jobs if j["approach"] == approach and job_crystal(j) == crystal
        ]
        latest_job = (own or jobs)[0] if jobs else None
    else:
        latest = _jobs(db, stage, target, limit=1)
        latest_job = latest[0] if latest else None
    try:
        plan = plan_for_target(config, db, stage, target)
    except Unresolvable as e:
        return TargetState(stage, target, "unresolvable", str(e), latest_job)
    job = _job_for_hash(db, stage, plan.target, plan.input_hash)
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
    elif stage == "integrate" and crystal is not None:
        group, cell = crystal
        why = (
            _crystal_reason(group, list(cell), _job_sample(latest_job))
            or "inputs changed"
        )
    elif stage in ("xes", "xes_reduce", "xes_calibrate") and (
        before := version_number(recorded_xes_version(latest_job))
        or XES_UNTRACKED_VERSION
    ) != (now := version_number(plan.inputs.get("xes_version")) or before):
        why = f"xes version changed ({before} -> {now})"
    else:
        why = "inputs changed"
    return TargetState(stage, target, "stale", why, latest_job, plan)


def all_targets(config: Config, db: Database) -> dict[str, list[str]]:
    integrate = [
        target
        for r in _runs(db)
        if r["confirmed_at"] is not None and not r["bad"]
        for target in run_stage_targets(config, db, r, "integrate")
    ]
    reduce = [
        dataset_target(name)
        for name, rule in config.datasets.items()
        if rule.uses("reduce")
    ]
    xes_reduce = [
        dataset_target(name)
        for name, rule in config.datasets.items()
        if rule.uses("xes_reduce")
    ]
    downstream = [product_target(d, label) for d, label in current_products(config, db)]
    xes = [
        stage_target(config, "xes", r["run"], approach)
        for r in _runs(db)
        if xes_processed(config, r) and jungfrau_files(config, db, r["run"])
        for approach in run_approaches(config, r, "xes")
    ]
    # Characterise results are only advice for a person, so they never count
    # as stale and are never reprocessed in bulk.
    return {
        "characterise": [],
        "integrate": integrate,
        "reduce": reduce,
        "downstream": downstream,
        "xes": xes,
        "xes_reduce": xes_reduce if config.xes.enabled else [],
        # Calibrations are made on request, and never go stale
        "xes_calibrate": [],
    }


def stale_summary(config: Config, db: Database) -> dict[str, list[TargetState]]:
    """Every target that has a result, but not one for its current inputs."""
    out: dict[str, list[TargetState]] = {}
    for stage, targets in all_targets(config, db).items():
        states = [target_state(config, db, stage, t) for t in targets]
        out[stage] = [s for s in states if s.status == "stale"]
    return out
