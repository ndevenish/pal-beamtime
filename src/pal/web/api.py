"""The JSON API that the React frontend uses.

Every response has a pydantic model so the OpenAPI schema (and the TypeScript
types generated from it in `frontend/src/api/schema.d.ts`) describes it.
Handlers only read state and call the same database, scheduler and config
editor functions as the CLI; nothing here decides anything about processing.

Config edits are two requests: a `.../preview` endpoint builds the change and
returns a `Preview` (diff, effect on results, and the base hash it was built
against), and `/api/config/commit` writes it if the file hasn't changed since.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import re
import shutil
import tempfile
import time
from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import asdict
from html import escape as html_escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from .. import auto_annotate, notifications
from ..approaches import BUILTIN_APPROACHES
from ..auth import OPEN
from ..binaries import version_number
from ..config import FROZEN, HIDDEN, RUN_STAGES, STAGES, Config, DatasetRule
from ..config_edit import (
    DATASET_RULE_FIELDS,
    ConflictError,
    Edit,
    EditError,
    Impact,
    Proposal,
    add_ranges,
    approach_usage,
    check_retired_selections,
    delete_approach,
    delete_entry,
    load_doc,
    move_datasets,
    parse_cell,
    range_table,
    remove_ranges,
    retire_approach,
    sample_usage,
    set_approach,
    set_approach_note,
    set_current_approach,
    set_dataset,
    set_dataset_note,
    set_range_table,
    set_runs_locked,
    set_sample,
    set_watch,
    split_list,
    split_ranges,
)
from ..crystal import check_symmetry, space_group_label
from ..db import ACTIVE_STATES, Database
from ..fold import fold_groups
from ..geometry import GeometryError, read_refined
from ..images import (
    TRUSTED_MAX,
    ImageError,
    apply_mask,
    energy_kev,
    frame_count,
    indexed_frames,
    rayonix_file,
    read_frame,
    read_geometry,
)
from ..jobs import (
    LOG_FILE,
    LogFollower,
    interleaved_log,
    is_suspect,
    last_output,
    log_tail,
    parse_dimple_blobs,
    sub_logs,
)
from ..pipeline import (
    IntegrationCrystal,
    Suggestion,
    TargetState,
    Unresolvable,
    dataset_approach,
    dataset_crystal_change,
    dataset_integration,
    dataset_members,
    dataset_status,
    dataset_target,
    frozen_dataset_integration,
    integration_demands,
    job_stage_target,
    jungfrau_files,
    made_with_xes,
    memoized,
    older_xes,
    parse_target,
    path_name,
    plan_characterise,
    plan_for_target,
    plan_integrate,
    plan_xes,
    plan_xes_reduce,
    product_target,
    run_approaches,
    run_demands,
    run_stage_targets,
    run_target,
    split_stage_target,
    stage_target,
    suggest_sample,
    target_state,
    xes_dataset_status,
    xes_processed,
    xes_version,
)
from ..ranges import RangeMap, RunRange, compress_runs, expand, parse_run_list
from ..rename import check_rename, rename_dataset
from ..scheduler import QueueAction, Scheduler, active_xes_reduce, xes_reduce_now
from ..version import version as pal_version
from ..xes import (
    CALIBRATION_FILE,
    PREVIOUS_FILE,
    calibration_images,
    lost_crystals,
    match_previous,
    read_calibration,
    read_frames,
    read_lines,
    read_run_offsets,
    reference_lines,
    row_offset,
    row_shift,
    spectra_files,
)
from .auth import identity_of
from .sample_labels import sample_labels, suggestion_summary

if TYPE_CHECKING:
    from .app import Engine, Visits
    from .auth import AuthManager

DATASET_STAGE_LABELS = {
    "integrate": "Rayonix integrate",
    "reduce": "Rayonix reduce",
    "xes": "Jungfrau xes",
    "xes_reduce": "Jungfrau xes reduce",
}
JOB_STAGES = (
    "characterise",
    "integrate",
    "reduce",
    "downstream",
    "xes",
    "xes_reduce",
    "xes_calibrate",
)
STALE_STAGES = ("integrate", "reduce", "downstream", "xes", "xes_reduce")
# How often a streamed job log is checked for new output
LOG_POLL_SECONDS = 1.0


# Models


class Model(BaseModel):
    # Fields with defaults are always present in responses: say so in the schema
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class Row(Model):
    """Built from a database row: unknown columns are ignored."""

    model_config = ConfigDict(
        extra="ignore", json_schema_serialization_defaults_required=True
    )


class CondorUsage(Model):
    peak_memory_mib: float | None = None
    requested_memory_mib: float | None = None
    requested_cpus: float | None = None
    allocated_cpus: float | None = None
    user_cpu_seconds: float | None = None
    system_cpu_seconds: float | None = None
    wall_seconds: float | None = None
    disk_usage_kib: float | None = None
    starts: int | None = None
    started_at: float | None = None
    finished_at: float | None = None
    last_host: str | None = None
    exit_signal: int | None = None


class Job(Row):
    id: int
    stage: str
    target: str
    approach: str
    fingerprint: str
    input_hash: str
    workdir: str
    state: str
    backend: str | None = None
    backend_id: str | None = None
    queued_backend: str | None = None
    promoted_at: float | None = None
    queue_actions: list[QueueAction] = Field(default_factory=list)
    created_at: float
    submitted_at: float | None = None
    started_at: float | None = None
    finished_at: float | None = None
    exit_code: int | None = None
    message: str | None = None
    stats: dict[str, Any] | None = None
    condor_usage: CondorUsage | None = Field(
        default=None, description="Final resource usage saved from HTCondor history"
    )
    inputs: dict[str, Any] = {}
    requested_by: str | None = None
    cleared_at: float | None = None
    cleared_by: str | None = None
    held_at: float | None = Field(
        default=None, description="when a person held it (from the Jobs page)"
    )
    held_by: str | None = Field(
        default=None, description="who held it; while set it won't be submitted"
    )
    dropped_at: float | None = Field(
        default=None, description="when a person dropped it (XES calibrations)"
    )
    dropped_by: str | None = None
    last_output: float | None = Field(
        default=None,
        description="a running job's last log write, its job.log or a log in a subdirectory (else its start)",
    )
    suspect: bool = Field(
        default=False,
        description="running with no log output for over an hour: probably stuck",
    )
    demanded_by: list[str] = Field(
        default_factory=list,
        description="the datasets that want this job: for a reduce, its dataset; "
        "for an integrate or xes job, those that need its run with its approach "
        "now (none: no dataset matches the run, so it's the current approach)",
    )

    @model_validator(mode="before")
    @classmethod
    def _quiet(cls, data: Any) -> Any:
        # Only running jobs are looked at, so a list of done jobs costs no stats
        if isinstance(data, dict) and data.get("state") == "running":
            quiet = last_output(data)
            data = {
                **data,
                "last_output": quiet,
                "suspect": is_suspect(data, quiet, time.time()),
            }
        return data


class Notification(Model):
    id: str = Field(
        description="stable while it applies: the frontend keeps dismissals by it"
    )
    severity: notifications.Severity
    title: str
    text: str
    time: float = Field(description="when it happened, or since when it applies")
    job_id: int | None = None
    link: str | None = Field(default=None, description="a page of this UI to go to")
    link_label: str | None = None


class Run(Row):
    run: int
    first_seen: float | None = None
    ready_at: float | None = None
    n_frames: int | None = None
    confirmed_at: float | None = None
    confirmed_by: str | None = None
    bad: bool = False
    mark: str | None = Field(
        default=None, description="why it isn't processed, if marked (bad is then true)"
    )
    sample: str | None = None
    chip: str | None = None
    tags: list[str] = []
    notes: str | None = None


class ScreenSummary(Model):
    """A run's newest characterise job, and the hits it found: of every
    frame with quicken, else of the subset DIALS indexed."""

    job_id: int
    state: str
    frames: int | None
    hits: int | None
    hit_rate: float | None
    quicken_version: str | None


IntegrationStatus = Literal["done", "stale", "none", "active", "failed", "cancelled"]


class Integration(Model):
    """One of the integrations needed by a run's datasets."""

    approach: str
    label: str | None = None
    target: str = Field(description="its handle, `run:N` or `run:N@APPROACH`")
    status: IntegrationStatus = Field(
        description="stale: done, but not with its current inputs; none: no job "
        "with this approach (so stale, if the run has others)"
    )
    job: Job | None = Field(description="its newest job with this approach")
    latest_done: Job | None = Field(
        description="its newest finished job with this approach, whose stats "
        "the runs table shows"
    )


class RunSummary(Run):
    job: Job | None = None
    integrations: list[Integration] = Field(
        default=[],
        description="each approach the run is needed with; empty "
        "unless it is confirmed and not marked",
    )
    screen: ScreenSummary | None = None
    xes: Job | None = Field(default=None, description="the run's newest xes job")
    detectors: dict[str, int] = {}
    detectors_ready: dict[str, int] = Field(
        default={}, description="of `detectors`' files, how many are ready"
    )


class FileInfo(Row):
    path: str
    detector: str
    size: int
    last_change: float
    ready_at: float | None = None
    n_frames: int | None = None
    expected_frames: int | None = None
    check_error: str | None = None


class LogEntry(Row):
    at: float
    who: str | None = None
    field: str
    old: str | None = None
    new: str | None = None


class Rate(Model):
    sample: str
    fraction: float = Field(
        description="Score: the posterior probability (quicken), or the indexed "
        "fraction of hits (DIALS)"
    )


class SuggestionOut(Model):
    sample: str | None
    verdict: Literal["suggested", "uncertain", "mixed", "none", "no_hits"]
    summary: str
    rates: list[Rate]


class TargetStateOut(Model):
    stage: str
    target: str
    status: Literal["current", "stale", "running", "failed", "never", "unresolvable"]
    detail: str
    latest_job: Job | None


class SampleDisplay(Model):
    label: str
    space_group: str


class SampleRef(Model):
    key: str
    name: str
    space_group: str
    unit_cell: list[float]


class PlanSummary(Model):
    """What a run would be integrated with."""

    approach: str
    sample: SampleRef
    geometry: str | None
    mask: str | None
    n_images: int
    make_nxs: bool


class Status(Model):
    visit: str
    backend: str
    max_in_flight: int
    runs: int
    ready: int
    confirmed: int
    pending: int
    active_jobs: int
    last_scan: float | None
    last_tick: float | None
    watching: bool = Field(
        description="the data directories are scanned for new files (server.watch)"
    )
    runs_locked: bool = Field(
        description="the runs' metadata can't be changed (server.runs_locked)"
    )
    config_error: str | None
    loop_error: str | None
    warnings: list[str] = Field(
        description="problems that change nothing yet: the visits file's "
        "(not reloaded, needs a restart) and config sections it overrides"
    )
    now: float
    xes: bool = Field(description="XES (the Jungfrau) is enabled")
    xes_calibrations_older: int = Field(
        description="run ranges whose calibration was made with another xes "
        "version than the configured one"
    )


class Version(Model):
    version: str = Field(
        description="Opaque: changes whenever data the pages show may have changed"
    )
    build: str | None = Field(
        description="Id of the frontend build being served; a page built from a "
        "different one should reload itself"
    )
    build_version: str | None = Field(
        description="pal's version when the served frontend was built"
    )
    server_version: str = Field(description="pal's version running the server")
    last_scan: float | None
    last_tick: float | None
    now: float


class ApproachState(Model):
    """A run's processing with one of the approaches it is needed with."""

    approach: str
    label: str | None = None
    state: TargetStateOut
    demanded_by: list[str] = Field(
        default_factory=list,
        description="the datasets that need the run with this approach "
        "(none: no dataset matches, so it is the current approach)",
    )


class XesRun(Model):
    """A run's XES processing (its Jungfrau file)."""

    state: TargetStateOut = Field(
        description="its processing with the first of `approaches`' approaches"
    )
    approaches: list[ApproachState] = Field(
        description="each xes approach the run is needed with"
    )
    problems: list[str] = Field(description="why it can't be processed now")
    jobs: list[Job]
    latest_done: Job | None = Field(description="the newest finished one, plotted")
    calibrations: list[Job] = Field(description="XES calibrations made from this run")


class XesDataset(Model):
    """A dataset's summed XES (xes_reduce)."""

    state: TargetStateOut
    members: list[int] = Field(description="its runs that have Jungfrau data")
    complete: bool
    missing: dict[int, str]
    stale: list[str] = Field(
        description="handles of the missing runs' results that are stale: "
        "they wait for a person to reprocess them (POST /api/reprocess)"
    )
    failed: list[str] = Field(
        description="handles of the missing runs whose job with the current "
        "inputs failed: retry them with POST /api/resubmit"
    )
    jobs: list[Job]
    latest_done: Job | None
    reduce_running: int | None = Field(
        default=None,
        description="the id of an active xes_reduce job that already sums these "
        "runs (same inputs, or at least as many runs): reducing again would "
        "do nothing, so the buttons are left out",
    )
    reduce_now_blocked: str | None = Field(
        description="while incomplete, why XES reduce now would do nothing "
        "(null: it would queue a reduce over the runs with spectra so far, "
        "cancelling active ones over fewer)"
    )


class SpectrumOut(Model):
    name: str
    energy: list[float] = Field(description="eV")
    signal: list[float] = Field(description="photons, background subtracted")
    error: list[float]
    n_rois: list[int] = Field(description="crystals in each bin (merged only)")


class ReferenceLine(Model):
    label: str
    energy_ev: float
    wavelength_a: float


class XesLineOut(Model):
    tag: str = Field(description="e.g. FeKa")
    element: str
    emission: Literal["Ka", "Kb"]
    merged: SpectrumOut
    crystals: list[SpectrumOut] = Field(
        description="each analyser crystal's own spectrum, per pixel"
    )
    calibrations: list[SpectrumOut] = Field(
        default_factory=list,
        description="each calibration group's spectrum on the merged grid",
    )
    reference: list[ReferenceLine]


class XesRunOffset(Model):
    """One run's own y offset in a combine with --align-runs."""

    label: str = Field(description="as xes names the run, e.g. 0000283")
    run: int | None = Field(description="the run number, if the label is one")
    time: float | None = Field(
        description="when the run was first seen (Unix seconds), if pal knows it"
    )
    y_offset: int = Field(description="rows, relative to the calibration")
    signal: float = Field(description="photons in the scoring crystals at that offset")
    frames: int


class XesFile(Model):
    name: str
    size: int = Field(description="bytes")


class XesSpectra(Model):
    job_id: int
    stage: str
    target: str
    label: str | None
    stats: dict[str, Any]
    lines: list[XesLineOut]
    run_offsets: list[XesRunOffset] = Field(
        default_factory=list,
        description="xes_reduce with --align-runs: each run's y offset before the "
        "runs were added, in the order given; empty otherwise",
    )
    files: list[XesFile] = Field(
        default_factory=list,
        description="the CSVs that can be downloaded from /jobs/{id}/spectra/{name}",
    )


class XesFrameRun(Model):
    label: str = Field(description="as xes names the run, e.g. 0000283")
    run: int | None
    start: int = Field(description="index of its first frame in the record")
    frames: int


class XesFramePeak(Model):
    label: str
    run: int | None
    frame: int = Field(description="frame number within its run")
    index: int = Field(description="index in the record (the chart's x)")
    ratio: float = Field(description="its crystal-area intensity / its run's median")
    excluded: bool = Field(description="excluded by --reject-frames")


class XesFrames(Model):
    """An xes or xes_reduce job's per-frame intensity in the crystal areas,
    binned (each bin's median and maximum, so single-frame spikes show)."""

    job_id: int
    unit: Literal["photons", "keV"]
    frames: int
    bin: int = Field(description="frames per bin")
    runs: list[XesFrameRun]
    x: list[int] = Field(description="first frame index of each bin")
    ka_median: list[float]
    ka_max: list[float]
    kb_median: list[float]
    kb_max: list[float]
    excluded: list[int] = Field(description="record indices of excluded frames")
    peaks: list[XesFramePeak] = Field(
        description="frames ≥2× their run's median (and excluded ones), brightest first"
    )


# XES calibration


class XesCalibrationRoi(Model):
    name: str
    element: str
    emission: str = Field(description="Ka or Kb")
    y: list[int] = Field(description="rows [start, end)")
    x: list[int] = Field(description="columns [start, end), the dispersion direction")
    enabled: bool
    calibrated: bool
    reflection: str | None
    fwhm_ev: float | None
    method: str | None
    note: str | None
    previous: str | None = Field(
        description="the previous calibration's crystal this one is, if any"
    )
    shift_y: float | None = Field(
        description="rows moved since the previous one (only when found afresh)"
    )


class XesCalibrationRange(Model):
    range: str
    path: str
    exists: bool
    job_id: int | None = Field(description="the calibration job it was made by, if one")
    xes_version: str | None = Field(
        description="the xes version number its job was made with (None without a job)"
    )
    older_xes: bool = Field(
        description="made with another xes version than the current"
    )


class XesCalibrationJob(Model):
    job: Job
    run: int
    find_rois: bool
    element: str
    previous: str | None = Field(description="the calibration it started from")
    images: list[str] = Field(description="the diagnostic images written so far")
    rois: list[XesCalibrationRoi]
    offset_rows: int | None = Field(
        description="how far the crystals moved together since the previous "
        "calibration, when found afresh"
    )
    lost: list[str] = Field(
        description="crystals the previous calibration calibrated that this one doesn't"
    )
    applied: list[str] = Field(description="the run ranges that now use it")
    xes_version: str | None = Field(
        description="the xes version number it was made with, once done"
    )
    older_xes: bool = Field(
        description="made with another xes version than the current"
    )
    error: str | None = None


