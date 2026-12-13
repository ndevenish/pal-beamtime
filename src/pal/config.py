"""Configuration: the human-edited, git-tracked description of the experiment."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .approaches import BUILTIN_APPROACHES, BUILTIN_CURRENT
from .crystal import cell_parameters, check_symmetry, override_space_group
from .ranges import RangeMap, RunRange, parse_run_list

STAGES = (
    "characterise",
    "integrate",
    "reduce",
    "downstream",
    "xes",
    "xes_reduce",
    "xes_calibrate",
)
# A run marked frozen is never reprocessed, like any marked run, but its last
# finished integrate still goes into its datasets' reduce, whatever it was made
# with: for old chips that shouldn't be redone with new approaches
FROZEN = "frozen"
# A run marked hidden counts as bad like any marked run, but is also left out
# of the run lists in the UI (shown only with an explicit "show hidden")
HIDDEN = "hidden"

Stage = Literal[
    "characterise",
    "integrate",
    "reduce",
    "downstream",
    "xes",
    "xes_reduce",
    "xes_calibrate",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VisitConfig(Strict):
    name: str
    root: Path
    raw_data: Path = Path("raw_data")
    proc: Path = Path("proc")
    # Where per-image results are written for ssx-live. Relative to root.
    hitfind_results: Path | None = Path("processed/hitfind_results")
    start: str | None = None
    end: str | None = None

    def raw_path(self) -> Path:
        return self.root / self.raw_data

    def proc_path(self) -> Path:
        return self.root / self.proc

    def hitfind_path(self) -> Path | None:
        return self.root / self.hitfind_results if self.hitfind_results else None


class ServerConfig(Strict):
    db: Path = Path("pal.sqlite")
    host: str = "127.0.0.1"
    port: int = 8000
    scan_interval: float = 10.0
    schedule_interval: float = 10.0
    # Watch the data directories for new and growing files. Turn it off once
    # the visit is over: nothing is scanned any more (so nothing new becomes
    # ready, and auto-annotations end), but processing goes on.
    watch: bool = True
    # Lock the runs' metadata once the visit's runs are settled: no annotating,
    # marking or (un)confirming, and no auto-annotation; processing goes on.
    runs_locked: bool = False
    # Commit config edits made in the web UI to git (the file must be in a repo)
    config_git_commit: bool = False


class DetectorConfig(Strict):
    # This detector's data directory, relative to visit.root (or absolute);
    # default visit.raw_data. Detectors share run numbers across directories.
    raw_data: Path | None = None
    # Glob relative to the detector's data directory
    glob: str
    # Regex applied to the path relative to that directory; must have a `run` group
    run_regex: str = r"^(?P<run>\d+)/"
    # rayonix: h5 content check and NeXus generation; jungfrau: the XES
    # stages (`xes` section) read its files; generic: stat only
    kind: Literal["rayonix", "jungfrau", "generic"] = "generic"
    # process: this detector's files feed the integrate stage and must be ready
    # for a run to be ready. track: only recorded.
    role: Literal["process", "track"] = "track"

    @field_validator("run_regex")
    @classmethod
    def _has_run_group(cls, value: str) -> str:
        if "(?P<run>" not in value:
            raise ValueError("run_regex must contain a (?P<run>...) group")
        re.compile(value)
        return value


class ReadinessConfig(Strict):
    # File size and mtime unchanged for this long...
    stable_seconds: float = 60
    # ...and either a later run exists, or it has been stable for this long.
    # Not for Rayonix or Jungfrau files under content_check: their superblock says.
    lone_stable_seconds: float = 600
    # Once stable, check a Rayonix or Jungfrau h5's superblock says its writer
    # closed it and it is all present, then open it and read the last frame
    content_check: bool = True
    # HDF5 path (formatted with run) holding the expected frame count, if known
    expected_frames_path: str | None = None
    # A Jungfrau file is expected to have its run's Rayonix frame count, give
    # or take this many (the detectors stop separately)
    jungfrau_frame_tolerance: int = 2


class NexusConfig(Strict):
    enabled: bool = True
    # beside_raw: write next to the h5 (relative link); proc: under proc/nexus
    location: Literal["beside_raw", "proc"] = "beside_raw"
    # Measured sample-detector distance in mm, by run range. Jobs give it to
    # dials.import in place of the file's own value, and it is written into
    # a run's .nxs when pal makes it (once; see pipeline.NexusTarget). Once
    # set, a run no range covers can't be processed. A refined reference
    # geometry still overrides it.
    distance: dict[str, float] = {}

    @field_validator("distance", mode="before")
    @classmethod
    def _keys_as_text(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(k): v for k, v in value.items()}
        return value

    @field_validator("distance")
    @classmethod
    def _check_ranges(cls, value: dict[str, float]) -> dict[str, float]:
        RangeMap(value)  # raises on bad keys or overlaps
        for key, mm in value.items():
            if mm <= 0:
                raise ValueError(f"distance {key}: must be positive, not {mm}")
        return value


class SoftwareConfig(Strict):
    # Shell lines run at the top of every job (e.g. sourcing a DIALS setup)
    setup: str = ""
    dials_python: str = "dials.python"
    # The quicken binary (../quickening) characterise's quicken approaches run:
    # a command on PATH, or a path, relative to this file's directory if not
    # absolute. One under a target/<something> directory (a build tree, which
    # every rebuild replaces) is copied, once per build, and jobs run the copy
    # (binaries.py).
    quicken: str = "quicken"
    # Python for pal's XES merge helper, defaulting to the server interpreter.
    pal_python: str | None = None


DEFAULT_REQUEST_MEMORY = "20000M"
# What condor_submit accepts for request_memory: MB, or a K/M/G/T suffix
# (optionally with B, any case) counted in 1024s. It rejects KiB/MiB/GiB.
_MEMORY_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([KMGT]B?)?$", re.IGNORECASE)


def _condor_memory(value: Any) -> str:
    if isinstance(value, int | float) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise ValueError(f"request_memory must be a string like 20G, not {value!r}")
    text = value.strip()
    match = _MEMORY_RE.match(text)
    if not match or float(match.group(1)) <= 0:
        raise ValueError(
            f"request_memory {value!r} isn't something HTCondor accepts: use a number "
            "of MB (20000) or a number with K, M, G or T (20G, 20GB). These count in "
            "1024s, so 20G is 20 GiB; HTCondor rejects KiB/MiB/GiB."
        )
    return text


class ClusterResources(Strict):
    """What each stage's jobs ask a cluster for (condor and slurm)."""

    request_cpus: dict[str, int] = {
        "characterise": 4,
        "integrate": 10,
        "reduce": 40,
        "downstream": 4,
        "xes": 8,
        "xes_reduce": 16,
        "xes_calibrate": 8,
    }
    # One value for every stage, or {stage: value}; stages left out get the default
    request_memory: str | dict[Stage, str] = DEFAULT_REQUEST_MEMORY

    @field_validator("request_memory", mode="before")
    @classmethod
    def _check_memory(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {stage: _condor_memory(v) for stage, v in value.items()}
        return _condor_memory(value)

    def memory_for(self, stage: Stage) -> str:
        if isinstance(self.request_memory, str):
            return self.request_memory
        return self.request_memory.get(stage, DEFAULT_REQUEST_MEMORY)

    def memory_mib_for(self, stage: Stage) -> int:
        """memory_for(stage) in MiB (MB as HTCondor and Slurm count them)."""
        match = _MEMORY_RE.match(self.memory_for(stage))
        assert match is not None  # checked by _check_memory
        scale = {"K": 1 / 1024, "M": 1, "G": 1024, "T": 1024**2}
        unit = (match.group(2) or "M")[0].upper()
        return max(1, math.ceil(float(match.group(1)) * scale[unit]))


def _check_host_names(value: list[str]) -> list[str]:
    for host in value:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
            raise ValueError(f"not a host name: {host!r}")
    return value


class CondorConfig(ClusterResources):
    # Execute nodes not to run on, by name with or without the domain
    # (pal-wn1005 or pal-wn1005.sdfarm.kr); added to any `requirements`.
    avoid_hosts: list[str] = []
    extra: dict[str, str] = {}

    @field_validator("avoid_hosts")
    @classmethod
    def _check_hosts(cls, value: list[str]) -> list[str]:
        return _check_host_names(value)

    def requirements(self) -> str | None:
        """The submit file's `requirements`: extra's, and avoid_hosts."""
        parts = (
            [f"({self.extra['requirements']})"] if "requirements" in self.extra else []
        )
        for host in self.avoid_hosts:
            pattern = "^" + host.replace(".", "[.]") + "([.]|$)"
            parts.append(f'!regexp("{pattern}", Machine)')
        return " && ".join(parts) or None


SLURM_API_VERSION_RE = r"v\d+\.\d+\.\d+"


class SlurmConfig(ClusterResources):
    """Jobs submitted through slurmrestd (the Slurm REST API). They run as
    `user`, who must be able to write the processing directory."""

    # slurmrestd's base URL, e.g. https://slurm-rest.example.org:8443
    url: str
    # Sent as X-SLURM-USER-NAME, with the token in token_file (re-read for
    # every request, so a renewed token is picked up) as X-SLURM-USER-TOKEN
    user: str
    token_file: Path
    # The REST API version, e.g. v0.0.44. slurmrestd serves the last three
    # and drops the oldest on each Slurm upgrade, so by default pal uses the
    # newest the server offers (read from its /openapi/v3 once per start).
    api_version: str | None = None
    partition: str | None = None
    account: str | None = None
    qos: str | None = None
    # Wall-time limit in minutes, for every stage or {stage: minutes};
    # null or stages left out: the partition's default
    time_limit: int | dict[Stage, int] | None = None
    # Nodes not to run on (the job's excluded_nodes)
    avoid_hosts: list[str] = []
    # The job's whole environment: like condor's getenv = False, the server's
    # own isn't passed on; software.setup sets up the rest
    environment: dict[str, str] = {"PATH": "/usr/local/bin:/usr/bin:/bin"}
    # Further job description fields, as slurmrestd's job_desc_msg names them
    extra: dict[str, Any] = {}
    # TLS verification: true, false, or a CA bundle's path
    verify: bool | str = True
    # Seconds to wait for slurmrestd
    timeout: float = 30

    @field_validator("avoid_hosts")
    @classmethod
    def _check_hosts(cls, value: list[str]) -> list[str]:
        return _check_host_names(value)

    @field_validator("api_version")
    @classmethod
    def _check_version(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(SLURM_API_VERSION_RE, value):
            raise ValueError(f"api_version must look like v0.0.44, not {value!r}")
        return value

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not re.match(r"https?://", value):
            raise ValueError(f"url must start with https:// or http://: {value!r}")
        return value.rstrip("/")

    def time_limit_for(self, stage: Stage) -> int | None:
        if isinstance(self.time_limit, dict):
            return self.time_limit.get(stage)
        return self.time_limit


BackendKind = Literal["condor", "slurm", "local", "dry-run"]


class BackendConfig(Strict):
    kind: BackendKind = "condor"
    max_in_flight: int = 50
    local_workers: int = 2
    condor: CondorConfig = CondorConfig()
    slurm: SlurmConfig | None = None

    @model_validator(mode="after")
    def _slurm_settings(self) -> BackendConfig:
        if self.kind == "slurm" and self.slurm is None:
            raise ValueError("backend.kind slurm needs a backend.slurm section")
        return self

    def resolve(self, base: Path) -> None:
        """Make slurm.token_file absolute: a relative one is relative to the
        file it is set in (`base`, that file's directory)."""
        if self.slurm is not None:
            token = self.slurm.token_file.expanduser()
            self.slurm.token_file = token if token.is_absolute() else base / token


class FrontendConfig(Strict):
    # Jobs pal runs itself on the server machine, outside the backend
    # (`characterise.cluster: frontend`): started detached, so they survive a
    # server restart and `pal tick` doesn't wait for them, and taken oldest
    # first. They don't count towards backend.max_in_flight.
    max_in_flight: int = 1
    # Threads each one may use; null: the program's own default (all cores)
    nproc: int | None = 8

    @field_validator("max_in_flight", "nproc")
    @classmethod
    def _positive(cls, value: int | None, info: ValidationInfo) -> int | None:
        if value is not None and value < 1:
            raise ValueError(f"{info.field_name} must be at least 1")
        return value


class RabbitMQConfig(Strict):
    enabled: bool = False
    # Prefer url_file: the config file is shown in the web UI, backed up to
    # .pal-config-history/ and maybe git-committed. SecretStr keeps a url
    # written here out of reprs and logs.
    url: SecretStr | None = None
    url_file: Path | None = None
    exchange: str = "amq.topic"

    def amqp_url(self) -> str | None:
        if self.url:
            return self.url.get_secret_value()
        if self.url_file:
            return self.url_file.expanduser().read_text().strip()
        return None


class FeaturesConfig(Strict):
    beamline: str = "pal"
    experiment_type: str = "Serial Fixed"
    dcserver_api: bool = True
    rabbitmq: RabbitMQConfig = RabbitMQConfig()
    file_number_base: int = 0


def sample_sequence(value: str | None) -> str | None:
    """Accept a single protein sequence as letters or a FASTA record."""
    if not value or not value.strip():
        return None
    lines = value.strip().splitlines()
    if lines[0].startswith(">"):
        lines = lines[1:]
    sequence = "".join("".join(lines).split())
    if not re.fullmatch(r"[A-Za-z]+", sequence):
        raise ValueError("Sequence needs one protein sequence in one-letter codes")
    return sequence.upper()


class Sample(Strict):
    name: str
    space_group: str
    unit_cell: list[float]
    pdb: Path | None = None
    # Whether the PDB is passed to the reduce approach as xia2's reference,
    # or kept for downstream (dimple) only.
    pdb_in_reduce: bool = True
    mtz: Path | None = None
    pdb_code: str | None = None
    sequence: str | None = None

    @field_validator("sequence")
    @classmethod
    def _sequence(cls, value: str | None) -> str | None:
        return sample_sequence(value)

    @field_validator("unit_cell")
    @classmethod
    def _cell_length(cls, value: list[float]) -> list[float]:
        if len(value) == 3:
            # Shorthand for a, b, c with right angles
            return [*value, 90.0, 90.0, 90.0]
        if len(value) != 6:
            raise ValueError("unit_cell needs 3 or 6 values")
        return value


class CharacteriseConfig(Strict):
    # Screen each ready run once (hit rate and per-frame values), and for a
    # run with no sample when its job is made, also say which of the
    # candidate samples' cells it has, as a suggestion on the Pending page. A
    # person still confirms.
    enabled: bool = False
    # Candidate samples for the cell decision. null: no cell decision.
    samples: list[str] | None = None
    # Where the jobs run: `backend` (the configured one, e.g. condor) or
    # `frontend` (on the server machine itself; see the `frontend` section)
    cluster: Literal["backend", "frontend"] = "backend"
    # Only for the DIALS approach (default-v1 and those extending it):
    max_images: int = 300  # spread evenly over the run
    index_without_cell: bool = True  # also index with no cell, to see what's there
    # Suggest the best candidate when it indexes at least this fraction of hits...
    min_indexed_fraction: float = 0.05
    # ...unless the runner-up indexes at least this fraction of the best's rate,
    # which flags the run as possibly mixed instead
    mixed_ratio: float = 0.25
    # Backend only: at most this many characterise jobs submitted or running
    # at once from one group of runs (a folded block on the Runs page: consecutive runs
    # with the same chip, or alike in everything else); the rest wait
    # queued. null for no limit beyond backend.max_in_flight.
    max_per_group: int | None = 2
    # Backend only: at most this many characterise jobs submitted or running
    # at once in all; the rest wait queued. null for no limit beyond max_per_group and
    # backend.max_in_flight.
    max_in_flight: int | None = None

    @field_validator("max_images", "max_per_group", "max_in_flight")
    @classmethod
    def _positive(cls, value: int | None, info: ValidationInfo) -> int | None:
        if value is not None and value < 1:
            raise ValueError(f"{info.field_name} must be at least 1")
        return value


class XesConfig(Strict):
    # XES from the Jungfrau (detectors of kind jungfrau) with xes, the von
    # Hamos spectra tool: `xes` makes each run's spectra as soon as its
    # Jungfrau file is stable (it needs no annotation, so it doesn't wait for
    # confirmation), and `xes_reduce` sums each dataset's confirmed runs once
    # every one of them has a current `xes` result.
    enabled: bool = False
    # The xes binary: a command on PATH, or a path, relative to this file's
    # directory if not absolute. One in a cargo target/ directory is copied
    # once per build, and jobs run the copy (binaries.py), as for quicken.
    program: str = "xes"
    # The calibrated xes.toml (from `xes find-rois` + `xes calibrate` on a
    # reference foil run) by run range. Runs no range covers aren't
    # processed.
    # The xes_calibrate stage makes one from a run, which the XES
    # calibration page then applies from a run onwards.
    calibration: dict[str, Path] = {}
    # Combine different calibration groups in energy space.
    merge_calibrations: bool = True
    # Run marks (run_marks) that don't stop XES: a run marked with one is
    # still processed, and counts in its datasets' XES reduces (confirmed or
    # not: marking it was a person's decision about it). Other marks stop
    # XES as they stop everything.
    process_marks: list[str] = ["non-diffracting"]

    @field_validator("calibration", mode="before")
    @classmethod
    def _keys_as_text(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(k): v for k, v in value.items()}
        return value

    @field_validator("calibration")
    @classmethod
    def _no_overlaps(cls, value: dict[str, Path]) -> dict[str, Path]:
        RangeMap(value)  # raises on bad keys or overlaps
        return value


def merge_params(base: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
    """`own` merged over `base`: tables are merged key by key, a list is added
    to the end of the base's list (so `extra_args` add to the inherited ones),
    and anything else replaces the base's value."""
    out = dict(base)
    for key, value in own.items():
        old = out.get(key)
        if isinstance(old, dict) and isinstance(value, dict):
            out[key] = merge_params(old, value)
        elif isinstance(old, list) and isinstance(value, list):
            out[key] = [*old, *value]
        else:
            out[key] = value
    return out


class Approach(Strict):
    # Either a full script, or `extends` another approach of the same stage and
    # overrides some of its fields. Params are merged over the base's
    # (`merge_params`): lists such as `extra_args` add to the base's.
    # `note`: what the approach is for, for people. It isn't inherited and,
    # like `extends`, isn't in the fingerprint, so it changes no results.
    note: str | None = None
    retired: bool = False
    script: str | None = None
    extends: str | None = None
    series_repeat: int | None = None
    group_labels: list[str] | None = None
    requires_pdb: bool = False
    params: dict[str, Any] = {}

    def resolved(self, base: Approach) -> Approach:
        """This approach with unset fields taken from `base`."""
        data = base.model_dump()
        own = self.model_dump(include=self.model_fields_set)
        params = merge_params(base.params, own.pop("params", {}))
        data.update(own)
        data["params"] = params
        data["extends"] = self.extends
        data["note"] = self.note
        data["retired"] = self.retired
        return Approach(**data)

    def fingerprint(self) -> str:
        # `extends` is excluded: the resolved fields are what the job runs
        blob = json.dumps(
            self.model_dump(mode="json", exclude={"extends", "note", "retired"}),
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def groups(self) -> list[dict[str, Any]]:
        if not self.series_repeat:
            return []
        labels = self.group_labels or []
        out = []
        for i in range(self.series_repeat):
            label = labels[i] if i < len(labels) else f"group_{i}"
            out.append({"index": i, "label": label, "dir": f"group_{i}"})
        return out

    def product_labels(self) -> list[str]:
        return ["all", *(g["label"] for g in self.groups())]


class StageApproaches(Strict):
    current: str
    available: dict[str, Approach] = {}

    def selectable(self) -> list[str]:
        return sorted(
            name for name, approach in self.available.items() if not approach.retired
        )


# Stages a dataset can pin an approach for: per run (a run is processed with
# the approach of every dataset it belongs to) and per dataset
DATASET_STAGES = ("integrate", "reduce", "xes", "xes_reduce")
RUN_STAGES = ("integrate", "xes")
# What a dataset is for (DatasetRule.kind): the stages each kind drives
DATASET_KINDS = ("both", "diffraction", "xes")
DIFFRACTION_STAGES = ("integrate", "reduce", "downstream")
XES_STAGES = ("xes", "xes_reduce")
# Keys from before `approaches`, still read: (key, stage)
LEGACY_APPROACH_KEYS = (("approach", "reduce"), ("integrate_approach", "integrate"))


class DatasetRule(Strict):
    space_group: str | None = None
    unit_cell: list[float] | None = None
    # Marks a main experimental target on the Datasets page
    primary: bool = False
    # A note for people, shown on the dataset's card above its buttons; it
    # changes nothing about processing
    note: str | None = None
    sample: str | None = None
    chips: list[str] | None = None
    runs: str | None = None
    tags: list[str] | None = None
    # What the dataset is reduced for: Rayonix diffraction (integrate, reduce
    # and downstream), XES (xes, xes_reduce), or both. A dataset of one kind
    # makes no reduce of the other, and doesn't decide the other's per-run
    # approach for its runs. Confirming a run is the same for every kind.
    kind: Literal["both", "diffraction", "xes"] = "both"
    # The approach of each stage this dataset uses, by stage (DATASET_STAGES);
    # a stage left out follows its current approach
    approaches: dict[str, str] = {}

    @model_validator(mode="before")
    @classmethod
    def _legacy_keys(cls, data: Any) -> Any:
        """`approach` (reduce) and `integrate_approach` go into `approaches`."""
        if not isinstance(data, dict) or not any(
            key in data for key, _ in LEGACY_APPROACH_KEYS
        ):
            return data
        data = dict(data)
        approaches = dict(data.get("approaches") or {})
        for key, stage in LEGACY_APPROACH_KEYS:
            value = data.pop(key, None)
            if value is None:
                continue
            if approaches.get(stage, value) != value:
                raise ValueError(
                    f"{key}: {value} disagrees with approaches.{stage}: "
                    f"{approaches[stage]}"
                )
            approaches[stage] = value
        data["approaches"] = approaches
        return data

    @field_validator("space_group")
    @classmethod
    def _space_group_override(cls, value: str | None) -> str | None:
        return override_space_group(value) if value is not None else None

    @field_validator("unit_cell")
    @classmethod
    def _unit_cell_override(cls, value: list[float] | None) -> list[float] | None:
        return cell_parameters(value) if value is not None else None

    @property
    def overrides_crystal(self) -> bool:
        return self.space_group is not None or self.unit_cell is not None

    def crystal(self, sample: Sample) -> tuple[str, list[float]]:
        return (
            self.space_group or sample.space_group,
            self.unit_cell or sample.unit_cell,
        )

    @field_validator("approaches")
    @classmethod
    def _known_stages(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = set(value) - set(DATASET_STAGES)
        if unknown:
            raise ValueError(
                f"approaches can only be set for {', '.join(DATASET_STAGES)}, "
                f"not {', '.join(sorted(unknown))}"
            )
        return value

    @field_validator("runs")
    @classmethod
    def _valid_runs(cls, value: str | None) -> str | None:
        if value is not None:
            parse_run_list(value)
        return value

    @model_validator(mode="after")
    def _approaches_of_its_kind(self) -> DatasetRule:
        if self.overrides_crystal and not self.uses("integrate"):
            raise ValueError("crystal overrides require a diffraction dataset")
        if self.space_group and self.unit_cell:
            problems = check_symmetry(self.space_group, self.unit_cell)
            if problems:
                raise ValueError("; ".join(problems))
        other = [s for s in self.approaches if not self.uses(s)]
        if other:
            raise ValueError(
                f"a {self.kind} dataset doesn't use the {', '.join(other)} "
                "stage: remove its approach"
            )
        return self

    def uses(self, stage: str) -> bool:
        """Whether the dataset drives a stage, by its kind."""
        if stage in DIFFRACTION_STAGES:
            return self.kind != "xes"
        if stage in XES_STAGES:
            return self.kind != "diffraction"
        return True

    def matches(self, run: int, ann: dict[str, Any]) -> bool:
        if self.sample is not None and ann.get("sample") != self.sample:
            return False
        if self.chips is not None and ann.get("chip") not in self.chips:
            return False
        if self.runs is not None and not any(
            run in r for r in parse_run_list(self.runs)
        ):
            return False
        if self.tags is not None and set(self.tags) != set(ann.get("tags") or []):
            return False
        return True


class Config(Strict):
    visit: VisitConfig
    server: ServerConfig = ServerConfig()
    detectors: dict[str, DetectorConfig]
    readiness: ReadinessConfig = ReadinessConfig()
    nexus: NexusConfig = NexusConfig()
    software: SoftwareConfig = SoftwareConfig()
    backend: BackendConfig = BackendConfig()
    frontend: FrontendConfig = FrontendConfig()
    features: FeaturesConfig = FeaturesConfig()
    samples: dict[str, Sample] = {}
    geometry: dict[str, Path] = {}
    mask: dict[str, Path] = {}
    approaches: dict[str, StageApproaches] = {}
    datasets: dict[str, DatasetRule] = {}
    characterise: CharacteriseConfig = CharacteriseConfig()
    xes: XesConfig = XesConfig()
    # What a run can be marked as, from the Runs page: a marked run is never
    # processed (and isn't pending), whatever the reason. FROZEN and HIDDEN
    # are always available too.
    run_marks: list[str] = ["bad", "non-diffracting"]

    # Not part of the file: where it was loaded from
    source: Path | None = Field(default=None, exclude=True)

    @property
    def marks(self) -> list[str]:
        """The marks a run can be given: run_marks, plus FROZEN and HIDDEN."""
        return [
            *self.run_marks,
            *[m for m in (FROZEN, HIDDEN) if m not in self.run_marks],
        ]

    @field_validator("run_marks")
    @classmethod
    def _check_marks(cls, value: list[str]) -> list[str]:
        for mark in value:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]*", mark):
                raise ValueError(f"not a usable mark: {mark!r}")
        if len(set(value)) != len(value):
            raise ValueError("run_marks has duplicates")
        return value

    @field_validator("geometry", "mask", mode="before")
    @classmethod
    def _keys_as_text(cls, value: Any) -> Any:
        # YAML reads a single-run key such as `2362:` as an integer
        if isinstance(value, dict):
            return {str(k): v for k, v in value.items()}
        return value

    @field_validator("geometry", "mask")
    @classmethod
    def _no_overlaps(cls, value: dict[str, Path]) -> dict[str, Path]:
        RangeMap(value)  # raises on bad keys or overlaps
        return value

    @model_validator(mode="after")
    def _merge_and_check(self) -> Config:
        # Merge built-in approaches under any configured ones
        merged: dict[str, StageApproaches] = {}
        for stage in STAGES:
            builtin = {
                name: Approach(**spec)
                for name, spec in BUILTIN_APPROACHES.get(stage, {}).items()
            }
            configured = self.approaches.get(stage)
            available = {**builtin, **(configured.available if configured else {})}
            available = _resolve_extends(stage, available, builtin)
            current = configured.current if configured else BUILTIN_CURRENT[stage]
            if current not in available:
                raise ValueError(
                    f"Current {stage} approach {current!r} is not defined "
                    f"(have: {', '.join(sorted(available))})"
                )
            merged[stage] = StageApproaches(current=current, available=available)
        unknown = set(self.approaches) - set(STAGES)
        if unknown:
            raise ValueError(f"Unknown approach stages: {', '.join(sorted(unknown))}")
        self.approaches = merged

        for name, rule in self.datasets.items():
            if rule.sample is not None and rule.sample not in self.samples:
                raise ValueError(
                    f"Dataset {name!r} names unknown sample {rule.sample!r}"
                )
            if rule.sample is not None and rule.overrides_crystal:
                problems = check_symmetry(*rule.crystal(self.samples[rule.sample]))
                if problems:
                    raise ValueError(f"Dataset {name!r}: " + "; ".join(problems))
            for stage, approach in rule.approaches.items():
                if approach not in merged[stage].available:
                    raise ValueError(
                        f"Dataset {name!r} names unknown {stage} approach {approach!r}"
                    )
        for key in self.characterise.samples or []:
            if key not in self.samples:
                raise ValueError(f"characterise.samples names unknown sample {key!r}")
        if not any(d.role == "process" for d in self.detectors.values()):
            raise ValueError("At least one detector must have role: process")
        return self

    # Convenience accessors

    def approach(self, stage: str, name: str | None = None) -> tuple[str, Approach]:
        stage_cfg = self.approaches[stage]
        name = name or stage_cfg.current
        return name, stage_cfg.available[name]

    def detector_path(self, name: str) -> Path:
        """The directory a detector's glob and run_regex are relative to."""
        det = self.detectors[name]
        return self.visit.root / det.raw_data if det.raw_data else self.visit.raw_path()

    def data_paths(self) -> list[Path]:
        """Every detector data directory, without repeats."""
        return list(dict.fromkeys(self.detector_path(n) for n in self.detectors))

    def cluster_for(self, stage: str) -> Literal["backend", "frontend"]:
        """Where a stage's jobs run."""
        return self.characterise.cluster if stage == "characterise" else "backend"

    def characterise_candidates(self) -> list[str]:
        """The samples a characterise job decides between; none unless
        `characterise.samples` names them."""
        return list(self.characterise.samples or [])

    def quicken_command(self) -> str:
        """software.quicken, with a relative path made absolute against the
        config file's directory."""
        return self._command(self.software.quicken)

    def xes_command(self) -> str:
        """xes.program, made absolute like software.quicken."""
        return self._command(self.xes.program)

    def pal_python_command(self) -> str:
        return self._command(self.software.pal_python or sys.executable)

    def xes_calibration_for(self, run: int) -> Path | None:
        return RangeMap(self.xes.calibration).get(run)

    def _command(self, value: str) -> str:
        if "/" not in value:
            return value  # a command on PATH
        path = Path(value).expanduser()
        if not path.is_absolute() and self.source is not None:
            path = self.source.parent / path
        return str(path)

    def geometry_for(self, run: int) -> Path | None:
        return RangeMap(self.geometry).get(run)

    def mask_for(self, run: int) -> Path | None:
        return RangeMap(self.mask).get(run)

    def nexus_distance_for(self, run: int) -> float | None:
        return RangeMap(self.nexus.distance).get(run)

    def resolve_paths(self, base: Path) -> None:
        """Make the file paths a person writes absolute: a relative one is
        relative to the config file's directory (`base`), so a config moved
        with its files (`pal export`/`pal import`) still finds them, whatever
        the working directory. visit.root likewise; the data directories under
        it stay relative to it."""

        def absolute(path: Path) -> Path:
            path = path.expanduser()
            return path if path.is_absolute() else base / path

        self.visit.root = absolute(self.visit.root)
        for table in (self.geometry, self.mask, self.xes.calibration):
            for key, path in table.items():
                table[key] = absolute(path)
        for sample in self.samples.values():
            if sample.pdb is not None:
                sample.pdb = absolute(sample.pdb)
            if sample.mtz is not None:
                sample.mtz = absolute(sample.mtz)

    def db_path(self) -> Path:
        base = self.source.parent if self.source else Path.cwd()
        return self.server.db if self.server.db.is_absolute() else base / self.server.db

    def config_dir(self) -> Path:
        return self.source.parent if self.source else Path.cwd()

    def file_warnings(self) -> list[str]:
        """Problems that are not fatal to loading, but should be fixed."""
        problems: list[str] = []
        for name in self.detectors:
            path = self.detector_path(name)
            if not path.is_dir():
                problems.append(f"{name}: data directory does not exist: {path}")
        for kind, table in (
            ("geometry", self.geometry),
            ("mask", self.mask),
            ("xes calibration", self.xes.calibration),
        ):
            for key, path in table.items():
                if not path.is_file():
                    problems.append(f"{kind} {key}: file not found: {path}")
        for key, sample in self.samples.items():
            for attr in ("pdb", "mtz"):
                path = getattr(sample, attr)
                if path is not None and not path.is_file():
                    problems.append(f"sample {key}: {attr} not found: {path}")
            problems.extend(
                f"sample {key}: {p}"
                for p in check_symmetry(sample.space_group, sample.unit_cell)
            )
        for name, (_, approach) in (
            (f"{s}/{n}", (n, a))
            for s in STAGES
            for n, a in self.approaches[s].available.items()
        ):
            if approach.requires_pdb and not any(s.pdb for s in self.samples.values()):
                problems.append(
                    f"approach {name} needs a sample pdb, but no sample has one"
                )
        return problems


def _resolve_extends(
    stage: str, available: dict[str, Approach], builtin: dict[str, Approach]
) -> dict[str, Approach]:
    resolved: dict[str, Approach] = {}

    def resolve(name: str, seen: tuple[str, ...]) -> Approach:
        if name in resolved:
            return resolved[name]
        approach = available[name]
        if approach.extends is None:
            if approach.script is None:
                raise ValueError(f"{stage} approach {name!r} needs script or extends")
            out = approach
        else:
            base_name = approach.extends
            if base_name == name:
                # Extending a built-in of the same name: use the built-in itself
                if name not in builtin:
                    raise ValueError(f"{stage} approach {name!r} extends itself")
                base = builtin[name]
            elif base_name in seen:
                raise ValueError(
                    f"{stage} approaches extend in a loop: {' -> '.join((*seen, base_name))}"
                )
            elif base_name in available:
                base = resolve(base_name, (*seen, name))
            else:
                raise ValueError(
                    f"{stage} approach {name!r} extends unknown approach {base_name!r}"
                )
            out = approach.resolved(base)
        resolved[name] = out
        return out

    for name in available:
        resolve(name, (name,))
    return resolved


def config_from_text(text: str, source: Path | None = None) -> Config:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError("The config file must be a mapping of sections")
    config = Config(**data)
    config.source = source.resolve() if source else None
    if config.source is not None:
        config.backend.resolve(config.source.parent)
        config.resolve_paths(config.source.parent)
    return config


def load_config(path: Path | str) -> Config:
    path = Path(path)
    return config_from_text(path.read_text(), path)


def describe_range_keys(table: dict[str, Path]) -> list[str]:
    return [str(RunRange.parse(k)) for k in table]