class XesFoilRun(Model):
    run: int
    tags: list[str]
    mark: str | None
    foil: bool = Field(
        description="tagged as a foil (else listed for its calibrations)"
    )
    excluded: str | None = Field(
        description="the mark that stops XES for it (pipeline.xes_processed): its "
        "calibrations can't be made again or used"
    )
    jobs: list[int] = Field(
        description="its calibrations that haven't been dropped, newest first"
    )
    apply_end: int | None = Field(
        description="where a calibration from it would stop by default: before the "
        "next calibration in use (None: from it on)"
    )


class XesCalibrations(Model):
    enabled: bool
    base_hash: str = Field(description="the config file's, for applying one")
    jobs: list[Job]
    table: list[XesCalibrationRange]
    last_run: int | None
    xes_version: str | None = Field(description="the configured xes's version number")
    made_with: dict[int, str] = Field(
        description="each done calibration job's xes version number, by job id"
    )
    foils: list[XesFoilRun] = Field(
        description="runs tagged as foils, and runs with calibrations, newest first"
    )


class CalibrateBody(Model):
    who: str = ""
    run: int
    find_rois: bool = False
    element: str = "Fe"
    force: bool = Field(
        default=False, description="make it again even if done with these inputs"
    )


class DropBody(Model):
    who: str = ""
    dropped: bool = True


class DropPreviewBody(Model):
    base_hash: str


class CalibrateOutcome(Model):
    job_id: int | None
    outcome: str


class NoteBody(Model):
    who: str = ""
    note: str = Field(description="empty removes it")


class WatchBody(Model):
    who: str = ""
    watch: bool


class RunsLockedBody(Model):
    who: str = ""
    locked: bool


class DatasetFavorites(Model):
    names: list[str]


class DatasetFavoritesUpdate(Model):
    who: str
    changes: dict[str, bool] = Field(default_factory=dict)
    imported: list[str] = Field(default_factory=list)


class ApproachNoteBody(NoteBody):
    stage: str
    name: str


class ApplyCalibrationBody(Model):
    base_hash: str
    start: int
    end: int | None = None


class ReplaceCalibrationsBody(Model):
    base_hash: str
    job_ids: list[int] = Field(min_length=1)


class ApplyGeometryBody(ApplyCalibrationBody):
    pass


class RunDataset(Model):
    name: str
    integrate: str | None = Field(
        description="the integrate approach it needs the run with; null for an "
        "XES-only dataset"
    )


class GeometryValues(Model):
    distance: float
    beam_centre_fast: float
    beam_centre_slow: float
    tilt_deg: float


class JobGeometry(Model):
    base_hash: str
    run: int
    current_path: str | None
    current: GeometryValues | None
    refined_path: str
    refined: GeometryValues


class RunDetail(Model):
    run: Run
    datasets: list[RunDataset] = Field(
        description="the datasets the run matches (whether or not it is "
        "confirmed or marked)"
    )
    integrate: TargetStateOut = Field(
        description="its integration with the first of `integrations`' approaches"
    )
    integrations: list[ApproachState] = Field(
        description="each integrate approach the run is needed with"
    )
    integrate_approaches: list[str]
    plan: PlanSummary | None
    context: dict[str, Any] | None
    problems: list[str]
    files: list[FileInfo]
    jobs: list[Job]
    characterise_enabled: bool
    characterise_jobs: list[Job]
    suggestion: SuggestionOut | None
    can_characterise: bool
    screen: ScreenSummary | None
    log: list[LogEntry]
    has_images: bool = Field(description="has a Rayonix file the viewer can show")
    xes: XesRun | None = Field(description="null unless XES applies to the run")


class CharacteriseInfo(Model):
    enabled: bool
    approach: str
    quicken: bool = Field(description="the approach runs quicken screen")
    max_images: int
    candidates: list[str]
    index_without_cell: bool


class ImageSeries(Model):
    run: int
    name: str
    path: str
    frame_count: int


class LatticeOut(Model):
    unit_cell: tuple[float, float, float, float, float, float]
    space_group: str | None


class IndexedFrameOut(Model):
    frame: int = Field(description="from 1, as the viewer numbers frames")
    lattices: list[LatticeOut]


class IndexedFrames(Model):
    run: int
    job_id: int | None = Field(
        description="the run's newest finished integrate job, which these are from"
    )
    frames: list[IndexedFrameOut]


class ImageMetadata(Model):
    """A frame's geometry, in the shape diffrant's `ImageMetadata` takes, plus
    where the distance and beam centre came from."""

    panel_distance_mm: float
    beam_center: tuple[float, float] = Field(description="fast, slow; pixels")
    pixel_size: float = Field(description="mm")
    panel_size_fast_slow: tuple[int, int]
    image_depth: Literal[16]
    trusted_range_max: int
    beam_energy_kev: float | None
    wavelength: float | None
    distance_source: str
    beam_center_source: str
    mask: str | None = Field(
        description="the run's assigned mask, whose pixels frames are served as masked"
    )


class RunGroupOut(Model):
    """Consecutive runs that look alike, as the Runs page folds them
    (fold.py)."""

    first: int
    last: int
    chip: str | None
    sample: str | None
    tags: list[str]


class PendingItem(Model):
    run: Run
    characterise_job: Job | None
    suggestion: SuggestionOut | None
    plan: PlanSummary | None
    problems: list[str]


class Pending(Model):
    items: list[PendingItem]
    groups: list[RunGroupOut] = Field(description="the run groups the items are in")
    arriving: list[int]
    characterise: CharacteriseInfo


# A reduce product's files the API serves, by name: where each is in the
# product directory, and for reports, the title to rewrite
DimpleFile = Literal["final.pdb", "final.mtz"]
DimplePreviewTheme = Literal["dark", "light"]


class DimpleBlob(Model):
    xyz: list[float] = Field(description="orthogonal coordinates, Å")
    score: float | None


class DimpleResult(Model):
    job_id: int
    target: str
    state: str
    blobs: list[DimpleBlob] = Field(
        description="find-blobs' unmodelled density, best first"
    )
    sequence: str | None
    files: list[DimpleFile] = Field(description="the DimpleFiles that exist")


ProductFile = Literal[
    "merged.mtz", "merged_full.mtz", "dials.merge.html", "dials.merge_full.html"
]
PRODUCT_FILES: dict[ProductFile, str] = {
    "merged.mtz": "DataFiles/merged.mtz",
    "merged_full.mtz": "DataFiles/merged_full.mtz",
    "dials.merge.html": "LogFiles/dials.merge.html",
    "dials.merge_full.html": "LogFiles/dials.merge_full.html",
}


class MergingRow(Model):
    d_max: float | None
    d_min: float | None
    n_obs: int | None
    n_uniq: int | None
    multiplicity: float | None
    completeness: float | None
    i_over_sigma_mean: float | None
    r_merge: float | None
    r_meas: float | None
    r_pim: float | None
    r_split: float | None
    cc_one_half: float | None
    cc_anom: float | None


class MergingSummary(Model):
    overall: MergingRow
    low: MergingRow = Field(description="the lowest-resolution bin")
    high: MergingRow = Field(description="the highest-resolution bin")


class ProductRow(Model):
    label: str
    path: str
    stats: dict[str, Any]
    downstream: TargetStateOut
    files: list[ProductFile] = Field(description="the PRODUCT_FILES that exist")
    merging: MergingSummary | None = Field(
        description="dials.merge's statistics: overall, lowest and highest bin"
    )


class DatasetOut(Model):
    name: str
    rule: dict[str, Any]
    members: list[int]
    n_images: int = Field(description="the member runs' total number of images")
    samples: list[str] = Field(description="the samples of the member runs")
    complete: bool
    missing: dict[int, str]
    stale: list[str] = Field(
        description="handles of the missing runs' results that are stale: "
        "they wait for a person to reprocess them (POST /api/reprocess)"
    )
    failed: list[str] = Field(
        description="handles of the missing runs whose job with the current "
        "inputs failed: retry them with POST /api/resubmit"
    )
    reduce: TargetStateOut
    reduce_jobs: list[Job]
    latest_done: Job | None
    products: list[ProductRow]
    xes: XesDataset | None = Field(description="null unless XES is set up")


class CurrentApproach(Model):
    stage: str
    current: str
    fingerprint: str


class Stale(Model):
    approaches: list[CurrentApproach]
    max_in_flight: int
    central_backend: bool = Field(
        description="max_in_flight is the server's, over all its visits "
        "(backend in visits.yaml)"
    )
    stages: dict[str, list[TargetStateOut]]
    groups: list[RunGroupOut] = Field(
        description="the run groups of the per-run stages' stale targets"
    )


class Outcome(Model):
    stage: str
    outcome: dict[str, str]


class Annotated(Model):
    runs: list[int]
    auto: bool = Field(
        default=False, description="new runs will get the annotation too (open range)"
    )


class Confirmed(Model):
    confirmed: list[int]
    refused: list[int]


class Applied(Model):
    applied: dict[str, list[int]]


# Requests


class WhoBody(Model):
    who: str = ""


class ReduceBody(WhoBody):
    stage: Literal["reduce", "xes_reduce"] = "reduce"


class ClearJobsBody(Model):
    ids: list[int]
    cleared: bool = True
    who: str = ""


class CancelJobsBody(Model):
    ids: list[int]
    who: str = ""


class HoldJobsBody(Model):
    ids: list[int]
    held: bool = True
    who: str = ""


class JobQueueBody(WhoBody):
    action: QueueAction


class Changed(Model):
    changed: int


class AnnotateBody(WhoBody):
    runs: str = Field(
        description="Run ranges, e.g. '2362-2387, 2400'. An open range, '2362-', "
        "is every run seen from 2362 on and each new one from 2362 on as it "
        "appears, until runs stop arriving (replacing any earlier such annotation)."
    )
    sample: str | None = None
    chip: str | None = None
    tags: list[str] | None = Field(
        default=None, description="Replaces the runs' tags (unless empty)"
    )
    add_tags: list[str] = Field(default=[], description="Added to each run's tags")
    remove_tags: list[str] = Field(
        default=[], description="Removed from each run's tags"
    )
    notes: str | None = None
    clear: list[Literal["sample", "chip", "tags", "notes"]] = []


class AutoAnnotationOut(Model):
    id: int
    from_run: int = Field(description="applies to new runs from this one on")
    sample: str | None
    chip: str | None
    notes: str | None
    clear: list[str] = Field(description="fields it clears")
    add_tags: list[str]
    remove_tags: list[str]
    created_at: float
    created_by: str | None
    runs: list[int] = Field(description="runs it has been applied to")
    ended_at: float | None
    ended_by: str | None
    end_reason: str | None = Field(description="expired, stopped or replaced")


class AutoExpiryOut(Model):
    last_arrival: float | None
    latest_gap: float | None = Field(description="s between the last two bursts")
    median_gap: float | None = Field(description="s, median over the recent bursts")
    period: float = Field(description="s without new runs before it stops")
    deadline: float


class AutoAnnotationStatus(Model):
    active: AutoAnnotationOut | None
    expiry: AutoExpiryOut | None = Field(description="for the active one")
    last: AutoAnnotationOut | None = Field(description="the newest, if not active")


class StopAutoAnnotationBody(WhoBody):
    at: int = Field(
        ge=1,
        description="close the rule's range at this run: it applies to the "
        "runs from the rule's start to this one, and new runs from this one on "
        "get nothing",
    )


class ConfirmBody(WhoBody):
    runs: list[int] = []
    range: str | None = None


class RunsBody(Model):
    runs: str


class MarkBody(RunsBody):
    mark: str | None = Field(
        description=("one of the config's run_marks, or frozen or hidden; null unmarks")
    )
    who: str = ""


class TargetsBody(WhoBody):
    stage: str
    targets: list[str] | None = None
    force: bool = Field(
        default=False,
        description="resubmit: also run again targets already done with these inputs",
    )
    runs: str | None = Field(
        default=None,
        description="resubmit: runs (`1-5,8`, `156-`) to add as run:N targets",
    )


# Config models


class ConfigEditOut(Row):
    id: int
    at: float
    who: str | None = None
    message: str | None = None
    diff: str | None = None


class ApproachSummary(Model):
    stage: str
    name: str
    fingerprint: str
    current: bool


class SampleSummary(Model):
    key: str
    name: str
    space_group: str
    unit_cell: list[float]
    pdb: str | None
    pdb_in_reduce: bool = True
    mtz: str | None
    pdb_code: str | None
    sequence: str | None


class DetectorOut(Model):
    name: str
    path: str
    exists: bool
    glob: str
    kind: str
    role: str


class Features(Model):
    backend: str
    max_in_flight: int
    watching: bool = Field(
        description="the data directories are scanned for new files (server.watch)"
    )
    runs_locked: bool = Field(
        description="the runs' metadata can't be changed (server.runs_locked)"
    )
    shared_max_in_flight: int | None = Field(
        description="the cap on backend jobs of all the visits served together "
        "(visits.yaml), if there is one"
    )
    frontend_max_in_flight: int
    shared_frontend_max_in_flight: int | None = Field(
        description="the cap on frontend jobs of all the visits served "
        "together (visits.yaml), if there is one"
    )
    central: list[str] = Field(
        description="the sections (backend, frontend) set by the server's "
        "visits file rather than this config"
    )
    dcserver_api: bool
    rabbitmq: bool
    hitfind_results: str | None
    nexus: str | None


class ConfigOverview(Model):
    source: str | None
    visit_root: str
    data_paths: list[str]
    detectors: list[DetectorOut]
    warnings: list[str]
    features: Features
    approaches: list[ApproachSummary]
    samples: list[SampleSummary]
    characterise: CharacteriseInfo
    edits: list[ConfigEditOut]
    run_marks: list[str]


class ChangeOut(Model):
    stage: str
    target: str
    before: str
    after: str
    detail: str


class ImpactOut(Model):
    empty: bool
    rerun: dict[str, list[ChangeOut]]
    restored: dict[str, list[ChangeOut]]
    blocked: list[ChangeOut]
    added: dict[str, list[str]]
    removed: dict[str, list[str]]
    pending_blocked: list[int]
    pending_unblocked: list[int]
    job_hours: dict[str, float]
    warnings_added: list[str]
    warnings_removed: list[str]


class ApproachDeletion(Model):
    stage: str
    name: str
    job_ids: list[int]


class Preview(Model):
    message: str
    base_hash: str
    new_text: str
    unchanged: bool
    diff: list[str]
    impact: ImpactOut
    renames: dict[str, str] = Field(
        default={},
        description="datasets this change renames (old: new), to send back "
        "with the commit so their results move with them",
    )
    notes: list[str] = Field(
        default=[], description="what else saving does, beyond the impact"
    )
    delete_outputs: list[str] = Field(
        default=[],
        description="job output directories removed by a confirmed deletion",
    )
    delete_approach: ApproachDeletion | None = None


class CommitBody(WhoBody):
    new_text: str
    base_hash: str
    message: str = ""
    renames: dict[str, str] = Field(
        default={}, description="the preview's renames: their results are moved"
    )
    delete_dataset: str | None = Field(
        default=None,
        description="dataset whose outputs are removed with this config deletion",
    )
    delete_outputs: list[str] = Field(
        default=[], description="output directories listed in the deletion preview"
    )
    delete_approach: ApproachDeletion | None = None


class Committed(Model):
    new_hash: str


class SampleUsage(Model):
    runs: list[int]
    datasets: list[str]


class SampleRow(SampleSummary):
    usage: SampleUsage
    problems: list[str]


class SamplesPage(Model):
    base_hash: str
    rows: list[SampleRow]


class SampleBody(Model):
    base_hash: str
    original: str | None = None
    key: str
    name: str = ""
    space_group: str = ""
    unit_cell: str = ""
    pdb: str = ""
    pdb_in_reduce: bool = True
    mtz: str = ""
    pdb_code: str = ""
    sequence: str = ""


class DeleteBody(Model):
    base_hash: str
    key: str


class RuleFields(Model):
    note: str = ""
    space_group: str | None = None
    unit_cell: str | None = None
    sample: str = ""
    chips: str = ""
    runs: str = ""
    tags: str = ""
    kind: Literal["both", "diffraction", "xes"] = "both"
    approaches: dict[str, str] = Field(
        default={},
        description="by stage; a stage left out (or empty) follows its current approach",
    )


class DatasetBody(RuleFields):
    primary: bool | None = None
    base_hash: str
    original: str | None = None
    name: str


class Match(Model):
    n: int
    n_confirmed: int
    runs: str
    unconfirmed: str


class MatchResult(Model):
    error: str | None = None
    reintegration: list[str] = []
    everything: bool = False
    match: Match | None = None


class DatasetRow(Model):
    name: str
    rule: dict[str, Any]
    match: Match


class KnownValues(Model):
    chips: list[str]
    tags: list[str]


class StageChoice(Model):
    stage: str
    label: str
    current: str
    available: list[str]


class DatasetsPage(Model):
    base_hash: str
    rows: list[DatasetRow]
    known: KnownValues
    stages: list[StageChoice] = Field(
        description="the stages a dataset can choose an approach for: XES ones only while xes is enabled"
    )


RangeKind = Literal["geometry", "mask", "distance", "xes_calibration"]


class RangeRow(Model):
    range: str
    path: str = Field(description="The file, or the distance in mm for distance")
    exists: bool = Field(description="The file exists (always true for distance)")
    covered: int


class RangesPage(Model):
    base_hash: str
    kind: RangeKind
    rows: list[RangeRow]
    uncovered: str
    n_uncovered: int
    last_run: int | None


class RangesBody(Model):
    base_hash: str
    rows: list[tuple[str, str]]
    added: list[tuple[str, str]] = Field(
        default=[],
        description="New rows, each cutting back the rows it overlaps",
    )


class ApproachUsage(Model):
    current: bool
    datasets: list[str]
    extends: list[str]
    jobs: int


class ApproachRow(Model):
    name: str
    retired: bool
    note: str | None
    fingerprint: str
    extends: str | None
    script: str | None
    series_repeat: int | None
    group_labels: list[str] | None
    requires_pdb: bool
    params_yaml: str
    # What the approach's own entry in the file sets, over those of the one it
    # extends (all of params_yaml if it extends none)
    own_params_yaml: str
    in_file: bool
    builtin: bool
    own_script: bool
    usage: ApproachUsage


class StageApproachesOut(Model):
    stage: str
    current: str
    items: list[ApproachRow]


class ApproachesPage(Model):
    base_hash: str
    stages: list[StageApproachesOut]


class CurrentApproachBody(Model):
    base_hash: str
    stage: str
    name: str


class ApproachBody(Model):
    base_hash: str
    stage: str
    original: str | None = None
    name: str
    note: str | None = Field(
        default=None, description="Omit to keep an existing approach's note"
    )
    extends: str | None = Field(
        default=None, description="Omit to keep an existing approach's base"
    )
    params: str = ""
    series_repeat: str = ""
    group_labels: str = ""
    make_current: bool = False


class MoveDatasetsBody(Model):
    base_hash: str
    stage: str
    name: str = Field(description="the approach the datasets now use")
    to: str | None = Field(
        description="the approach they should use; null: follow the current one"
    )


class DeleteApproachBody(Model):
    base_hash: str
    stage: str
    name: str


class RetireApproachBody(CurrentApproachBody):
    retired: bool


class RawConfig(Model):
    source: str | None
    text: str
    base_hash: str


class RawBody(Model):
    base_hash: str
    text: str
    message: str = ""


# Conversions


def _job(row: dict | None) -> Job | None:
    return Job.model_validate(row) if row else None


def _jobs_out(
    cfg: Any, db: Database, rows: list[dict], *, scheduler: Scheduler | None = None
) -> list[Job]:
    """Jobs with the datasets that want each and, on Jobs, their queue controls."""
    runs: dict[int, dict | None] = {}
    demands: dict[tuple[int, str], dict[str, list[str]]] = {}

    def wanted(job: dict) -> list[str]:
        stage, target = job["stage"], job["target"]
        if stage in ("reduce", "xes_reduce"):
            return [target.removeprefix("dataset:")]
        if stage == "downstream":
            return [target.removeprefix("product:").rpartition("/")[0]]
        if stage not in ("integrate", "xes") or not target.startswith("run:"):
            return []
        run = int(target.partition(":")[2])
        if run not in runs:
            runs[run] = db.run(run)
        row = runs[run]
        if row is None:
            return []
        if (run, stage) not in demands:
            demands[run, stage] = (
                integration_demands(cfg, db, row)
                if stage == "integrate"
                else run_demands(cfg, row, stage)
            )
        handle = job_stage_target(cfg, job) if stage == "integrate" else job["approach"]
        return demands[run, stage].get(handle, [])

    return [
        Job.model_validate(
            {
                **j,
                "demanded_by": wanted(j),
                "queue_actions": scheduler.queue_actions(j) if scheduler else [],
                "queued_backend": (
                    scheduler.queued_backend(j).name
                    if scheduler and j["state"] == "queued"
                    else None
                ),
            }
        )
        for j in rows
    ]


def _screen(job: dict | None) -> ScreenSummary | None:
    if job is None:
        return None
    stats = job.get("stats") or {}
    frames = stats.get("frames", stats.get("n_images"))
    hits = stats.get("hits", stats.get("n_hits"))
    return ScreenSummary(
        job_id=job["id"],
        state=job["state"],
        frames=frames,
        hits=hits,
        hit_rate=hits / frames if frames and hits is not None else None,
        quicken_version=stats.get("quicken_version"),
    )


def _suggestion(
    s: Suggestion | None, stats: dict | None, labels: dict[str, str]
) -> SuggestionOut | None:
    if s is None:
        return None
    return SuggestionOut.model_validate(
        {
            "sample": s.sample,
            "verdict": s.verdict,
            "summary": suggestion_summary(
                s.summary, s.rates, (stats or {}).get("cells"), labels
            ),
            "rates": [{"sample": k, "fraction": f} for k, f in s.rates],
        }
    )


def _state(s: TargetState) -> TargetStateOut:
    return TargetStateOut.model_validate(
        {
            "stage": s.stage,
            "target": s.target,
            "status": s.status,
            "detail": s.detail,
            "latest_job": s.latest_job,
        }
    )


def _xes_run(cfg: Any, db: Database, run: int) -> XesRun | None:
    jobs = db.jobs(stage="xes", target=f"run:{run}")
    if not jobs and not (cfg.xes.enabled and jungfrau_files(cfg, db, run)):
        return None
    row = db.run(run) or {"run": run}
    states = [
        (a, target_state(cfg, db, "xes", stage_target(cfg, "xes", run, a)))
        for a in run_approaches(cfg, row, "xes")
    ]
    try:
        plan_xes(cfg, db, run, states[0][0])
        problems: list[str] = []
    except Unresolvable as e:
        problems = e.problems
    wanted = run_demands(cfg, row, "xes")
    return XesRun(
        state=_state(states[0][1]),
        approaches=[
            ApproachState(approach=a, state=_state(s), demanded_by=wanted.get(a, []))
            for a, s in states
        ],
        problems=problems,
        jobs=_jobs_out(cfg, db, jobs),
        latest_done=_job(next((j for j in jobs if j["state"] == "done"), None)),
        calibrations=[
            Job.model_validate(j)
            for j in db.jobs(stage="xes_calibrate", target=f"run:{run}")
        ],
    )


def _xes_dataset(cfg: Any, db: Database, name: str) -> XesDataset | None:
    target = dataset_target(name)
    jobs = db.jobs(stage="xes_reduce", target=target)
    if not jobs and not cfg.xes.enabled:
        return None
    if not cfg.datasets[name].uses("xes_reduce"):
        return None
    status = xes_dataset_status(cfg, db, name)
    blocked = None
    if not status.complete:
        try:
            blocked, _ = xes_reduce_now(
                db, plan_xes_reduce(cfg, db, name, partial=True)
            )
        except Unresolvable as e:
            blocked = str(e)
    running = None
    try:
        active = active_xes_reduce(
            db, plan_xes_reduce(cfg, db, name, partial=not status.complete)
        )
        running = active["id"] if active else None
    except Unresolvable:
        pass
    return XesDataset(
        state=_state(target_state(cfg, db, "xes_reduce", target)),
        members=status.members,
        complete=status.complete,
        missing=status.missing,
        stale=status.stale,
        failed=status.failed,
        jobs=[Job.model_validate(j) for j in jobs[:5]],
        latest_done=_job(next((j for j in jobs if j["state"] == "done"), None)),
        reduce_running=running,
        reduce_now_blocked=blocked,
    )


def _plan_summary(plan: Any, root: str) -> PlanSummary:
    ctx = plan.context
    sample = ctx["sample"]

    def short(path: Any) -> str | None:
        return str(path).removeprefix(root + "/") if path else None

    return PlanSummary(
        approach=plan.approach_name,
        sample=SampleRef(
            key=sample["key"],
            name=sample["name"],
            space_group=sample["space_group"],
            unit_cell=list(sample["unit_cell"]),
        ),
        geometry=short(ctx.get("geometry")),
        mask=short(ctx.get("mask")),
        n_images=len(ctx.get("images") or []),
        make_nxs=bool(ctx.get("nxs_file")),
    )


def _impact(impact: Impact) -> ImpactOut:
    def changes(items: list) -> list[ChangeOut]:
        return [
            ChangeOut(
                stage=c.stage,
                target=c.target,
                before=c.before,
                after=c.after,
                detail=c.detail,
            )
            for c in items
        ]

    hours = {}
    for stage in impact.rerun:
        h = impact.job_hours(stage)
        if h:
            hours[stage] = h
    return ImpactOut(
        empty=impact.empty,
        rerun={k: changes(v) for k, v in impact.rerun.items()},
        restored={k: changes(v) for k, v in impact.restored.items()},
        blocked=changes(impact.blocked),
        added=impact.added,
        removed=impact.removed,
        pending_blocked=impact.pending_blocked,
        pending_unblocked=impact.pending_unblocked,
        job_hours=hours,
        warnings_added=impact.warnings_added,
        warnings_removed=impact.warnings_removed,
    )


def _preview(proposal: Proposal) -> Preview:
    return Preview(
        message=proposal.message,
        base_hash=proposal.base_hash,
        new_text=proposal.new_text,
        unchanged=proposal.unchanged,
        diff=proposal.diff(),
        impact=_impact(proposal.impact),
    )


def _renamed_preview(
    preview: Preview, old: str, new: str, moving: dict[str, int]
) -> Preview:
    """A dataset rename's preview: its results move to the new name, so the
    old and new names' targets aren't lost or new, as the bare comparison
    of the two configs has them."""
    names = (f"dataset:{old}", f"dataset:{new}")
    prefixes = (f"product:{old}/", f"product:{new}/")

    def ours(target: str) -> bool:
        return target in names or target.startswith(prefixes)

    impact = preview.impact
    for table in (impact.added, impact.removed):
        for stage in table:
            table[stage] = [t for t in table[stage] if not ours(t)]
    for changes in (impact.rerun, impact.restored):
        for stage in changes:
            changes[stage] = [c for c in changes[stage] if not ours(c.target)]
    impact.empty = not (
        any(impact.added.values())
        or any(impact.removed.values())
        or any(impact.rerun.values())
        or any(impact.restored.values())
        or impact.blocked
        or impact.pending_blocked
        or impact.pending_unblocked
        or impact.warnings_added
        or impact.warnings_removed
    )
    labels = {"reduce": "reduce", "xes_reduce": "XES reduce", "downstream": "dimple"}
    counts = [f"{n} {labels[stage]}" for stage, n in moving.items() if n]
    preview.notes.append(
        f"{old}'s jobs move to the new name ({', '.join(counts)}). Those that "
        "are current stay current, so nothing is redone for the rename."
        if counts
        else f"{old} has no jobs yet, so nothing moves."
    )
    preview.renames = {old: new}
    return preview


def _usage_text(usage: dict[str, list]) -> str:
    parts = []
    if usage["runs"]:
        parts.append(f"runs {compress_runs(usage['runs'])}")
    if usage["datasets"]:
        parts.append(f"datasets {', '.join(usage['datasets'])}")
    return "; ".join(parts)


_REPORT_TITLE = re.compile(r"DIALS merge report", re.IGNORECASE)


def retitle_report(html: str, title: str) -> str:
    """A dials.merge report with its heading, and its <title> (added if it
    has none), naming the dataset."""
    escaped = html_escape(title)
    html = _REPORT_TITLE.sub(lambda _: escaped, html)
    if not re.search(r"<title>", html, re.IGNORECASE):
        html = re.sub(
            r"<head[^>]*>",
            lambda m: f"{m.group(0)}\n<title>{escaped}</title>",
            html,
            count=1,
            flags=re.IGNORECASE,
        )
    return html


def _invalid(problems: str | list[str]) -> HTTPException:
    """A 400 whose detail is always a list of messages."""
    return HTTPException(400, [problems] if isinstance(problems, str) else problems)


def _ranges(text: str, db: Database) -> list[int]:
    """Runs in `text`; an open range ("156-") is the runs seen from its start on."""
    try:
        return expand(text, (r["run"] for r in db.runs()))
    except ValueError as e:
        raise _invalid(f"Runs: {e}") from e


CalibrationImage = Literal["rois", "calibration", "spectra", "previous"]
_CALIBRATION_COPY = re.compile(r"xes_\d+_job(?P<job>\d+)\.toml$")


def calibration_copy(cfg: Any, job: dict) -> Path:
    """Where an applied calibration job's xes.toml is copied to, so the
    config doesn't point into a workdir (which a rerun moves aside)."""
    run = int(job["target"].partition(":")[2])
    return cfg.visit.proc_path() / "calibration" / f"xes_{run:07d}_job{job['id']}.toml"


def _calibration_job_id(path: Path | str) -> int | None:
    m = _CALIBRATION_COPY.search(str(path))
    return int(m["job"]) if m else None


def is_foil(tags: Iterable[str] | None) -> bool:
    """Whether a run's tags mark it as a reference foil (as isFoil in the
    frontend)."""
    return any(t.lower() == "foil" for t in tags or ())


def _foil_runs(cfg: Any, db: Database, jobs: list[dict]) -> list[XesFoilRun]:
    by_run: dict[int, list[int]] = {}
    for job in jobs:  # newest first
        if job.get("dropped_at") is None:
            by_run.setdefault(int(job["target"].partition(":")[2]), []).append(
                job["id"]
            )
    starts = sorted(rng.start for rng, _ in RangeMap(cfg.xes.calibration).items())
    out = []
    for row in reversed(db.runs()):
        foil = is_foil(row.get("tags"))
        if not foil and row["run"] not in by_run:
            continue
        next_start = bisect_right(starts, row["run"])
        out.append(
            XesFoilRun(
                run=row["run"],
                tags=row.get("tags") or [],
                mark=row.get("mark"),
                foil=foil,
                excluded=(
                    None if xes_processed(cfg, row) else (row.get("mark") or "bad")
                ),
                jobs=by_run.get(row["run"], []),
                apply_end=starts[next_start] - 1 if next_start < len(starts) else None,
            )
        )
    return out


def _calibration_table(cfg: Any, db: Database) -> list[XesCalibrationRange]:
    """The xes.calibration table, with the xes version each was made with."""
    out = []
    for rng, path in RangeMap(cfg.xes.calibration).items():
        job_id = _calibration_job_id(path)
        job = db.job(job_id) if job_id is not None else None
        out.append(
            XesCalibrationRange(
                range=str(rng),
                path=str(path),
                exists=Path(path).is_file(),
                job_id=job_id,
                xes_version=made_with_xes(job) if job else None,
                older_xes=older_xes(cfg, job) if job else False,
            )
        )
    return out


def _calibration_job(cfg: Any, db: Database, job: dict) -> XesCalibrationJob:
    workdir = Path(job["workdir"])
    inputs = job.get("inputs") or {}
    context = inputs.get("context") or {}
    opts = inputs.get("calibrate") or {}
    error = None
    rois: list[XesCalibrationRoi] = []
    lost: list[str] = []
    offset: int | None = None
    toml = workdir / CALIBRATION_FILE
    if toml.is_file():
        try:
            found = read_calibration(toml)
            prev_file = workdir / PREVIOUS_FILE
            previous = read_calibration(prev_file) if prev_file.is_file() else []
            # Refitted crystals are the previous ones, where they were: only
            # crystals found afresh say anything about drift
            if opts.get("find_rois") and previous:
                offset = row_offset(found, previous)
            matches = match_previous(found, previous, offset or 0)
            for roi, before in zip(found, matches, strict=True):
                rois.append(
                    XesCalibrationRoi(
                        name=roi.name,
                        element=roi.element,
                        emission=roi.emission,
                        y=list(roi.y),
                        x=list(roi.x),
                        enabled=roi.enabled,
                        calibrated=roi.calibrated,
                        reflection=roi.reflection,
                        fwhm_ev=roi.fwhm_ev,
                        method=roi.method,
                        note=roi.note,
                        previous=before.name if before else None,
                        shift_y=(
                            row_shift(roi, before)
                            if before and opts.get("find_rois")
                            else None
                        ),
                    )
                )
            lost = lost_crystals(found, previous, matches)
        except ValueError as e:
            error = str(e)
    copy = calibration_copy(cfg, job)
    applied = [
        str(rng)
        for rng, path in RangeMap(cfg.xes.calibration).items()
        if Path(path) == copy
    ]
    return XesCalibrationJob(
        job=Job.model_validate(job),
        run=int(job["target"].partition(":")[2]),
        find_rois=bool(opts.get("find_rois")),
        element=opts.get("element") or "Fe",
        previous=context.get("previous"),
        images=list(calibration_images(workdir)),
        rois=rois,
        offset_rows=offset,
        lost=lost,
        applied=applied,
        xes_version=made_with_xes(job),
        older_xes=older_xes(cfg, job),
        error=error,
    )


def _stale_groups(db: Database, found: dict[str, list]) -> list[RunGroupOut]:
    """The fold groups (as on the Runs page) that per-run stale targets are
    in, so the Stale page can tick a group at once."""
    return run_groups(
        db,
        {
            int(parse_target(s.target)[1].partition("@")[0])
            for stage in RUN_STAGES
            for s in found.get(stage, [])
        },
    )


def _unlocked(engine: Engine) -> None:
    """Refuse a change to the runs' metadata while they are locked."""
    if engine.config.server.runs_locked:
        raise HTTPException(
            409, ["The runs are locked: unlock them in Settings to change them"]
        )


def _save_note(engine: Engine, edit: Edit, message: str, who: str) -> Committed:
    """A note, saved straight to the config (backed up and logged like any
    edit): a note changes nothing about processing, so there is nothing
    to preview."""
    with engine.lock:
        try:
            proposal = engine.editor.propose(edit, None, message, current=engine.config)
            new_hash = engine.editor.commit(
                proposal.new_text,
                proposal.base_hash,
                who,
                proposal.message,
            )
        except EditError as e:
            raise _invalid(e.problems) from e
        except ConflictError as e:
            raise HTTPException(409, [str(e)]) from e
        engine.maybe_reload(force=True)
    engine.invalidate()
    return Committed(new_hash=new_hash)


def _dataset_jobs(db: Database, name: str) -> list[dict]:
    return [
        job
        for stage in ("reduce", "xes_reduce", "downstream")
        for job in db.jobs(stage=stage)
        if (
            job["target"] == f"dataset:{name}"
            if stage != "downstream"
            else job["target"].startswith(f"product:{name}/")
        )
    ]


def _job_output_dirs(engine: Engine, jobs: list[dict]) -> list[tuple[str, Path]]:
    proc = engine.config.visit.proc_path().resolve()
    found: dict[Path, str] = {}
    for job in jobs:
        path = Path(job["workdir"])
        # Do not allow a stale/corrupt job row to remove anything outside proc.
        if path.is_symlink():
            raise HTTPException(409, f"Refusing to delete symlinked workdir {path}")
        resolved = path.resolve()
        if resolved == proc or not resolved.is_relative_to(proc):
            raise HTTPException(409, f"Job output is outside proc/: {path}")
        if path.exists():
            found[resolved] = job["stage"]
    return sorted(
        ((stage, path) for path, stage in found.items()),
        key=lambda item: (item[0], str(item[1])),
    )


def run_groups(
    db: Database, runs: set[int], *, members_only: bool = False
) -> list[RunGroupOut]:
    """Fold the selected runs, optionally including their neighbours."""
    if not runs:
        return []
    rows = {r["run"]: r for r in db.runs() if not members_only or r["run"] in runs}
    groups = fold_groups(rows.values(), db.detector_counts())
    members: dict[int, list[int]] = {}
    for run, group in groups.items():
        members.setdefault(group, []).append(run)
    out = []
    for group in sorted({groups[r] for r in runs if r in groups}):
        first = rows[group]
        out.append(
            RunGroupOut(
                first=group,
                last=max(members[group]),
                chip=first.get("chip"),
                sample=first.get("sample"),
                tags=first.get("tags") or [],
            )
        )
    return out


class VisitSummary(Model):
    name: str
    default: bool = Field(description="the unprefixed /api and old links go here")
    start: str | None
    end: str | None
    watching: bool
    runs_locked: bool
    runs: int
    pending: int
    queued_jobs: int
    active_jobs: int = Field(description="submitted, running or held")
    last_activity: float | None = Field(
        description="when a run last arrived or a job last changed"
    )
    config_error: str | None
    loop_error: str | None


class UnavailableVisit(Model):
    config: str
    error: str


class VisitsOut(Model):
    visits: list[VisitSummary]
    unavailable: list[UnavailableVisit] = Field(
        description="visits whose config couldn't be loaded when the server "
        "started (a restart retries them)"
    )
    max_in_flight: int | None = Field(
        description="the cap on backend jobs of all the visits together"
    )
    active_jobs: int = Field(description="backend jobs active in all visits")
    frontend_max_in_flight: int | None = Field(
        description="the cap on frontend jobs of all the visits together"
    )
    active_frontend_jobs: int = Field(description="frontend jobs active in all visits")
    central: list[str] = Field(
        description="the sections (backend, frontend) the visits file sets "
        "for every visit"
    )
    now: float


def _visit_summary(engine: Engine, default: bool) -> VisitSummary:
    runs = engine.db.runs()
    counts = engine.db.job_state_counts()
    return VisitSummary(
        name=engine.name,
        default=default,
        start=engine.config.visit.start,
        end=engine.config.visit.end,
        watching=engine.config.server.watch,
        runs_locked=engine.config.server.runs_locked,
        runs=len(runs),
        pending=sum(
            1 for r in runs if r["ready_at"] and not r["confirmed_at"] and not r["bad"]
        ),
        queued_jobs=counts.get("queued", 0),
        active_jobs=sum(counts.get(s, 0) for s in ACTIVE_STATES if s != "queued"),
        last_activity=engine.db.last_activity(),
        config_error=engine.config_error,
        loop_error=engine.loop_error,
    )


def build_visits_router(visits: Visits, auth: AuthManager | None = None) -> APIRouter:
    """The server's own API, over all the visits it serves. With `auth`, each
    user sees only the visits they can view."""
    api = APIRouter(prefix="/api")

    @api.get("/visits")
    def list_visits(request: Request) -> VisitsOut:
        identity = identity_of(request) or OPEN
        access = auth.access() if auth else None
        shown = [e for e in visits if access is None or access.role(identity, e.name)]
        admin = access is None or access.is_admin(identity)
        return VisitsOut(
            visits=[_visit_summary(e, e.name == visits.default) for e in shown],
            unavailable=[
                UnavailableVisit(config=str(path), error=error)
                for path, error in visits.unavailable
                if admin
            ],
            max_in_flight=visits.shared.limit if visits.shared else None,
            active_jobs=sum(e.scheduler.active_on_backend() for e in visits),
            frontend_max_in_flight=(
                visits.central.shared_frontend.limit
                if visits.central and visits.central.shared_frontend
                else None
            ),
            active_frontend_jobs=sum(e.scheduler.active_on_frontend() for e in visits),
            central=sorted(visits.default_engine.central_sections()),
            now=time.time(),
        )

    return api


def build_router(engine: Engine) -> APIRouter:
    api = APIRouter(prefix="/api")

    def who(request: Request, given: str = "") -> str:
        """Who a change is recorded as made by: the logged-in user, else (no
        login, or the shared password) the name typed in the header."""
        identity = identity_of(request)
        if identity is not None and identity.who:
            return identity.who
        return given.strip() or request.headers.get("x-user") or "ui"

    # Status and runs

    @api.get("/status")
    def status() -> Status:
        runs = engine.db.runs()
        return Status(
            visit=engine.config.visit.name,
            backend=getattr(
                engine.scheduler.backend, "name", engine.config.backend.kind
            ),
            max_in_flight=engine.config.backend.max_in_flight,
            runs=len(runs),
            ready=sum(1 for r in runs if r["ready_at"]),
            confirmed=sum(1 for r in runs if r["confirmed_at"]),
            pending=sum(
                1
                for r in runs
                if r["ready_at"] and not r["confirmed_at"] and not r["bad"]
            ),
            active_jobs=engine.db.count_active(),
            last_scan=engine.last_scan,
            last_tick=engine.last_tick,
            watching=engine.config.server.watch,
            runs_locked=engine.config.server.runs_locked,
            xes=engine.config.xes.enabled,
            xes_calibrations_older=(
                sum(t.older_xes for t in _calibration_table(engine.config, engine.db))
                if engine.config.xes.enabled
                else 0
            ),
            config_error=engine.config_error,
            loop_error=engine.loop_error,
            warnings=engine.banners(),
            now=time.time(),
        )

    @api.get("/version")
    def version() -> Version:
        """Cheap to poll: the frontend refetches its data when `version` changes.

        Covers server restarts, the database (every real write bumps a counter), the config file
        (including hand edits, which only reach the server by reload) and the
        server's error banners. Scan and tick times change on every pass, so
        they are returned alongside rather than folded in.
        """
        errors = "|".join(
            [engine.config_error or "", engine.loop_error or "", *engine.banners()]
        )
        parts = [
            f"{engine.started:.0f}",
            str(engine.db.version()),
            repr(engine.config_mtime),
            hashlib.sha1(errors.encode()).hexdigest()[:8],
        ]
        build, build_version = engine.frontend_build()
        return Version(
            version="-".join(parts),
            build=build,
            build_version=build_version,
            server_version=pal_version(),
            last_scan=engine.last_scan,
            last_tick=engine.last_tick,
            now=time.time(),
        )

    def integration_label(
        approach: str, crystal: IntegrationCrystal | None
    ) -> str | None:
        if crystal is None:
            return None
        group, cell = crystal
        return f"{approach} ({group}, {', '.join(str(v) for v in cell)})"

    def run_integrations() -> dict[int, list[Integration]]:
        """Each confirmed, unmarked run's integrations, from the cached
        stale list (Engine.stale) and every run's newest job per approach."""
        cfg = engine.config
        stale = {s.target for s in engine.stale().get("integrate", [])}
        newest = {
            job_stage_target(cfg, j): j
            for j in engine.db.latest_jobs_by_approach("integrate")
        }
        done = {
            job_stage_target(cfg, j): j
            for j in engine.db.latest_jobs_by_approach("integrate", ("done",))
        }
        out: dict[int, list[Integration]] = {}
        for row in engine.db.runs():
            if row["confirmed_at"] is None or row["bad"]:
                continue
            items = []
            for target in run_stage_targets(cfg, engine.db, row, "integrate"):
                _, approach, crystal = split_stage_target(cfg, "integrate", target)
                job = newest.get(target)
                status: IntegrationStatus
                if target in stale:
                    status = "stale"
                elif job is None:
                    status = "none"
                elif job["state"] in ACTIVE_STATES:
                    status = "active"
                elif job["state"] == "done":
                    status = "done"
                elif job["state"] == "cancelled":
                    status = "cancelled"
                else:
                    status = "failed"
                items.append(
                    Integration(
                        approach=approach,
                        label=integration_label(approach, crystal),
                        target=target,
                        status=status,
                        job=_job(job),
                        latest_done=_job(done.get(target)),
                    )
                )
            out[row["run"]] = items
        return out

    def has_annotations(row: dict[str, Any]) -> bool:
        return any(row.get(field) for field in ("sample", "chip", "tags", "notes"))

    @api.get("/runs")
    def runs(include_hidden: bool = False) -> list[RunSummary]:
        """Observed and annotated runs, highest run number first. Runs marked
        hidden are left out unless `include_hidden`."""
        latest = engine.db.latest_jobs("integrate")
        screened = engine.db.latest_jobs("characterise")
        xes_jobs = engine.db.latest_jobs("xes")
        counts = engine.db.detector_counts()
        ready = engine.db.detector_counts(ready=True)
        integrations = run_integrations()
        run_rows = engine.db.runs()
        hidden = {r["run"] for r in run_rows if r.get("mark") == HIDDEN}
        rows = {
            run: row
            for run, row in engine.db.annotations().items()
            if has_annotations(row) and (include_hidden or run not in hidden)
        }
        rows.update(
            (row["run"], row)
            for row in run_rows
            if include_hidden or row["run"] not in hidden
        )
        return [
            RunSummary.model_validate(
                {
                    **row,
                    "tags": row.get("tags") or [],
                    "job": latest.get(f"run:{row['run']}"),
                    "integrations": integrations.get(row["run"], []),
                    "screen": _screen(screened.get(f"run:{row['run']}")),
                    "xes": xes_jobs.get(f"run:{row['run']}"),
                    "detectors": counts.get(row["run"], {}),
                    "detectors_ready": ready.get(row["run"], {}),
                }
            )
            for _, row in sorted(rows.items(), reverse=True)
        ]

    @api.get("/runs/{run}")
    def run_detail(run: int) -> RunDetail:
        row = engine.db.run(run)
        if row is None:
            row = engine.db.annotation(run)
            if not has_annotations(row):
                raise HTTPException(404, f"Run {run} not seen")
        cfg = engine.config
        states = [
            target_state(cfg, engine.db, "integrate", target)
            for target in run_stage_targets(cfg, engine.db, row, "integrate")
        ]
        state = states[0]
        try:
            plan = plan_for_target(cfg, engine.db, "integrate", state.target)
            problems: list[str] = []
        except Unresolvable as e:
            plan, problems = None, e.problems
        char_jobs = engine.db.jobs(stage="characterise", target=f"run:{run}")
        latest_char = char_jobs[0] if char_jobs else None
        char_stats = (
            latest_char["stats"]
            if latest_char and latest_char["state"] == "done" and not row.get("sample")
            else None
        )
        try:
            plan_characterise(cfg, engine.db, run)
            can_characterise = True
        except Unresolvable:
            can_characterise = False
        ann = {k: row.get(k) for k in ("sample", "chip", "tags")}
        wanted = integration_demands(cfg, engine.db, row)
        return RunDetail(
            run=Run.model_validate({**row, "tags": row.get("tags") or []}),
            datasets=[
                RunDataset(
                    name=name,
                    integrate=dataset_approach(cfg, rule, "integrate")
                    if rule.uses("integrate")
                    else None,
                )
                for name, rule in cfg.datasets.items()
                if rule.matches(run, ann)
            ],
            integrate=_state(state),
            integrations=[
                ApproachState(
                    approach=approach,
                    label=integration_label(approach, crystal),
                    state=_state(s),
                    demanded_by=wanted.get(s.target, []),
                )
                for s in states
                for _, approach, crystal in [
                    split_stage_target(cfg, "integrate", s.target)
                ]
            ],
            plan=_plan_summary(plan, str(cfg.visit.root)) if plan else None,
            integrate_approaches=cfg.approaches["integrate"].selectable(),
            context=plan.context if plan else None,
            problems=problems,
            files=[FileInfo.model_validate(f) for f in engine.db.files(run)],
            jobs=_jobs_out(
                cfg, engine.db, engine.db.jobs(stage="integrate", target=f"run:{run}")
            ),
            characterise_enabled=cfg.characterise.enabled,
            characterise_jobs=[Job.model_validate(j) for j in char_jobs],
            suggestion=_suggestion(
                suggest_sample(cfg, char_stats),
                char_stats,
                sample_labels(cfg.samples),
            ),
            can_characterise=can_characterise,
            screen=_screen(latest_char),
            log=[LogEntry.model_validate(e) for e in engine.db.annotation_log(run)],
            has_images=any(
                (det := cfg.detectors.get(f["detector"])) and det.kind == "rayonix"
                for f in engine.db.files(run)
            ),
            xes=_xes_run(cfg, engine.db, run),
        )

    # Raw images, for the viewer

    def image_file(run: int) -> Path:
        try:
            return rayonix_file(engine.config, engine.db, run)
        except ImageError as e:
            raise HTTPException(e.status, str(e)) from e

    @api.get("/runs/{run}/images")
    def image_series(run: int) -> ImageSeries:
        path = image_file(run)
        try:
            count = frame_count(path)
        except ImageError as e:
            raise HTTPException(e.status, str(e)) from e
        return ImageSeries(run=run, name=path.name, path=str(path), frame_count=count)

    @api.get("/runs/{run}/images/indexed")
    def image_indexed(run: int) -> IndexedFrames:
        """The frames the run's newest finished integrate job indexed."""
        if engine.db.run(run) is None:
            raise HTTPException(404, f"Run {run} not seen")
        try:
            job, frames = indexed_frames(engine.db, run)
        except ImageError as e:
            raise HTTPException(e.status, str(e)) from e
        return IndexedFrames(
            run=run,
            job_id=job["id"] if job else None,
            frames=[
                IndexedFrameOut(
                    frame=f.frame,
                    lattices=[
                        LatticeOut(unit_cell=lat.unit_cell, space_group=lat.space_group)
                        for lat in f.lattices
                    ],
                )
                for f in frames
            ],
        )

    @api.get("/runs/{run}/images/{frame}/metadata")
    def image_metadata(run: int, frame: int) -> ImageMetadata:
        """Frames are numbered from 1."""
        path = image_file(run)
        try:
            g = read_geometry(engine.config, engine.db, run, path, frame)
        except ImageError as e:
            raise HTTPException(e.status, str(e)) from e
        return ImageMetadata(
            panel_distance_mm=g.distance,
            beam_center=g.beam_centre,
            pixel_size=g.pixel_size[0],
            panel_size_fast_slow=(g.shape[1], g.shape[0]),
            image_depth=16,
            trusted_range_max=TRUSTED_MAX,
            beam_energy_kev=energy_kev(g.wavelength),
            wavelength=g.wavelength,
            distance_source=g.distance_source,
            beam_center_source=g.beam_centre_source,
            mask=str(m) if (m := engine.config.mask_for(run)) else None,
        )

    @api.get(
        "/runs/{run}/images/{frame}",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    def image_frame(run: int, frame: int, request: Request) -> Response:
        """One frame as raw little-endian u16, row-major, gzipped if the client
        accepts it (a 1440x1440 frame: 4.1 MB, ~1.3 MB gzipped)."""
        path = image_file(run)
        try:
            pixels = read_frame(path, frame)
            # Above the trusted range, so diffrant shows them as masked
            apply_mask(engine.config, run, pixels)
        except ImageError as e:
            raise HTTPException(e.status, str(e)) from e
        body = pixels.tobytes()
        headers = {"Cache-Control": "private, max-age=60", "Vary": "Accept-Encoding"}
        if "gzip" in request.headers.get("accept-encoding", ""):
            # Level 1: most of the gain at a tenth of the time of the default
            body = gzip.compress(body, compresslevel=1, mtime=0)
            headers["Content-Encoding"] = "gzip"
        return Response(body, media_type="application/octet-stream", headers=headers)

    @api.post("/annotate")
    def annotate(body: AnnotateBody, request: Request) -> Annotated:
        """Set annotation fields on runs. Empty fields are left unchanged."""
        _unlocked(engine)
        try:
            open_from = [r.start for r in parse_run_list(body.runs) if r.end is None]
            seen = (r["run"] for r in engine.db.runs())
            run_list = expand(body.runs, seen, allow_empty=bool(open_from))
        except ValueError as e:
            raise _invalid(f"Runs: {e}") from e
        if not run_list and not open_from:
            raise _invalid("Runs: none given")
        changes: dict[str, Any] = {}
        for field in ("sample", "chip", "notes"):
            value = (getattr(body, field) or "").strip()
            if value:
                changes[field] = value
        tags = [t.strip() for t in body.tags or [] if t.strip()]
        if tags:
            changes["tags"] = tags
        for field in body.clear:
            changes[field] = [] if field == "tags" else None
        add_tags = {t.strip() for t in body.add_tags if t.strip()}
        remove_tags = {t.strip() for t in body.remove_tags if t.strip()}
        if add_tags & remove_tags:
            raise _invalid(
                f"Both adding and removing tags: {', '.join(sorted(add_tags & remove_tags))}"
            )
        if not changes and not add_tags and not remove_tags:
            raise _invalid("Nothing to change")
        if changes.get("sample") and changes["sample"] not in engine.config.samples:
            raise _invalid(f"Unknown sample {changes['sample']!r}")
        by = who(request, body.who)
        engine.db.annotate(
            run_list, changes, who=by, add_tags=add_tags, remove_tags=remove_tags
        )
        if open_from:
            spec = {
                "from_run": min(open_from),
                "changes": changes,
                "add_tags": sorted(add_tags),
                "remove_tags": sorted(remove_tags),
            }
            active = engine.db.auto_annotation()
            if active is not None:
                spec = auto_annotate.combine(active["spec"], spec)
            engine.db.start_auto_annotation(spec, by, time.time())
        engine.invalidate()
        return Annotated(runs=run_list, auto=bool(open_from))

    def _auto_out(rule: dict | None) -> AutoAnnotationOut | None:
        if rule is None:
            return None
        spec = rule["spec"]
        changes = spec.get("changes", {})
        return AutoAnnotationOut(
            id=rule["id"],
            from_run=spec.get("from_run", 0),
            sample=changes.get("sample"),
            chip=changes.get("chip"),
            notes=changes.get("notes"),
            clear=[k for k, v in changes.items() if v is None or v == []],
            add_tags=spec.get("add_tags", []),
            remove_tags=spec.get("remove_tags", []),
            created_at=rule["created_at"],
            created_by=rule["created_by"],
            runs=rule["runs"],
            ended_at=rule["ended_at"],
            ended_by=rule["ended_by"],
            end_reason=rule["end_reason"],
        )

    @api.get("/auto-annotation")
    def auto_annotation() -> AutoAnnotationStatus:
        """The annotations being applied to new runs, and when they will stop."""
        active = engine.db.auto_annotation()
        if active is None:
            return AutoAnnotationStatus(
                active=None,
                expiry=None,
                last=_auto_out(engine.db.last_auto_annotation()),
            )
        e = auto_annotate.rule_expiry(engine.db, active)
        return AutoAnnotationStatus(
            active=_auto_out(active),
            expiry=AutoExpiryOut(
                last_arrival=e.last_arrival,
                latest_gap=e.latest_gap,
                median_gap=e.median_gap,
                period=e.period,
                deadline=e.deadline,
            ),
            last=None,
        )

    @api.post("/auto-annotation/stop")
    def stop_auto_annotation(body: WhoBody, request: Request) -> AutoAnnotationStatus:
        engine.db.end_auto_annotation(time.time(), who(request, body.who), "stopped")
        engine.invalidate()
        return auto_annotation()

    @api.post("/auto-annotation/stop-at")
    def stop_auto_annotation_at(
        body: StopAutoAnnotationBody, request: Request
    ) -> AutoAnnotationStatus:
        """Stop at `at`: apply the rule to the runs from its start to `at`,
        then drop it, so its range is closed at `at` instead of open-ended."""
        _unlocked(engine)
        active = engine.db.auto_annotation()
        if active is None:
            raise HTTPException(409, ["No auto-annotation to stop"])
        from_run = active["spec"].get("from_run", 0)
        if body.at < from_run:
            raise _invalid(f"Stop at: {body.at} is before the rule's start, {from_run}")
        spec = active["spec"]
        engine.db.annotate(
            _ranges(f"{from_run}-{body.at}", engine.db),
            spec.get("changes", {}),
            who=who(request, body.who),
            add_tags=spec.get("add_tags", []),
            remove_tags=spec.get("remove_tags", []),
        )
        engine.db.end_auto_annotation(time.time(), who(request, body.who), "stopped")
        engine.invalidate()
        return auto_annotation()

    @api.post("/unconfirm")
    def unconfirm(body: RunsBody) -> Annotated:
        _unlocked(engine)
        run_list = _ranges(body.runs, engine.db)
        engine.db.unconfirm(run_list)
        return Annotated(runs=run_list)

    @api.post("/mark")
    def mark(body: MarkBody, request: Request) -> Annotated:
        """Mark runs as not for processing, with a reason, or unmark them."""
        _unlocked(engine)
        run_list = _ranges(body.runs, engine.db)
        if body.mark is not None and body.mark not in engine.config.marks:
            raise _invalid(
                f"Unknown mark {body.mark!r}: one of {', '.join(engine.config.marks)}"
            )
        engine.db.set_mark(run_list, body.mark, who(request, body.who))
        engine.invalidate()
        return Annotated(runs=run_list)

    # Pending confirmation

    def pending_items() -> list[PendingItem]:
        cfg = engine.config
        characterised = engine.db.latest_jobs("characterise")
        labels = sample_labels(cfg.samples)
        items = []
        for row in engine.db.runs():
            if row["ready_at"] is None or row["confirmed_at"] is not None or row["bad"]:
                continue
            char_job = characterised.get(f"run:{row['run']}")
            stats = (
                char_job["stats"]
                if char_job and char_job["state"] == "done" and not row.get("sample")
                else None
            )
            suggestion = suggest_sample(cfg, stats)
            try:
                plan = plan_integrate(cfg, engine.db, row["run"])
                summary, problems = _plan_summary(plan, str(cfg.visit.root)), []
            except Unresolvable as e:
                summary, problems = None, e.problems
            items.append(
                PendingItem(
                    run=Run.model_validate({**row, "tags": row.get("tags") or []}),
                    characterise_job=_job(char_job),
                    suggestion=_suggestion(suggestion, stats, labels),
                    plan=summary,
                    problems=problems,
                )
            )
        return items

    def characterise_info() -> CharacteriseInfo:
        cfg = engine.config
        approach_name, approach = cfg.approach("characterise")
        return CharacteriseInfo(
            enabled=cfg.characterise.enabled,
            approach=approach_name,
            quicken="{{ quicken }}" in (approach.script or ""),
            max_images=cfg.characterise.max_images,
            candidates=cfg.characterise_candidates(),
            index_without_cell=cfg.characterise.index_without_cell,
        )

    @api.get("/pending")
    def pending() -> Pending:
        items = pending_items()
        return Pending(
            items=items,
            groups=run_groups(engine.db, {i.run.run for i in items}),
            # A hidden run isn't in the list either, while it is still arriving
            arriving=[
                r["run"]
                for r in engine.db.runs()
                if r["ready_at"] is None and r.get("mark") != HIDDEN
            ],
            characterise=characterise_info(),
        )

    @api.post("/pending/apply-suggestions")
    def apply_suggestions(body: WhoBody, request: Request) -> Applied:
        """Set the suggested sample on every pending run that has none yet."""
        _unlocked(engine)
        by_sample: dict[str, list[int]] = {}
        for item in pending_items():
            s = item.suggestion
            if not item.run.sample and s and s.sample:
                by_sample.setdefault(s.sample, []).append(item.run.run)
        for sample, run_list in by_sample.items():
            engine.db.annotate(run_list, {"sample": sample}, who=who(request, body.who))
        engine.invalidate()
        return Applied(applied=by_sample)

    @api.post("/confirm")
    def confirm(body: ConfirmBody, request: Request) -> Confirmed:
        """Confirm runs. Runs with unresolved metadata are refused, never confirmed."""
        _unlocked(engine)
        candidates = list(body.runs)
        if body.range:
            candidates.extend(_ranges(body.range, engine.db))
        ok, refused = [], []
        for run in candidates:
            try:
                plan_integrate(engine.config, engine.db, run)
                ok.append(run)
            except Unresolvable:
                refused.append(run)
        engine.db.confirm(ok, who(request, body.who))
        return Confirmed(confirmed=ok, refused=refused)

    # Datasets

    @api.get("/datasets")
    def datasets() -> list[DatasetOut]:
        with memoized(bulk=True):
            return _datasets()

    def _datasets() -> list[DatasetOut]:
        cfg, db = engine.config, engine.db
        anns = db.annotations()
        frames = {r["run"]: r.get("n_frames") or 0 for r in db.runs()}
        out = []
        for name in cfg.datasets:
            status = dataset_status(cfg, db, name)
            reduce_jobs = db.jobs(stage="reduce", target=dataset_target(name))
            done = next((j for j in reduce_jobs if j["state"] == "done"), None)
            products = []
            if done:
                for p in db.products(done["id"]):
                    ds = target_state(
                        cfg, db, "downstream", product_target(name, p["label"])
                    )
                    pdir = Path(p["path"]).parent.parent
                    stats = dict(p["stats"] or {})
                    merging = stats.pop("merging", None)
                    products.append(
                        ProductRow(
                            label=p["label"],
                            path=p["path"],
                            stats=stats,
                            merging=MergingSummary.model_validate(merging)
                            if merging
                            else None,
                            downstream=_state(ds),
                            files=[
                                f
                                for f, rel in PRODUCT_FILES.items()
                                if (pdir / rel).is_file()
                            ],
                        )
                    )
            out.append(
                DatasetOut(
                    name=name,
                    rule=status.rule.model_dump(exclude_none=True),
                    members=status.members,
                    n_images=sum(frames.get(r, 0) for r in status.members),
                    samples=sorted(
                        {
                            sample
                            for run in status.members
                            if (sample := anns.get(run, {}).get("sample"))
                        }
                    ),
                    complete=status.complete,
                    missing=status.missing,
                    stale=status.stale,
                    failed=status.failed,
                    reduce=_state(
                        target_state(cfg, db, "reduce", dataset_target(name))
                    ),
                    reduce_jobs=[Job.model_validate(j) for j in reduce_jobs[:5]],
                    latest_done=_job(done),
                    products=products,
                    xes=_xes_dataset(cfg, db, name),
                )
            )
        return out

    def favorite_user(request: Request, name: str) -> str:
        identity = identity_of(request)
        if identity is not None and identity.who:
            return identity.who
        if not (name := name.strip()):
            raise _invalid("Enter a name to sync dataset favorites.")
        return name

    @api.get("/datasets/favorites")
    def dataset_favorites(request: Request, who: str = "") -> DatasetFavorites:
        return DatasetFavorites(
            names=engine.db.dataset_favorites(favorite_user(request, who))
        )

    @api.put("/datasets/favorites")
    def update_dataset_favorites(
        body: DatasetFavoritesUpdate, request: Request
    ) -> DatasetFavorites:
        name = favorite_user(request, body.who)
        with engine.lock:
            datasets = engine.config.datasets
            changes = {
                key: value for key, value in body.changes.items() if key in datasets
            }
            imported = [key for key in body.imported if key in datasets]
            return DatasetFavorites(
                names=engine.db.update_dataset_favorites(name, changes, imported)
            )

    @api.get("/datasets/{name}/runs")
    def dataset_runs(name: str, xes: bool = False) -> list[RunGroupOut]:
        """The dataset's member runs, folded as on the Runs page."""
        cfg, db = engine.config, engine.db
        rule = cfg.datasets.get(name)
        if rule is None:
            raise HTTPException(404, f"Unknown dataset {name!r}")
        with memoized(bulk=True):
            if xes:
                members = (
                    xes_dataset_status(cfg, db, name).members
                    if rule.uses("xes_reduce")
                    else []
                )
            else:
                members = dataset_members(cfg, db, rule)
        return run_groups(db, set(members), members_only=True)

    @api.post("/datasets/{name}/note")
    def dataset_note(name: str, body: NoteBody, request: Request) -> Committed:
        """Set a dataset's note (see _save_note)."""
        return _save_note(
            engine,
            set_dataset_note(name, body.note),
            f"Note on dataset {name}",
            who(request, body.who),
        )

    @api.post("/config/watch")
    def config_watch(body: WatchBody, request: Request) -> Committed:
        """Turn file watching (`server.watch`) on or off, straight away like a
        note: it changes no results, only whether new files are looked for."""
        return _save_note(
            engine,
            set_watch(body.watch),
            "Watch for new files" if body.watch else "Stop watching for new files",
            who(request, body.who),
        )

    @api.post("/config/runs-locked")
    def config_runs_locked(body: RunsLockedBody, request: Request) -> Committed:
        """Lock the runs' metadata (`server.runs_locked`), or unlock it,
        straight away like a note. Locking ends an active auto-annotation."""
        by = who(request, body.who)
        committed = _save_note(
            engine,
            set_runs_locked(body.locked),
            "Lock the runs" if body.locked else "Unlock the runs",
            by,
        )
        if body.locked:
            with engine.lock:
                engine.db.end_auto_annotation(time.time(), by, "runs locked")
            engine.invalidate()
        return committed

    @api.post("/datasets/{name}/reduce")
    def reduce_now(name: str, body: ReduceBody, request: Request) -> Outcome:
        """Reduce (`stage` reduce) or XES-reduce (xes_reduce) a dataset now,
        over the runs with results so far if it is incomplete; the complete
        reduce still follows by itself."""
        if name not in engine.config.datasets:
            raise HTTPException(404, f"No dataset {name!r}")
        target = dataset_target(name)
        try:
            plan_for_target(engine.config, engine.db, body.stage, target, partial=True)
        except Unresolvable as e:
            raise _invalid(f"Cannot reduce {name}: {e}") from e
        with engine.lock:
            outcome = engine.scheduler.reduce_now(
                name, who(request, body.who), body.stage
            )
        return Outcome(stage=body.stage, outcome=outcome)

    def _product(job_id: int, label: str) -> tuple[dict, Path]:
        """A reduce job's product, and its directory."""
        product = next(
            (p for p in engine.db.products(job_id) if p["label"] == label), None
        )
        if product is None:
            raise HTTPException(404, f"Job {job_id} has no product {label!r}")
        return product, Path(product["path"]).parent.parent

    @api.get(
        "/jobs/{job_id}/products/{label}/files/{name}",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}, "text/html": {}}}},
    )
    def product_file(job_id: int, label: str, name: ProductFile) -> Response:
        """A reduce product's MTZ (as a download) or merge report, retitled
        from "DIALS merge report" to the dataset's name."""
        product, pdir = _product(job_id, label)
        path = pdir / PRODUCT_FILES[name]
        if not path.is_file():
            raise HTTPException(404, f"No {name} for job {job_id} {label}")
        dataset = product["dataset"]
        stem = dataset if label == "all" else f"{dataset}_{label}"
        if name.endswith(".mtz"):
            return FileResponse(
                path,
                media_type="application/octet-stream",
                filename=path_name(f"{stem}_{name}"),
            )
        title = dataset if label == "all" else f"{dataset} {label}"
        title += " Full Merge Report" if "full" in name else " Merge Report"
        return HTMLResponse(retitle_report(path.read_text(errors="replace"), title))

    # Staleness and reprocessing

    @api.get("/stale")
    def stale() -> Stale:
        cfg = engine.config
        found = engine.stale(max_age=0)
        return Stale(
            approaches=[
                CurrentApproach(
                    stage=stage,
                    current=sa.current,
                    fingerprint=sa.available[sa.current].fingerprint(),
                )
                for stage, sa in cfg.approaches.items()
            ],
            max_in_flight=cfg.backend.max_in_flight,
            central_backend="backend" in engine.central_sections(),
            stages={
                stage: [_state(s) for s in found.get(stage, [])]
                for stage in STALE_STAGES
            },
            groups=_stale_groups(engine.db, found),
        )

    def check_stage(stage: str) -> None:
        if stage not in JOB_STAGES:
            raise _invalid(f"Unknown stage {stage!r}")

    @api.post("/reprocess")
    def reprocess(body: TargetsBody, request: Request) -> Outcome:
        """Queue the stale targets of a stage (all of them if `targets` is null)."""
        check_stage(body.stage)
        if body.targets == []:
            return Outcome(stage=body.stage, outcome={})
        outcome = engine.scheduler.reprocess_stale(
            body.stage, who(request, body.who), body.targets
        )
        engine.invalidate()
        return Outcome(stage=body.stage, outcome=outcome)

    @api.post("/resubmit")
    def resubmit(body: TargetsBody, request: Request) -> Outcome:
        """Queue targets with their current inputs, unless already done or active."""
        with engine.lock:
            check_stage(body.stage)
            targets = list(body.targets or [])
            if body.stage in RUN_STAGES:
                cfg = engine.config
                for target in targets:
                    _, _, selected = target.partition("@")
                    name = selected.split("@", 1)[0]
                    approach = cfg.approaches[body.stage].available.get(name)
                    if approach is not None and approach.retired:
                        try:
                            run, _, crystal = split_stage_target(
                                cfg, body.stage, target
                            )
                        except ValueError as e:
                            raise _invalid(str(e)) from e
                        handle = stage_target(cfg, body.stage, run, name, crystal)
                        row = engine.db.run(run)
                        if row is None or handle not in run_stage_targets(
                            cfg, engine.db, row, body.stage
                        ):
                            raise _invalid(f"{body.stage} approach {name!r} is retired")
            if body.runs:
                if body.stage not in ("characterise", "integrate", "xes"):
                    raise _invalid(f"{body.stage} targets aren't runs")
                try:
                    seen = [r["run"] for r in engine.db.runs()]
                    run_list = expand(body.runs, seen)
                except ValueError as e:
                    raise _invalid(str(e)) from e
                if body.stage in RUN_STAGES:
                    # Each run with every approach it is needed with
                    cfg = engine.config
                    for r in run_list:
                        row = engine.db.run(r)
                        targets += (
                            run_stage_targets(cfg, engine.db, row, body.stage)
                            if row
                            else [run_target(r)]
                        )
                else:
                    targets += [f"run:{r}" for r in run_list]
            outcome = engine.scheduler.request(
                body.stage, targets, who(request, body.who), force=body.force
            )
        engine.invalidate()
        return Outcome(stage=body.stage, outcome=outcome)

    # Jobs

    @api.get("/jobs")
    def jobs(
        state: str | None = None,
        stage: str | None = None,
        limit: int = 500,
        include_cleared: bool = False,
    ) -> list[Job]:
        """`state` is a comma-separated list; `active` means any active state.
        Jobs cleared from the lists are left out unless `include_cleared`."""
        states: tuple[str, ...] | None = None
        if state:
            names = [s for s in state.split(",") if s]
            if "active" in names:
                names = [n for n in names if n != "active"] + list(ACTIVE_STATES)
            states = tuple(names)
        return _jobs_out(
            engine.config,
            engine.db,
            engine.db.jobs(
                states=states,
                stage=stage,
                limit=limit,
                cleared=None if include_cleared else False,
            ),
            scheduler=engine.scheduler,
        )

    @api.post("/jobs/clear")
    def clear_jobs(body: ClearJobsBody, request: Request) -> Changed:
        """Clear failed or cancelled jobs from the job lists (they stay in the
        database), or with `cleared: false` bring them back."""
        changed = engine.db.set_cleared(body.ids, who(request, body.who), body.cleared)
        return Changed(changed=changed)

    @api.post("/jobs/cancel")
    def cancel_jobs(body: CancelJobsBody, request: Request) -> Changed:
        """Cancel active jobs; ids of jobs no longer active are skipped.
        Returns how many were cancelled."""
        name = who(request, body.who)
        with engine.lock:
            changed = sum(engine.scheduler.cancel(i, name) for i in body.ids)
        return Changed(changed=changed)

    @api.post("/jobs/hold")
    def hold_jobs(body: HoldJobsBody, request: Request) -> Changed:
        """Hold active jobs (or release the held ones, `held: false`); running
        and no-longer-active jobs are skipped. Returns how many changed."""
        name = who(request, body.who)
        with engine.lock:
            action = engine.scheduler.hold if body.held else engine.scheduler.unhold
            changed = 0
            for job_id in body.ids:
                try:
                    changed += action(job_id, name)
                except ValueError:
                    pass  # running (can't be held) or no longer held
        return Changed(changed=changed)

    @api.get("/jobs/{job_id}")
    def job(job_id: int) -> Job:
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        return _jobs_out(engine.config, engine.db, [job], scheduler=engine.scheduler)[0]

    @api.post("/jobs/{job_id}/queue")
    def change_job_queue(job_id: int, body: JobQueueBody, request: Request) -> Job:
        with engine.lock:
            row = engine.db.job(job_id)
            if row is None:
                raise HTTPException(404, f"No job {job_id}")
            try:
                engine.scheduler.change_queue(row, body.action, who(request, body.who))
            except ValueError as e:
                raise HTTPException(409, str(e)) from e
            except RuntimeError as e:
                raise HTTPException(502, str(e)) from e
            updated = engine.db.job(job_id)
            assert updated is not None
        return _jobs_out(
            engine.config, engine.db, [updated], scheduler=engine.scheduler
        )[0]

    @api.get("/jobs/{job_id}/spectra")
    def job_spectra(job_id: int, crystals: bool = True) -> XesSpectra:
        """An xes or xes_reduce job's spectra, as far as they are written.
        `crystals=false` leaves out each crystal's own spectrum and the
        per-run offsets, for small plots of merged and per-calibration lines."""
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        if job["stage"] not in ("xes", "xes_reduce"):
            raise _invalid(f"Job {job_id} is a {job['stage']} job, with no spectra")
        context = (job.get("inputs") or {}).get("context") or {}
        calibration_names = tuple(
            f"{i}. {Path(group['calibration']).name}"
            for i, group in enumerate(context.get("calibration_groups", []), start=1)
        )
        label, lines = read_lines(Path(job["workdir"]), calibration_names)
        offsets = read_run_offsets(Path(job["workdir"])) if crystals else []
        seen = {
            r["run"]: r["first_seen"] for r in (engine.db.runs() if offsets else [])
        }
        return XesSpectra(
            job_id=job_id,
            stage=job["stage"],
            target=job["target"],
            label=label,
            stats=job.get("stats") or {},
            lines=[
                XesLineOut.model_validate(
                    {
                        **asdict(line),
                        **({} if crystals else {"crystals": []}),
                        "reference": reference_lines(line.element, line.emission),
                    }
                )
                for line in lines
            ],
            run_offsets=[
                XesRunOffset(
                    label=o.label,
                    run=o.run,
                    time=seen.get(o.run) if o.run is not None else None,
                    y_offset=o.y_offset,
                    signal=o.signal,
                    frames=o.frames,
                )
                for o in offsets
            ],
            files=[
                XesFile(name=p.name, size=p.stat().st_size)
                for p in spectra_files(Path(job["workdir"]))
            ],
        )

    @api.get(
        "/jobs/{job_id}/spectra/{name}",
        response_class=Response,
        responses={200: {"content": {"text/csv": {}}}},
    )
    def job_spectra_file(job_id: int, name: str) -> Response:
        """One of the CSVs listed in a job's spectra `files`, as a download."""
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        if job["stage"] not in ("xes", "xes_reduce"):
            raise _invalid(f"Job {job_id} is a {job['stage']} job, with no spectra")
        # Only names from the listing, so nothing outside spectra/ is reachable
        path = next(
            (p for p in spectra_files(Path(job["workdir"])) if p.name == name), None
        )
        if path is None:
            raise HTTPException(404, f"No {name} for job {job_id}")
        return FileResponse(path, media_type="text/csv", filename=path.name)

    @api.get("/jobs/{job_id}/frames")
    def job_frames(job_id: int) -> XesFrames | None:
        """An xes or xes_reduce job's per-frame crystal-area intensity; null if
        its xes kept no per-frame record."""
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        if job["stage"] not in ("xes", "xes_reduce"):
            raise _invalid(f"Job {job_id} is a {job['stage']} job, with no frames")
        series = read_frames(Path(job["workdir"]))
        if series is None:
            return None
        return XesFrames.model_validate({"job_id": job_id, **asdict(series)})

    def _dimple_job(job_id: int) -> tuple[dict, Path]:
        """A downstream job, and its dimple output directory."""
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        if job["stage"] != "downstream":
            raise _invalid(f"Job {job_id} is a {job['stage']} job, not dimple")
        return job, Path(job["workdir"]) / "out"

    @api.get("/jobs/{job_id}/dimple")
    def job_dimple(job_id: int) -> DimpleResult:
        """A downstream (dimple) job's blobs and which of its model and map
        coefficients exist, for the structure viewer."""
        job, out = _dimple_job(job_id)
        log = out / "dimple.log"
        text = log.read_text(errors="replace") if log.is_file() else ""
        sample = ((job["inputs"] or {}).get("context") or {}).get("sample") or {}
        configured_sample = engine.config.samples.get(sample.get("key", ""))
        sequence = sample.get("sequence") or (
            configured_sample.sequence if configured_sample else None
        )
        return DimpleResult(
            sequence=sequence,
            job_id=job_id,
            target=job["target"],
            state=job["state"],
            blobs=[DimpleBlob.model_validate(b) for b in parse_dimple_blobs(text)],
            files=[f for f in ("final.pdb", "final.mtz") if (out / f).is_file()],
        )

    @api.get(
        "/jobs/{job_id}/dimple/previews/{theme}.png",
        response_class=Response,
        responses={
            200: {
                "content": {
                    "image/png": {"schema": {"type": "string", "format": "binary"}}
                }
            }
        },
    )
    def job_dimple_preview(job_id: int, theme: DimplePreviewTheme) -> Response:
        # No engine.lock: it only reads a row and a file (saved by an atomic
        # rename), and the scheduler can hold the lock for seconds
        _, out = _dimple_job(job_id)
        path = out / f"preview-{job_id}-{theme}-v1.png"
        try:
            image = path.read_bytes()
        except FileNotFoundError as e:
            raise HTTPException(
                404, "No saved preview", headers={"Cache-Control": "no-store"}
            ) from e
        return Response(
            image,
            media_type="image/png",
            headers={
                "Cache-Control": "private, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @api.put(
        "/jobs/{job_id}/dimple/previews/{theme}.png",
        status_code=204,
        response_class=Response,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "image/png": {"schema": {"type": "string", "format": "binary"}}
                },
            },
        },
    )
    async def save_dimple_preview(
        job_id: int, theme: DimplePreviewTheme, request: Request
    ) -> Response:
        if request.headers.get("content-type") != "image/png":
            raise HTTPException(415, "Expected image/png")
        image = bytearray()
        async for chunk in request.stream():
            if len(image) + len(chunk) > 2 * 1024 * 1024:
                raise HTTPException(413, "Preview exceeds 2 MiB")
            image.extend(chunk)
        if not image.startswith(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        ) or not image.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"):
            raise HTTPException(422, "Expected a PNG image")

        def save() -> None:
            with engine.lock:
                job, out = _dimple_job(job_id)
                if job["state"] != "done" or not all(
                    (out / name).is_file() for name in ("final.pdb", "final.mtz")
                ):
                    raise HTTPException(409, "Dimple outputs are incomplete")
                path = out / f"preview-{job_id}-{theme}-v1.png"
                if path.is_file():
                    return
                with tempfile.NamedTemporaryFile(dir=out, delete=False) as temporary:
                    staged = Path(temporary.name)
                    try:
                        temporary.write(image)
                        temporary.close()
                        staged.chmod(0o644)
                        staged.replace(path)
                    finally:
                        staged.unlink(missing_ok=True)

        await run_in_threadpool(save)
        return Response(status_code=204)

    @api.get(
        "/jobs/{job_id}/dimple/{name}",
        response_class=Response,
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    def job_dimple_file(job_id: int, name: DimpleFile) -> Response:
        """dimple's refined model or its map coefficients (2mFo-DFc as
        FWT/PHWT, mFo-DFc as DELFWT/PHDELWT)."""
        _, out = _dimple_job(job_id)
        path = out / name
        if not path.is_file():
            raise HTTPException(404, f"No {name} for job {job_id}")
        return FileResponse(path, media_type="application/octet-stream")

    # XES calibration

    def _calibration(job_id: int) -> dict:
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        if job["stage"] != "xes_calibrate":
            raise _invalid(f"Job {job_id} is a {job['stage']} job, not a calibration")
        return job

    @api.get("/xes/calibrations")
    def xes_calibrations() -> XesCalibrations:
        """Every calibration job, newest first, and the calibration table."""
        cfg = engine.config
        seen = [r["run"] for r in engine.db.runs()]
        jobs = engine.db.jobs(stage="xes_calibrate")
        return XesCalibrations(
            enabled=cfg.xes.enabled,
            base_hash=engine.editor.read()[1],
            jobs=[Job.model_validate(j) for j in jobs],
            table=_calibration_table(cfg, engine.db),
            last_run=max(seen) if seen else None,
            xes_version=version_number(xes_version(cfg)),
            made_with={
                j["id"]: made for j in jobs if (made := made_with_xes(j)) is not None
            },
            foils=_foil_runs(cfg, engine.db, jobs),
        )

    @api.get("/xes/calibrations/{job_id}")
    def xes_calibration(job_id: int) -> XesCalibrationJob:
        """A calibration job: its crystals (compared with the calibration it
        started from), its images and where it is applied."""
        return _calibration_job(engine.config, engine.db, _calibration(job_id))

    @api.get(
        "/xes/calibrations/{job_id}/images/{name}",
        response_class=Response,
        responses={200: {"content": {"image/png": {}}}},
    )
    def xes_calibration_image(job_id: int, name: CalibrationImage) -> Response:
        """A calibration's diagnostic image: rois (the crystals find-rois
        found), calibration (the line fits), spectra (the calibrated
        spectra), previous (the previous calibration's crystals on this run)."""
        job = _calibration(job_id)
        path = calibration_images(Path(job["workdir"])).get(name)
        if path is None:
            raise HTTPException(404, f"No {name} image for job {job_id}")
        return FileResponse(path, media_type="image/png")

    @api.post("/xes/calibrate")
    def xes_calibrate(body: CalibrateBody, request: Request) -> CalibrateOutcome:
        """Queue an XES calibration from a run (or find the one already
        made from it with these options). A new one goes to the front of
        the queue and is submitted at once."""
        with engine.lock:
            job_id, outcome = engine.scheduler.request_calibration(
                body.run,
                {"find_rois": body.find_rois, "element": body.element.strip()},
                who(request, body.who),
                force=body.force,
            )
        engine.invalidate()
        return CalibrateOutcome(job_id=job_id, outcome=outcome)

    @api.get("/jobs/{job_id}/log", response_class=PlainTextResponse)
    def job_log(
        job_id: int, lines: int | None = None, interleave: bool = False
    ) -> Response:
        """The whole log, or its last `lines` lines. With `interleave`, the
        logs in the job's subdirectories are merged in by time (their own,
        else when they were last written), each line prefixed with its
        path."""
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        log = Path(job["workdir"]) / LOG_FILE
        if interleave and lines is None and sub_logs(Path(job["workdir"])):
            return PlainTextResponse(interleaved_log(Path(job["workdir"])))
        if lines is None and log.is_file():
            return FileResponse(log, media_type="text/plain; charset=utf-8")
        return PlainTextResponse(log_tail(job, lines or 400))

    @api.get(
        "/jobs/{job_id}/log/stream",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def job_log_stream(
        job_id: int, request: Request, lines: int = 400
    ) -> StreamingResponse:
        """The log as server-sent events, following it while the job runs.

        Events: `state` ({"state", "exit_code"}) whenever the job's state
        changes; `reset` ({"text", "skipped_bytes", "skipped_lines"}) with the
        last `lines` lines and how much came before them (`skipped_lines` null
        if too much to count), at the start or if the log is replaced; `append` (text) with new output; `end` once the
        job has finished and the whole log has been sent. Data is JSON.
        """
        job = await run_in_threadpool(engine.db.job, job_id)
        if job is None:
            raise HTTPException(404, f"No job {job_id}")
        follower = LogFollower(job["workdir"], lines)

        def sse(event: str, data: Any) -> str:
            return f"event: {event}\ndata: {json.dumps(data)}\n\n"

        async def events():
            last_state = None
            while not await request.is_disconnected():
                # The state first: once a finished job's log has been read
                # after seeing it finished, nothing more will be written
                row = await run_in_threadpool(engine.db.job, job_id)
                state = row["state"] if row else "deleted"
                for event, text in await run_in_threadpool(follower.poll):
                    yield sse(event, text)
                if state != last_state:
                    exit_code = row["exit_code"] if row else None
                    yield sse("state", {"state": state, "exit_code": exit_code})
                    last_state = state
                if state not in ACTIVE_STATES and follower.caught_up:
                    yield sse("end", None)
                    return
                await asyncio.sleep(LOG_POLL_SECONDS)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            # No caching or proxy buffering: each event should arrive as sent
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.get("/notifications")
    def notifications_() -> list[Notification]:
        """What the header's bell shows, newest first: conditions that apply
        now (stuck or held jobs) and recent events (a reduce done). See
        notifications.py."""
        return [
            Notification.model_validate(asdict(n))
            for n in notifications.current(engine.db, engine.config)
        ]

    @api.post("/jobs/{job_id}/cancel")
    def cancel(job_id: int) -> Job:
        with engine.lock:
            if engine.db.job(job_id) is None:
                raise HTTPException(404, f"No job {job_id}")
            engine.scheduler.cancel(job_id)
            job = _job(engine.db.job(job_id))
            assert job is not None
            return job

    def _hold_or_unhold(
        job_id: int, body: WhoBody, request: Request, release: bool
    ) -> Job:
        with engine.lock:
            if engine.db.job(job_id) is None:
                raise HTTPException(404, f"No job {job_id}")
            try:
                (engine.scheduler.unhold if release else engine.scheduler.hold)(
                    job_id, who(request, body.who)
                )
            except ValueError as e:
                raise HTTPException(409, str(e)) from e
            job = _job(engine.db.job(job_id))
            assert job is not None
            return job

    @api.post("/jobs/{job_id}/hold")
    def hold(job_id: int, body: WhoBody, request: Request) -> Job:
        """Hold an active job: it won't be submitted, and one in the queue is
        removed from the backend. A running job can't be held (409)."""
        return _hold_or_unhold(job_id, body, request, release=False)

    @api.post("/jobs/{job_id}/unhold")
    def unhold(job_id: int, body: WhoBody, request: Request) -> Job:
        """Release a held job: it goes back to the queue (409 if not held)."""
        return _hold_or_unhold(job_id, body, request, release=True)

    @api.post("/jobs/{job_id}/retry")
    def retry(job_id: int, body: WhoBody, request: Request) -> Outcome:
        """Queue a held or failed job's target again with its current inputs,
        first removing a held one from the queue."""
        with engine.lock:
            job = engine.db.job(job_id)
            if job is None:
                raise HTTPException(404, f"No job {job_id}")
            result = engine.scheduler.retry(job_id, who(request, body.who))
            engine.invalidate()
        return Outcome(stage=job["stage"], outcome={job["target"]: result})

    _config_routes(api, engine, who, characterise_info)
    return api


def _config_routes(
    api: APIRouter,
    engine: Engine,
    who: Callable[[Request, str], str],
    characterise_info: Callable[[], CharacteriseInfo],
) -> None:
    def base_hash() -> str:
        return engine.editor.read()[1]

    def preview(
        change: Edit | str,
        message: str,
        given_hash: str,
        renames: dict[str, str] | None = None,
    ) -> Preview:
        try:
            proposal = engine.editor.propose(
                change, given_hash, message, current=engine.config, renames=renames
            )
        except EditError as e:
            raise _invalid(e.problems) from e
        except ConflictError as e:
            raise HTTPException(409, [str(e)]) from e
        return _preview(proposal)

    @api.get("/config")
    def overview() -> ConfigOverview:
        cfg = engine.config
        return ConfigOverview(
            source=str(cfg.source) if cfg.source else None,
            visit_root=str(cfg.visit.root),
            data_paths=[str(p) for p in cfg.data_paths()],
            detectors=[
                DetectorOut(
                    name=name,
                    path=str(cfg.detector_path(name)),
                    exists=cfg.detector_path(name).is_dir(),
                    glob=d.glob,
                    kind=d.kind,
                    role=d.role,
                )
                for name, d in cfg.detectors.items()
            ],
            warnings=cfg.file_warnings(),
            features=Features(
                backend=cfg.backend.kind,
                max_in_flight=cfg.backend.max_in_flight,
                watching=cfg.server.watch,
                runs_locked=cfg.server.runs_locked,
                shared_max_in_flight=(
                    engine.scheduler.shared.limit if engine.scheduler.shared else None
                ),
                frontend_max_in_flight=cfg.frontend.max_in_flight,
                shared_frontend_max_in_flight=(
                    engine.scheduler.shared_frontend.limit
                    if engine.scheduler.shared_frontend
                    else None
                ),
                central=sorted(engine.central_sections()),
                dcserver_api=cfg.features.dcserver_api,
                rabbitmq=engine.publisher.enabled,
                hitfind_results=(
                    str(cfg.visit.hitfind_path()) if cfg.visit.hitfind_path() else None
                ),
                nexus=cfg.nexus.location if cfg.nexus.enabled else None,
            ),
            approaches=[
                ApproachSummary(
                    stage=stage,
                    name=name,
                    fingerprint=a.fingerprint(),
                    current=name == sa.current,
                )
                for stage, sa in cfg.approaches.items()
                for name, a in sa.available.items()
            ],
            samples=[
                SampleSummary(
                    key=key,
                    name=s.name,
                    space_group=s.space_group,
                    unit_cell=s.unit_cell,
                    pdb=str(s.pdb) if s.pdb else None,
                    pdb_in_reduce=s.pdb_in_reduce,
                    mtz=str(s.mtz) if s.mtz else None,
                    pdb_code=s.pdb_code,
                    sequence=s.sequence,
                )
                for key, s in cfg.samples.items()
            ],
            characterise=characterise_info(),
            edits=[
                ConfigEditOut.model_validate(e)
                for e in engine.db.config_edits(limit=10)
            ],
            run_marks=cfg.marks,
        )

    @api.post("/config/commit")
    def commit(body: CommitBody, request: Request) -> Committed:
        """Write a previewed change, unless the file changed since the preview.
        A dataset rename (`renames`, from its preview) moves the dataset's
        results to the new name in the same step (rename.py), unseen by the
        background loop, which would otherwise start the new name afresh."""
        with engine.lock:
            before = after = None
            deletion = body.delete_approach
            if deletion and (body.delete_dataset or body.renames):
                raise _invalid("Confirm the approach deletion separately")
            if body.renames or body.delete_dataset or deletion:
                try:
                    before = engine.editor.validate(engine.editor.read()[0])
                    after = engine.editor.validate(body.new_text)
                    check_retired_selections(before, after, body.renames)
                except EditError as e:
                    raise _invalid(e.problems) from e
                problems = [
                    p
                    for old, new in body.renames.items()
                    for p in check_rename(before, after, old, new)
                ]
                if problems:
                    raise _invalid(problems)
            staged: list[tuple[Path, Path]] = []
            trash: Path | None = None
            jobs_to_remove = []
            if body.delete_dataset or deletion:
                if engine.editor.read()[1] != body.base_hash:
                    raise HTTPException(409, "The config changed since this preview")
                if deletion:
                    stage, name = deletion.stage, deletion.name
                    if (
                        before is None
                        or after is None
                        or stage not in STAGES
                        or name not in before.approaches[stage].available
                        or name in after.approaches[stage].available
                    ):
                        raise _invalid("The preview does not delete this approach")
                    jobs_to_remove = engine.db.jobs(stage=stage, approach=name)
                    if sorted(job["id"] for job in jobs_to_remove) != deletion.job_ids:
                        raise HTTPException(
                            409, "Approach jobs changed since the preview"
                        )
                    outputs = _job_output_dirs(engine, jobs_to_remove)
                    expected_parent = (
                        engine.config.visit.proc_path().resolve() / stage / name
                    )
                    if any(path.parent != expected_parent for _, path in outputs):
                        raise HTTPException(
                            409, "An output is outside the approach directory"
                        )
                else:
                    assert body.delete_dataset is not None
                    name = body.delete_dataset
                    if (
                        before is None
                        or after is None
                        or name not in before.datasets
                        or name in after.datasets
                    ):
                        raise HTTPException(
                            400, "The preview does not delete this dataset"
                        )
                    jobs_to_remove = _dataset_jobs(engine.db, name)
                    outputs = _job_output_dirs(engine, jobs_to_remove)
                listed = [
                    f"{stage}: {path.relative_to(engine.config.visit.proc_path().resolve())}"
                    for stage, path in outputs
                ]
                if listed != body.delete_outputs:
                    raise HTTPException(
                        409,
                        "Job outputs changed since the preview; check the deletion again",
                    )
                for job in jobs_to_remove:
                    if job["state"] in ACTIVE_STATES:
                        engine.scheduler.cancel(job["id"], who(request, body.who))
                if outputs:
                    trash = Path(
                        tempfile.mkdtemp(
                            prefix=".pal-delete-", dir=engine.config.visit.proc_path()
                        )
                    )
                    try:
                        for index, (_stage, source) in enumerate(outputs):
                            destination = trash / str(index)
                            shutil.move(str(source), str(destination))
                            staged.append((source, destination))
                    except OSError as e:
                        for source, destination in reversed(staged):
                            if destination.exists():
                                shutil.move(str(destination), str(source))
                        shutil.rmtree(trash, ignore_errors=True)
                        raise HTTPException(
                            500, f"Could not stage job outputs: {e}"
                        ) from e
            try:
                new_hash = engine.editor.commit(
                    body.new_text,
                    body.base_hash,
                    who(request, body.who),
                    body.message or "Config edit",
                    renames=body.renames,
                )
            except ConflictError as e:
                for source, destination in reversed(staged):
                    if destination.exists():
                        shutil.move(str(destination), str(source))
                if trash:
                    shutil.rmtree(trash, ignore_errors=True)
                raise HTTPException(409, [str(e)]) from e
            except EditError as e:
                for source, destination in reversed(staged):
                    if destination.exists():
                        shutil.move(str(destination), str(source))
                if trash:
                    shutil.rmtree(trash, ignore_errors=True)
                raise _invalid(e.problems) from e
            except Exception:
                for source, destination in reversed(staged):
                    if destination.exists():
                        shutil.move(str(destination), str(source))
                if trash:
                    shutil.rmtree(trash, ignore_errors=True)
                raise
            if before is not None and after is not None:
                for old, new in body.renames.items():
                    rename_dataset(engine.db, before, after, old, new)
            if body.delete_dataset:
                engine.db.delete_dataset_jobs(body.delete_dataset)
            elif deletion:
                engine.db.delete_jobs(deletion.job_ids)
            if trash:
                shutil.rmtree(trash)
            engine.maybe_reload(force=True)
        engine.invalidate()
        return Committed(new_hash=new_hash)

    @api.get("/config/history")
    def history() -> list[ConfigEditOut]:
        return [
            ConfigEditOut.model_validate(e) for e in engine.db.config_edits(limit=200)
        ]

    # Samples

    @api.get("/samples")
    def sample_displays() -> dict[str, SampleDisplay]:
        samples = engine.config.samples
        labels = sample_labels(samples)
        return {
            key: SampleDisplay(
                label=labels[key], space_group=space_group_label(s.space_group)
            )
            for key, s in samples.items()
        }

    @api.get("/config/samples")
    def samples() -> SamplesPage:
        cfg = engine.config
        rows = []
        for key, s in cfg.samples.items():
            problems = check_symmetry(s.space_group, s.unit_cell) + [
                f"{attr} not found"
                for attr in ("pdb", "mtz")
                if getattr(s, attr) and not getattr(s, attr).is_file()
            ]
            rows.append(
                SampleRow(
                    key=key,
                    name=s.name,
                    space_group=s.space_group,
                    unit_cell=s.unit_cell,
                    pdb=str(s.pdb) if s.pdb else None,
                    pdb_in_reduce=s.pdb_in_reduce,
                    mtz=str(s.mtz) if s.mtz else None,
                    pdb_code=s.pdb_code,
                    sequence=s.sequence,
                    usage=SampleUsage(**sample_usage(cfg, engine.db, key)),
                    problems=problems,
                )
            )
        return SamplesPage(base_hash=base_hash(), rows=rows)

    @api.post("/config/samples/preview")
    def sample_preview(body: SampleBody) -> Preview:
        original = body.original or None
        key = body.key.strip()
        if original and original != key:
            usage = sample_usage(engine.config, engine.db, original)
            if usage["runs"] or usage["datasets"]:
                raise _invalid(
                    f"Sample {sample_labels(engine.config.samples).get(original, 'Unknown sample')!r} "
                    f"is in use ({_usage_text(usage)}), "
                    "so it can't be renamed. Change its name field instead."
                )
        values = {
            f: getattr(body, f).strip() or None
            for f in ("name", "space_group", "unit_cell", "pdb", "mtz", "pdb_code")
        }
        # Only the off state is written, so the default stays out of the YAML
        values["pdb_in_reduce"] = False if not body.pdb_in_reduce else None
        if "sequence" in body.model_fields_set:
            values["sequence"] = body.sequence
        try:
            edit = set_sample(key, values, original)
        except EditError as e:
            raise _invalid(e.problems) from e
        verb = "Add" if not original else ("Rename" if original != key else "Edit")
        message = f"{verb} sample {values['name']}"
        return preview(edit, message, body.base_hash)

    @api.post("/config/samples/delete/preview")
    def sample_delete_preview(body: DeleteBody) -> Preview:
        usage = sample_usage(engine.config, engine.db, body.key)
        label = sample_labels(engine.config.samples).get(body.key, "Unknown sample")
        if usage["runs"] or usage["datasets"]:
            raise _invalid(
                f"Sample {label!r} is in use ({_usage_text(usage)}): "
                "reassign those runs and datasets first."
            )
        return preview(
            delete_entry("samples", body.key),
            f"Delete sample {label}",
            body.base_hash,
        )

    # Datasets

    def match_summary(rule: DatasetRule) -> Match:
        matched, confirmed = [], []
        for row in engine.db.runs():
            if row["bad"] and row.get("mark") != FROZEN:
                continue
            ann = {k: row.get(k) for k in ("sample", "chip", "tags")}
            if rule.matches(row["run"], ann):
                matched.append(row["run"])
                if row["confirmed_at"] is not None:
                    confirmed.append(row["run"])
        return Match(
            n=len(matched),
            n_confirmed=len(confirmed),
            runs=compress_runs(matched),
            unconfirmed=compress_runs(set(matched) - set(confirmed)),
        )

    def rule_values(body: RuleFields) -> dict[str, Any]:
        values: dict[str, Any] = {
            "note": body.note.strip() or None,
            "sample": body.sample or None,
            "chips": split_list(body.chips) or None,
            "runs": body.runs.strip() or None,
            "tags": split_list(body.tags) or None,
            # Both is the default, so it isn't written
            "kind": None if body.kind == "both" else body.kind,
            "approaches": {k: v for k, v in body.approaches.items() if v},
        }
        if body.space_group is not None:
            values["space_group"] = body.space_group.strip() or None
        if body.unit_cell is not None:
            cell = body.unit_cell.strip()
            values["unit_cell"] = parse_cell(cell) if cell else None
        return values

    @api.get("/config/datasets")
    def config_datasets() -> DatasetsPage:
        cfg = engine.config
        anns = engine.db.annotations().values()
        return DatasetsPage(
            base_hash=base_hash(),
            rows=[
                DatasetRow(
                    name=name,
                    rule=rule.model_dump(exclude_none=True),
                    match=match_summary(rule),
                )
                for name, rule in cfg.datasets.items()
            ],
            known=KnownValues(
                chips=sorted({a["chip"] for a in anns if a.get("chip")}),
                tags=sorted({t for a in anns for t in (a.get("tags") or [])}),
            ),
            stages=[
                StageChoice(
                    stage=stage,
                    label=label,
                    current=cfg.approaches[stage].current,
                    available=cfg.approaches[stage].selectable(),
                )
                for stage, label in DATASET_STAGE_LABELS.items()
                if cfg.xes.enabled or not stage.startswith("xes")
            ],
        )

    @api.post("/config/datasets/match")
    def dataset_match(body: RuleFields) -> MatchResult:
        """Which runs a dataset rule would match, without saving anything."""
        try:
            values = {k: v for k, v in rule_values(body).items() if v is not None}
            rule = DatasetRule(**values)
        except Exception as e:  # noqa: BLE001
            return MatchResult(error=str(e))
        if not any(getattr(rule, field) for field in DATASET_RULE_FIELDS):
            return MatchResult(everything=True)
        match = match_summary(rule)
        messages: list[str] = []
        if rule.overrides_crystal:
            cfg, db = engine.config, engine.db
            runs_by_reason: dict[str, list[int]] = {}
            frozen: list[int] = []
            try:
                with memoized(bulk=True):
                    members = set(dataset_members(cfg, db, rule))
                    for row in db.runs():
                        if row["run"] not in members:
                            continue
                        if row.get("mark") == FROZEN:
                            _, reason = frozen_dataset_integration(cfg, db, row, rule)
                            if reason:
                                frozen.append(row["run"])
                        else:
                            _, reason = dataset_integration(cfg, db, row, rule)
                        if reason:
                            runs_by_reason.setdefault(reason, []).append(row["run"])
                messages = [
                    f"Reintegration required for {compress_runs(runs)} because {reason}."
                    for reason, runs in runs_by_reason.items()
                ]
                if (
                    not members
                    and rule.sample is not None
                    and rule.sample in cfg.samples
                ):
                    reason = dataset_crystal_change(cfg, rule.sample, rule)
                    if reason:
                        messages.append(
                            f"Existing integrations with the sample defaults would need "
                            f"reintegration because {reason}."
                        )
            except Unresolvable as e:
                return MatchResult(match=match, error=str(e))
        return MatchResult(match=match, reintegration=messages)

    @api.post("/config/datasets/preview")
    def dataset_preview(body: DatasetBody) -> Preview:
        original = body.original or None
        name = body.name.strip()
        try:
            values = rule_values(body)
            if body.primary is not None:
                values["primary"] = body.primary or None
            edit = set_dataset(name, values, original)
        except EditError as e:
            raise _invalid(e.problems) from e
        verb = "Add" if not original else ("Rename" if original != name else "Edit")
        message = f"{verb} dataset {name}" + (
            f" (was {original})" if original and original != name else ""
        )
        renaming = original and original != name and original in engine.config.datasets
        renames = {original: name} if original and renaming else None
        result = preview(edit, message, body.base_hash, renames=renames)
        if original and renaming:
            moving = {
                stage: len(engine.db.jobs(stage=stage, target=dataset_target(original)))
                for stage in ("reduce", "xes_reduce")
            }
            moving["downstream"] = sum(
                j["target"].startswith(f"product:{original}/")
                for j in engine.db.jobs(stage="downstream")
            )
            result = _renamed_preview(result, original, name, moving)
        return result

    @api.post("/config/datasets/delete/preview")
    def dataset_delete_preview(body: DeleteBody) -> Preview:
        result = preview(
            delete_entry("datasets", body.key),
            f"Delete dataset {body.key}",
            body.base_hash,
        )
        result.delete_outputs = [
            f"{stage}: {path.relative_to(engine.config.visit.proc_path().resolve())}"
            for stage, path in _job_output_dirs(
                engine, _dataset_jobs(engine.db, body.key)
            )
        ]
        return result

    # Geometry and mask

    @api.get("/config/ranges/{kind}")
    def ranges(kind: RangeKind) -> RangesPage:
        table = range_table(engine.config, kind)
        seen = [r["run"] for r in engine.db.runs()]
        rmap = RangeMap(table)
        rows = [
            RangeRow(
                range=str(rng),
                path=f"{value:g}" if kind == "distance" else str(value),
                exists=kind == "distance" or Path(value).is_file(),
                covered=sum(1 for r in seen if r in rng),
            )
            for rng, value in rmap.items()
        ]
        uncovered = [r for r in seen if rmap.get(r) is None] if len(rmap) else []
        return RangesPage(
            base_hash=base_hash(),
            kind=kind,
            rows=rows,
            uncovered=compress_runs(uncovered),
            n_uncovered=len(uncovered),
            last_run=max(seen) if seen else None,
        )

    @api.post("/config/ranges/{kind}/preview")
    def ranges_preview(kind: RangeKind, body: RangesBody) -> Preview:
        """The table as edited, with any new rows put in: a new row (e.g.
        `500-` for a new geometry) cuts back the ranges it overlaps."""
        added = [
            (k.strip(), v.strip()) for k, v in body.added if k.strip() or v.strip()
        ]
        try:
            edit = set_range_table(kind, add_ranges(body.rows, added))
        except EditError as e:
            raise _invalid(e.problems) from e
        current = [
            (str(k), f"{v:g}" if kind == "distance" else str(v))
            for k, v in range_table(engine.config, kind).items()
        ]
        edited = sorted(
            (k.strip(), v.strip()) for k, v in body.rows if k.strip() or v.strip()
        )
        if added and edited == sorted(current):
            message = "; ".join(
                f"Use {f'{v} mm' if kind == 'distance' else v} as {kind} for runs "
                + (f"{k[:-1]} onwards" if k.endswith("-") else k)
                for k, v in added
            )
        else:
            message = f"Edit {kind} table"
        return preview(edit, message, body.base_hash)

    @api.post("/xes/calibrations/{job_id}/drop/preview")
    def xes_calibration_drop_preview(job_id: int, body: DropPreviewBody) -> Preview:
        """Take a calibration out of use: each of its ranges goes to the
        calibration before it (remove_ranges). Drop it after saving."""
        job = engine.db.job(job_id)
        if job is None or job["stage"] != "xes_calibrate":
            raise HTTPException(404, f"No calibration job {job_id}")
        copy = str(calibration_copy(engine.config, job))
        current = [
            (k, str(v))
            for k, v in range_table(engine.config, "xes_calibration").items()
        ]
        if not any(Path(v) == Path(copy) for _, v in current):
            raise _invalid(f"Job {job_id}'s calibration isn't in use")
        try:
            edit = set_range_table(
                "xes_calibration",
                remove_ranges([(k, str(Path(v))) for k, v in current], copy),
            )
        except EditError as e:
            raise _invalid(e.problems) from e
        run = job["target"].partition(":")[2]
        return preview(
            edit,
            f"Stop using the XES calibration from run {run} (job {job_id})",
            body.base_hash,
        )

    @api.post("/xes/calibrations/{job_id}/drop")
    def xes_calibration_drop(job_id: int, body: DropBody, request: Request) -> Job:
        """Drop a calibration from the foil runs (it stays in the database),
        or bring it back. One still in use can't be dropped: take it out of
        use first (drop/preview)."""
        job = engine.db.job(job_id)
        if job is None or job["stage"] != "xes_calibrate":
            raise HTTPException(404, f"No calibration job {job_id}")
        if body.dropped:
            copy = calibration_copy(engine.config, job)
            ranges = [
                str(rng)
                for rng, path in RangeMap(engine.config.xes.calibration).items()
                if Path(path) == copy
            ]
            if ranges:
                raise _invalid(
                    f"Job {job_id}'s calibration is in use for runs "
                    f"{', '.join(ranges)}: stop using it first"
                )
        engine.db.set_dropped(job_id, who(request, body.who), body.dropped)
        dropped = _job(engine.db.job(job_id))
        assert dropped is not None
        return dropped

    def calibration_files(cfg: Config, job_id: int) -> tuple[int, Path, Path]:
        job = engine.db.job(job_id)
        if job is None or job["stage"] != "xes_calibrate":
            raise HTTPException(404, f"No calibration job {job_id}")
        if job["state"] != "done":
            raise _invalid(f"Job {job_id} is {job['state']}, not done")
        if job.get("dropped_at") is not None:
            raise _invalid(f"Job {job_id} has been dropped")
        run = int(job["target"].partition(":")[2])
        run_row = engine.db.run(run)
        if run_row and not xes_processed(cfg, run_row):
            raise _invalid(f"Run {run} is marked {run_row.get('mark') or 'bad'}")
        source = Path(job["workdir"]) / CALIBRATION_FILE
        if not source.is_file():
            raise _invalid(f"Job {job_id} has no {CALIBRATION_FILE}")
        return run, source, calibration_copy(cfg, job)

    def copy_calibration(source: Path, copy: Path) -> None:
        # A workdir can be moved aside. The config refers to the stable copy.
        if not copy.is_file() or copy.read_bytes() != source.read_bytes():
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, copy)

    @api.post("/xes/calibrations/replace/preview")
    def xes_calibrations_replace_preview(body: ReplaceCalibrationsBody) -> Preview:
        """Start each selection at its foil run, up to the next existing or
        selected start. Preview all replacements as a single config edit."""
        with engine.lock:
            text, current_hash = engine.editor.read()
            if body.base_hash != current_hash:
                raise HTTPException(
                    409,
                    [
                        "The config file changed since this page was loaded. "
                        "Reload the page and make the change again."
                    ],
                )
            try:
                cfg = engine.editor.validate(text)
            except EditError as e:
                raise _invalid(e.problems) from e
            selected: dict[int, tuple[Path, Path]] = {}
            for job_id in body.job_ids:
                run, source, copy = calibration_files(cfg, job_id)
                if run in selected:
                    raise _invalid(f"Select only one calibration for run {run}")
                selected[run] = (source, copy)

            table = range_table(cfg, "xes_calibration")
            starts = sorted({RunRange.parse(k).start for k in table} | selected.keys())
            rows = [(k, str(v)) for k, v in table.items()]
            for run, (source, copy) in sorted(selected.items()):
                next_start = bisect_right(starts, run)
                end = starts[next_start] - 1 if next_start < len(starts) else None
                rows = split_ranges(rows, run, end, str(copy))
                copy_calibration(source, copy)

            count = len(selected)
            return preview(
                set_range_table("xes_calibration", rows),
                f"Replace {count} XES calibration{'s' if count != 1 else ''}",
                body.base_hash,
            )

    @api.post("/xes/calibrations/{job_id}/apply/preview")
    def xes_calibration_apply_preview(
        job_id: int, body: ApplyCalibrationBody
    ) -> Preview:
        """Use a finished calibration for runs start..end (end left out: from
        start on), cutting the ranges it overlaps."""
        run, source, copy = calibration_files(engine.config, job_id)
        if body.end is not None and body.end < body.start:
            raise _invalid("Runs: end before start")
        copy_calibration(source, copy)
        current = [
            (k, str(v))
            for k, v in range_table(engine.config, "xes_calibration").items()
        ]
        try:
            edit = set_range_table(
                "xes_calibration",
                split_ranges(current, body.start, body.end, str(copy)),
            )
        except EditError as e:
            raise _invalid(e.problems) from e
        span = (
            f"{body.start}-{body.end}"
            if body.end is not None
            else f"{body.start} onwards"
        )
        return preview(
            edit,
            f"Use the XES calibration from run {run} (job {job_id}) for runs {span}",
            body.base_hash,
        )

    def refined_geometry_job(job_id: int) -> tuple[int, Path | None]:
        job = engine.db.job(job_id)
        if job is None or job["stage"] != "integrate":
            raise HTTPException(404, f"No integrate job {job_id}")
        run = int(job["target"].partition(":")[2])
        workdir = Path(job["workdir"]).resolve()
        source = workdir / "geometry_refinement" / "refined.expt"
        if not source.is_file():
            try:
                with (workdir / LOG_FILE).open(errors="replace") as log:
                    for line in log:
                        _, marker, name = line.partition(
                            "Refined reference geometry saved to "
                        )
                        if marker:
                            candidate = (workdir / name.strip().strip("\"'")).resolve()
                            if (
                                candidate.is_relative_to(workdir)
                                and candidate.suffix == ".expt"
                                and candidate.is_file()
                            ):
                                source = candidate
            except OSError:
                pass
        source = source.resolve()
        return run, source if source.is_relative_to(
            workdir
        ) and source.is_file() else None

    def geometry_values(path: Path) -> GeometryValues:
        geometry = read_refined(path)
        return GeometryValues(
            distance=geometry.distance,
            beam_centre_fast=geometry.beam_centre[0],
            beam_centre_slow=geometry.beam_centre[1],
            tilt_deg=geometry.tilt_deg,
        )

    @api.get("/jobs/{job_id}/geometry")
    def job_geometry(job_id: int) -> JobGeometry | None:
        run, source = refined_geometry_job(job_id)
        if source is None:
            return None
        try:
            refined = geometry_values(source)
        except GeometryError as e:
            raise _invalid(str(e)) from e
        path = engine.config.geometry_for(run)
        try:
            current = geometry_values(path) if path else None
        except GeometryError:
            current = None
        return JobGeometry(
            base_hash=base_hash(),
            run=run,
            current_path=str(path) if path else None,
            current=current,
            refined_path=str(source),
            refined=refined,
        )

    @api.post("/geometry/jobs/{job_id}/apply/preview")
    def geometry_apply_preview(job_id: int, body: ApplyGeometryBody) -> Preview:
        run, source = refined_geometry_job(job_id)
        if source is None:
            raise _invalid(f"Job {job_id} has no refined geometry")
        if body.start < 0 or (body.end is not None and body.end < body.start):
            raise _invalid("Enter a valid run range")
        if body.base_hash != base_hash():
            raise HTTPException(409, ["The config changed. Reload and try again."])
        try:
            read_refined(source)
        except GeometryError as e:
            raise _invalid(str(e)) from e
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest()[:16]
        copy = (
            engine.config.visit.proc_path()
            / "geometry"
            / f"geometry_run{run:07d}_job{job_id}_{digest}.expt"
        )
        copy.parent.mkdir(parents=True, exist_ok=True)
        if not copy.is_file() or copy.read_bytes() != data:
            with tempfile.NamedTemporaryFile(
                dir=copy.parent, delete=False
            ) as temporary:
                staged = Path(temporary.name)
                try:
                    temporary.write(data)
                    temporary.close()
                    staged.chmod(0o644)
                    staged.replace(copy)
                finally:
                    staged.unlink(missing_ok=True)
        current = [
            (k, str(v)) for k, v in range_table(engine.config, "geometry").items()
        ]
        try:
            edit = set_range_table(
                "geometry", split_ranges(current, body.start, body.end, str(copy))
            )
        except EditError as e:
            raise _invalid(e.problems) from e
        span = (
            f"{body.start}-{body.end}"
            if body.end is not None
            else f"{body.start} onwards"
        )
        return preview(
            edit,
            f"Use refined geometry from run {run} (job {job_id}) for runs {span}",
            body.base_hash,
        )

    # Approaches

    @api.get("/config/approaches")
    def approaches() -> ApproachesPage:
        cfg = engine.config
        text, hash_ = engine.editor.read()
        try:
            doc = load_doc(text)
            # Each approach's own entry in the file, whose params the edit
            # form shows (the resolved ones include what it inherits)
            in_file = {
                stage: dict(
                    ((doc.get("approaches") or {}).get(stage) or {}).get("available")
                    or {}
                )
                for stage in STAGES
            }
        except Exception:  # noqa: BLE001
            in_file = {stage: {} for stage in STAGES}

        def params_yaml(params: Any) -> str:
            if not params or not isinstance(params, dict):
                return ""
            plain = json.loads(json.dumps(params))  # ruamel types to plain ones
            return yaml.safe_dump(plain, default_flow_style=False).strip()

        stages = []
        for stage in STAGES:
            sa = cfg.approaches[stage]
            items = [
                ApproachRow(
                    name=name,
                    note=a.note,
                    retired=a.retired,
                    fingerprint=a.fingerprint(),
                    extends=a.extends,
                    script=a.script,
                    series_repeat=a.series_repeat,
                    group_labels=a.group_labels,
                    requires_pdb=a.requires_pdb,
                    params_yaml=params_yaml(a.params),
                    own_params_yaml=params_yaml(
                        (in_file[stage].get(name) or {}).get("params")
                        if name in in_file[stage]
                        else a.params
                    ),
                    in_file=name in in_file[stage],
                    builtin=name in BUILTIN_APPROACHES.get(stage, {}),
                    own_script=name in in_file[stage] and a.extends is None,
                    usage=ApproachUsage(**approach_usage(cfg, engine.db, stage, name)),
                )
                for name, a in sa.available.items()
            ]
            stages.append(
                StageApproachesOut(stage=stage, current=sa.current, items=items)
            )
        return ApproachesPage(base_hash=hash_, stages=stages)

    @api.post("/config/approaches/current/preview")
    def approach_current_preview(body: CurrentApproachBody) -> Preview:
        stage, name = body.stage, body.name
        if stage not in STAGES or name not in engine.config.approaches[stage].available:
            raise _invalid(f"Unknown {stage} approach {name!r}")
        if engine.config.approaches[stage].available[name].retired:
            raise _invalid(f"{stage} approach {name!r} is retired")
        return preview(
            set_current_approach(stage, name),
            f"Make {name} the current {stage} approach",
            body.base_hash,
        )

    @api.post("/config/approaches/preview")
    def approach_preview(body: ApproachBody) -> Preview:
        stage = body.stage
        if stage not in STAGES:
            raise _invalid(f"Unknown stage {stage!r}")
        original = body.original or None
        name = body.name.strip()
        try:
            params = yaml.safe_load(body.params or "") or {}
        except yaml.YAMLError as e:
            raise _invalid(f"Params are not valid YAML: {e}") from e
        if not isinstance(params, dict):
            raise _invalid("Params must be a mapping, e.g. `nproc: 16`")
        values: dict[str, Any] = {"params": params}
        if body.note is not None:
            values["note"] = body.note
        if "extends" in body.model_fields_set:
            values["extends"] = body.extends or None
        repeat = body.series_repeat.strip()
        try:
            values["series_repeat"] = int(repeat) if repeat else None
        except ValueError as e:
            raise _invalid("Series repeat must be a whole number") from e
        values["group_labels"] = split_list(body.group_labels) or None
        if original is None and not values.get("extends"):
            raise _invalid("A new approach must extend an existing one")
        if original is not None and original != name:
            usage = approach_usage(engine.config, engine.db, stage, original)
            if usage["jobs"] or usage["datasets"] or usage["extends"]:
                raise _invalid(
                    f"{original!r} has results or is referenced in the config, so it can't "
                    "be renamed. Make a new approach instead."
                )
        try:
            edits = [set_approach(stage, name, values, original)]
        except EditError as e:
            raise _invalid(e.problems) from e
        if body.make_current:
            edits.append(set_current_approach(stage, name))

        def combined(doc: Any) -> None:
            for e in edits:
                e(doc)

        verb = "Add" if original is None else "Edit"
        message = f"{verb} {stage} approach {name}" + (
            " and make it current" if body.make_current else ""
        )
        return preview(combined, message, body.base_hash)

    @api.post("/config/approaches/note")
    def approach_note(body: ApproachNoteBody, request: Request) -> Committed:
        """Set an approach's note: what it's for. Not in its fingerprint, so
        it's saved straight away (see _save_note)."""
        if body.stage not in STAGES:
            raise _invalid(f"Unknown stage {body.stage!r}")
        return _save_note(
            engine,
            set_approach_note(body.stage, body.name, body.note),
            f"Note on {body.stage} approach {body.name}",
            who(request, body.who),
        )

    @api.post("/config/approaches/move/preview")
    def approach_move_preview(body: MoveDatasetsBody) -> Preview:
        """Every dataset using approach `name` for `stage` uses `to` instead,
        or with no `to`, follows the stage's current approach."""
        if body.stage not in STAGES:
            raise _invalid(f"Unknown stage {body.stage!r}")
        if body.to is not None and (
            body.to not in engine.config.approaches[body.stage].available
        ):
            raise _invalid(f"Unknown {body.stage} approach {body.to!r}")
        return preview(
            move_datasets(body.stage, body.name, body.to),
            f"Move the datasets using {body.stage} approach {body.name} to "
            f"{body.to or 'the default'}",
            body.base_hash,
        )

    @api.post("/config/approaches/retire/preview")
    def approach_retire_preview(body: RetireApproachBody) -> Preview:
        stage, name = body.stage, body.name
        if stage not in STAGES or name not in engine.config.approaches[stage].available:
            raise _invalid(f"Unknown {stage} approach {name!r}")
        verb = "Retire" if body.retired else "Restore"
        result = preview(
            retire_approach(stage, name, body.retired),
            f"{verb} {stage} approach {name}",
            body.base_hash,
        )
        if body.retired:
            result.notes.append("Existing selections and job results are preserved.")
        return result

    @api.post("/config/approaches/delete/preview")
    def approach_delete_preview(body: DeleteApproachBody) -> Preview:
        stage, name = body.stage, body.name
        with engine.lock:
            if (
                stage not in STAGES
                or name not in engine.config.approaches[stage].available
            ):
                raise _invalid(f"Unknown {stage} approach {name!r}")
            if name in BUILTIN_APPROACHES.get(stage, {}):
                raise _invalid("Built-in approaches can be retired")
            usage = ApproachUsage(
                **approach_usage(engine.config, engine.db, stage, name)
            )
            jobs = engine.db.jobs(stage=stage, approach=name)
            targets = sorted({job["target"] for job in jobs})
            summary = (
                f"{len(jobs)} jobs across {len(targets)} targets"
                + (f" ({', '.join(targets[:20])})" if targets else "")
                + (
                    f" and {len(targets) - 20} more targets"
                    if len(targets) > 20
                    else ""
                )
            )
            references = []
            if usage.current:
                references.append(f"current {stage} approach")
            if usage.datasets:
                references.append(f"datasets {', '.join(usage.datasets)}")
            if usage.extends:
                references.append(f"extended by {', '.join(usage.extends)}")
            if references:
                raise _invalid(
                    [
                        f"Move references before deleting {name} ({', '.join(references)}).",
                        summary,
                    ]
                )
            result = preview(
                delete_approach(stage, name),
                f"Delete {stage} approach {name}",
                body.base_hash,
            )
            result.notes.append(summary)
            active = sum(job["state"] in ACTIVE_STATES for job in jobs)
            if active:
                result.notes.append(
                    f"Deleting the jobs also cancels {active} active jobs."
                )
            job_ids = {job["id"] for job in jobs}
            consumers = {
                "integrate": ("reduce", "integrate_jobs"),
                "xes": ("xes_reduce", "xes_jobs"),
                "reduce": ("downstream", "reduce_job"),
            }.get(stage)
            if job_ids and consumers:
                consumer_stage, input_key = consumers
                dependent_jobs = 0
                for job in engine.db.jobs(stage=consumer_stage):
                    inputs = (job["inputs"] or {}).get(input_key)
                    upstream = [inputs] if input_key == "reduce_job" else inputs or []
                    if job_ids.intersection(upstream):
                        dependent_jobs += 1
                if dependent_jobs:
                    result.notes.append(
                        f"{dependent_jobs} {consumer_stage} jobs used these results. "
                        "Their job history and output directories are kept."
                    )
            if jobs:
                result.delete_approach = ApproachDeletion(
                    stage=stage, name=name, job_ids=sorted(job_ids)
                )
                proc = engine.config.visit.proc_path().resolve()
                result.delete_outputs = [
                    f"{job_stage}: {path.relative_to(proc)}"
                    for job_stage, path in _job_output_dirs(engine, jobs)
                ]
            return result

    # Raw YAML

    @api.get("/config/raw")
    def raw() -> RawConfig:
        text, hash_ = engine.editor.read()
        source = engine.config.source
        return RawConfig(
            source=str(source) if source else None, text=text, base_hash=hash_
        )

    @api.post("/config/raw/preview")
    def raw_preview(body: RawBody) -> Preview:
        return preview(body.text, body.message or "Edit config file", body.base_hash)
