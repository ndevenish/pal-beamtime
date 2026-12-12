"""Turn plans into job directories, run them on a backend, and collect results."""

from __future__ import annotations

import codecs
import fnmatch
import json
import logging
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from textwrap import fill
from typing import Any, Protocol

import httpx
from jinja2 import Environment, StrictUndefined

from .approaches import XES_MIXED_REDUCE
from .config import Config
from .db import STARTED_FILE, Database
from .pipeline import Plan, parse_target, product_dir
from .xes import CALIBRATION_FILE, calibration_stats, xes_stats

logger = logging.getLogger(__name__)

JOBTOOLS = Path(__file__).parent / "jobtools"
EXIT_FILE = ".exit_code"

_env = Environment(undefined=StrictUndefined, keep_trailing_newline=True)
_env.filters["shell_quote"] = shlex.quote


# Every line a job prints gets this prefix (ISO local time, to the second),
# added by run.sh as the line arrives (see WRAPPER).
LINE_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"
JOB_SCRIPT = "job.sh"


def render_script(config: Config, plan: Plan) -> str:
    """The job's own script (job.sh): software setup and the approach."""
    template = plan.approach.script
    if template is None:
        raise ValueError(f"approach for {plan.target} has no script")
    if plan.stage == "xes_reduce" and "calibration_groups" in plan.context:
        template = XES_MIXED_REDUCE
    context = plan.context
    prelude = ""
    if plan.stage == "reduce" and context.get("skip_symmetry_reference"):
        # The PDB stays in the recorded context for downstream fitting; the
        # reduce itself runs without its reference.
        context = dict(context)
        context["sample"] = {**context["sample"], "pdb": None}
    if plan.stage == "reduce" and (group := context.get("space_group_override")):
        sources = context["input_dirs"]
        staging = plan.workdir(config) / "symmetry-inputs"
        command = [
            context["dials_python"],
            "reduce_symmetry.py",
            group,
            str(staging),
            *sources,
        ]
        # xia2 can skip symmetry analysis for some lattices. Supply the
        # requested group both in the models and to cosym when it runs.
        force = shlex.quote(f"symmetry.space_group={group}")
        prelude = (
            f"{shlex.join(command)}\n"
            f'xia2.ssx_reduce() {{ command xia2.ssx_reduce "$@" {force}; }}'
        )
        context = {
            **context,
            "input_dirs": [str(staging / str(i)) for i in range(len(sources))],
        }
        if context.get("skip_symmetry_reference"):
            reason = context.get("reference_note", "its space group differs")
            prelude += (
                f"\necho 'Omitting the reference during reduction because {reason}.'"
            )
    body = _env.from_string(template).render(**context, params=plan.approach.params)
    if prelude:
        # Put the prelude after the module switch used by bundled approaches.
        first, _, rest = body.strip().partition("\n")
        body = (
            f"{first}\n{prelude}\n{rest}"
            if first.startswith("module load ")
            else f"{prelude}\n{body}"
        )
    setup = config.software.setup.strip()
    return "\n".join(
        [
            "#!/bin/bash",
            *_header(plan),
            "set -euo pipefail",
            'cd "$(dirname "$0")"',
            setup,
            body.strip(),
            "",
        ]
    )


def _header(plan: Plan) -> list[str]:
    return [
        f"# pal job: {plan.stage} {plan.target} approach={plan.approach_name}",
        f"# input hash: {plan.input_hash}",
    ]


def render_wrapper(plan: Plan) -> str:
    """run.sh, what every backend runs: job.sh with each output line
    timestamped, writing the start time and then the exit code. The exit
    code is job.sh's; it is written once all its output is in the log."""
    return "\n".join(
        [
            "#!/bin/bash",
            *_header(plan),
            f"# Runs {JOB_SCRIPT}, timestamping each line it prints",
            'cd "$(dirname "$0")"',
            f"trap 'echo $? > {EXIT_FILE}' EXIT",
            f"date +%s > {STARTED_FILE}",
            f"bash {JOB_SCRIPT} 2>&1 |",
            f"    awk '{{ print strftime(\"{LINE_TIME_FORMAT}\"), $0; fflush() }}'",
            'exit "${PIPESTATUS[0]}"',
            "",
        ]
    )


def create_job(
    config: Config, db: Database, plan: Plan, requested_by: str | None = None
) -> int:
    workdir = plan.workdir(config)
    return db.create_job(
        stage=plan.stage,
        target=plan.target,
        approach=plan.approach_name,
        fingerprint=plan.fingerprint,
        input_hash=plan.input_hash,
        inputs={**plan.inputs, "context": plan.context},
        workdir=str(workdir),
        requested_by=requested_by,
    )


def prepare_workdir(
    config: Config, plan: Plan, job_id: int, db: Database | None = None
) -> Path:
    """Make the job's directory. If one with the same inputs is there (a
    retry, or a forced rerun), it is kept under another name, and given a
    `db`, the jobs that ran in it are pointed there, so their logs and
    results stay readable."""
    workdir = plan.workdir(config)
    if workdir.exists():
        attempt = workdir.with_name(f"{workdir.name}.attempt-{int(time.time())}")
        shutil.move(str(workdir), str(attempt))
        if db is not None:
            db.move_workdir(str(workdir), str(attempt), but=job_id)
    workdir.mkdir(parents=True)
    if plan.stage == "downstream":
        sample = plan.context["sample"]
        if sequence := sample.get("sequence"):
            (workdir / "sample.fasta").write_text(
                f">{sample['key']}\n{fill(sequence, width=70)}\n"
            )
    (workdir / JOB_SCRIPT).write_text(render_script(config, plan))
    script = workdir / "run.sh"
    script.write_text(render_wrapper(plan))
    script.chmod(0o755)
    for tool in JOBTOOLS.glob("*.py"):
        shutil.copy(tool, workdir / tool.name)
    (workdir / "job.json").write_text(
        json.dumps(
            {
                "job_id": job_id,
                "stage": plan.stage,
                "target": plan.target,
                "approach": plan.approach_name,
                "input_hash": plan.input_hash,
                "context": plan.context,
            },
            indent=2,
            default=str,
        )
    )
    return workdir


def read_exit_code(workdir: Path) -> int | None:
    path = workdir / EXIT_FILE
    if not path.is_file():
        return None
    try:
        return int(path.read_text().strip())
    except ValueError:
        return None


# Backends


class Backend(Protocol):
    name: str

    def submit(self, job: dict, workdir: Path) -> str: ...

    def poll(self, jobs: list[dict]) -> dict[int, tuple[str, str | None]]:
        """Map job id -> (state, message) for jobs that are not finished.

        Completion is detected separately from the exit-code file."""
        ...

    def cancel(self, job: dict) -> None: ...


class DryRunBackend:
    """Accepts jobs and never runs them. For trying the UI safely."""

    name = "dry-run"

    def submit(self, job: dict, workdir: Path) -> str:
        return f"dry-{job['id']}"

    def poll(self, jobs: list[dict]) -> dict[int, tuple[str, str | None]]:
        return {j["id"]: ("submitted", "dry run: not executed") for j in jobs}

    def cancel(self, job: dict) -> None:
        pass


class LocalBackend:
    """Runs jobs as local subprocesses. For development and small setups."""

    name = "local"

    def __init__(self, workers: int):
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="pal-job"
        )
        self._futures: dict[int, Future] = {}
        self._procs: dict[int, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def _run(self, job_id: int, workdir: Path) -> int:
        with (workdir / "job.log").open("wb") as log:
            proc = subprocess.Popen(
                ["bash", str(workdir / "run.sh")], stdout=log, stderr=subprocess.STDOUT
            )
            with self._lock:
                self._procs[job_id] = proc
            code = proc.wait()
        with self._lock:
            self._procs.pop(job_id, None)
        if read_exit_code(workdir) is None:
            # Killed before the trap could run
            (workdir / EXIT_FILE).write_text(str(code))
        return code

    def submit(self, job: dict, workdir: Path) -> str:
        self._futures[job["id"]] = self._pool.submit(self._run, job["id"], workdir)
        return f"local-{job['id']}"

    def poll(self, jobs: list[dict]) -> dict[int, tuple[str, str | None]]:
        out: dict[int, tuple[str, str | None]] = {}
        for job in jobs:
            future = self._futures.get(job["id"])
            if future is None:
                out[job["id"]] = ("lost", "not running in this server process")
            elif future.running() or future.done():
                out[job["id"]] = ("running", None)
            else:
                out[job["id"]] = ("submitted", None)
        return out

    def cancel(self, job: dict) -> None:
        future = self._futures.get(job["id"])
        if future:
            future.cancel()
        with self._lock:
            proc = self._procs.get(job["id"])
        if proc:
            proc.terminate()


def _proc_start_time(pid: int) -> int | None:
    """A live process's start time (clock ticks since boot, from
    /proc/PID/stat), or None if there's no such process or it has exited
    (a zombie). With the pid, it names the process: pids are reused."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # The command name, in parentheses, may itself contain spaces
    fields = stat[stat.rindex(")") + 2 :].split()
    if fields[0] == "Z":
        return None
    return int(fields[19])


class DetachedBackend:
    """Runs jobs on this machine as detached processes, in their own session,
    so they outlive the pal process that started them (a server restart, or
    `pal tick`). The backend id is `host:pid:start`; any pal process on the
    same host can follow or cancel the job from it."""

    name = "frontend"

    def __init__(self) -> None:
        self.host = socket.gethostname()
        # Started by this process: reaped here, so they don't linger as zombies
        self._procs: dict[int, subprocess.Popen] = {}

    def submit(self, job: dict, workdir: Path) -> str:
        with (workdir / "job.log").open("wb") as log:
            proc = subprocess.Popen(
                ["bash", str(workdir / "run.sh")],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self._procs[job["id"]] = proc
        start = _proc_start_time(proc.pid)
        return f"{self.host}:{proc.pid}:{start}"

    def _parse(self, job: dict) -> tuple[str, int, int | None] | None:
        try:
            host, pid, start = (job.get("backend_id") or "").rsplit(":", 2)
            return host, int(pid), None if start == "None" else int(start)
        except ValueError:
            return None

    def _alive(self, pid: int, start: int | None) -> bool:
        now = _proc_start_time(pid)
        return now is not None and (start is None or now == start)

    def poll(self, jobs: list[dict]) -> dict[int, tuple[str, str | None]]:
        out: dict[int, tuple[str, str | None]] = {}
        for job in jobs:
            proc = self._procs.get(job["id"])
            if proc is not None:
                if proc.poll() is None:
                    out[job["id"]] = ("running", None)
                    continue
                del self._procs[job["id"]]
                workdir = Path(job["workdir"])
                if read_exit_code(workdir) is None:
                    # Killed before the trap could run
                    (workdir / EXIT_FILE).write_text(str(proc.returncode))
                out[job["id"]] = ("lost", "its process ended without an exit code")
                continue
            parsed = self._parse(job)
            if parsed is None:
                out[job["id"]] = ("lost", f"bad runner id {job.get('backend_id')!r}")
            elif parsed[0] != self.host:
                # Only a pal process on that machine can see it
                out[job["id"]] = ("running", f"on {parsed[0]}")
            elif self._alive(parsed[1], parsed[2]):
                out[job["id"]] = ("running", None)
            else:
                out[job["id"]] = ("lost", "its process ended without an exit code")
        return out

    def cancel(self, job: dict) -> None:
        parsed = self._parse(job)
        if parsed is None or parsed[0] != self.host:
            return
        _, pid, start = parsed
        if self._alive(pid, start):
            # Its own session and process group: the job's children too
            try:
                os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass


class CondorBackend:
    name = "condor"

    _CONDOR_STATE = {
        1: "submitted",
        2: "running",
        3: "cancelled",
        4: "running",
        5: "held",
        6: "running",
        7: "held",
    }

    def __init__(self, config: Config):
        self.config = config.backend.condor

    def reconfigure(self, config: Config) -> None:
        """Use a reloaded config's condor settings for later submissions."""
        self.config = config.backend.condor

    def submit(self, job: dict, workdir: Path) -> str:
        cpus = self.config.request_cpus.get(job["stage"], 4)
        _, name = parse_target(job["target"])
        lines = {
            "executable": str(workdir / "run.sh"),
            "initialdir": str(workdir),
            "output": "job.log",
            "error": "job.log",
            "log": "condor.log",
            # Not the server's environment: it is whatever shell started pal,
            # with its own modules loaded (and SHELL), which then makes
            # `module load` in software.setup a no-op or the wrong init.
            # The job sets up everything it needs via software.setup.
            "getenv": "False",
            "request_cpus": str(cpus),
            "request_memory": self.config.memory_for(job["stage"]),
            "batch_name": f"pal-{job['stage']}-{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}",
            **self.config.extra,
        }
        if requirements := self.config.requirements():
            lines["requirements"] = requirements
        sub = workdir / "job.sub"
        sub.write_text("".join(f"{k} = {v}\n" for k, v in lines.items()) + "queue\n")
        result = subprocess.run(
            ["condor_submit", "-terse", str(sub)],
            capture_output=True,
            text=True,
            check=True,
        )
        # -terse prints "123.0 - 123.0"
        return result.stdout.split()[0]

    def poll(self, jobs: list[dict]) -> dict[int, tuple[str, str | None]]:
        if not jobs:
            return {}
        clusters = {
            j["backend_id"].split(".")[0]: j for j in jobs if j.get("backend_id")
        }
        constraint = " || ".join(f"ClusterId == {c}" for c in clusters)
        result = subprocess.run(
            [
                "condor_q",
                "-json",
                "-attributes",
                "ClusterId,JobStatus,HoldReason",
                "-constraint",
                constraint,
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            logger.warning("condor_q failed: %s", result.stderr.strip())
            return {}
        seen = {}
        if result.stdout.strip():
            for ad in json.loads(result.stdout):
                seen[str(ad["ClusterId"])] = ad
        out: dict[int, tuple[str, str | None]] = {}
        for cluster, job in clusters.items():
            ad = seen.get(cluster)
            if ad is None:
                out[job["id"]] = (
                    "lost",
                    "left the condor queue without writing an exit code",
                )
            else:
                state = self._CONDOR_STATE.get(ad.get("JobStatus"), "running")
                out[job["id"]] = (state, ad.get("HoldReason"))
        return out

    def boost_priority(self, job: dict) -> None:
        result = self._queue_command(["condor_prio", "+10", job["backend_id"]])
        # HTCondor 8.8 reports per-job failures on stderr and still exits zero.
        if "Couldn't retrieve current priority" in result.stderr or (
            "Couldn't set new priority" in result.stderr
        ):
            raise RuntimeError(f"condor_prio failed: {result.stderr.strip()}")

    def remove_idle(self, job: dict) -> None:
        cluster, proc = map(int, job["backend_id"].split("."))
        # Apply the idle check at the schedd in the removal itself. A separate
        # condor_q check could race with the job starting.
        constraint = (
            f"ClusterId == {cluster} && ProcId == {proc} && JobStatus == 1"
            " && NumJobStarts == 0 && (NumShadowStarts =?= UNDEFINED || NumShadowStarts == 0)"
        )
        reply = self._queue_command(["condor_rm", "-constraint", constraint])
        # Some versions return zero even when the constraint matched no jobs.
        if "marked for removal" not in reply.stdout:
            raise RuntimeError(
                "HTCondor did not confirm removal of a never-started idle job"
            )

    @staticmethod
    def _queue_command(args: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"{args[0]} failed: {e}") from e
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"{args[0]} failed: {detail or result.returncode}")
        return result

    def cancel(self, job: dict) -> None:
        if job.get("backend_id"):
            subprocess.run(
                ["condor_rm", job["backend_id"].split(".")[0]], capture_output=True
            )


class SlurmError(RuntimeError):
    pass


def _slurm_error(error: Any) -> str:
    """One of slurmrestd's errors: its long and short forms, which say
    different things ("Batch job submission failed: No partition
    specified or system default partition")."""
    if not isinstance(error, dict):
        return str(error)
    parts = [error.get("description"), error.get("error")]
    return ": ".join(dict.fromkeys(p for p in parts if p)) or str(error)


# Job states as slurmrestd lists them (a base state, then any flags)
_SLURM_RUNNING = {
    "RUNNING",
    "COMPLETING",
    "SUSPENDED",
    "STOPPED",
    "SIGNALING",
    "STAGE_OUT",
    "RESIZING",
}
_SLURM_HELD = {"REQUEUE_HOLD", "RESV_DEL_HOLD"}
_SLURM_ENDED = {
    "COMPLETED",
    "FAILED",
    "TIMEOUT",
    "NODE_FAIL",
    "PREEMPTED",
    "BOOT_FAIL",
    "DEADLINE",
    "OUT_OF_MEMORY",
    "LAUNCH_FAILED",
    "RECONFIG_FAIL",
    "REVOKED",
    "SPECIAL_EXIT",
}
# How long a job Slurm says has ended may go without its exit-code file
# before it counts as lost: the file can take a while to show up over NFS.
SLURM_EXIT_GRACE = 60.0


class SlurmBackend:
    """Submits jobs through slurmrestd (the Slurm REST API), as the configured
    user. The backend id is Slurm's job id. Each job runs run.sh in its
    workdir, its output going to job.log, as with condor."""

    name = "slurm"

    def __init__(
        self,
        config: Config,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self._transport = transport
        self._clock = clock
        self._version: str | None = None
        # backend id -> when Slurm was first seen to say it had ended
        self._ended: dict[str, float] = {}
        self._apply(config)

    def _apply(self, config: Config) -> None:
        settings = config.backend.slurm
        if settings is None:
            raise ValueError("backend.kind slurm needs a backend.slurm section")
        old = getattr(self, "config", None)
        self.config = settings
        if old is None or (old.url, old.api_version, old.verify, old.timeout) != (
            settings.url,
            settings.api_version,
            settings.verify,
            settings.timeout,
        ):
            self._version = settings.api_version
            self._client = httpx.Client(
                base_url=settings.url,
                verify=settings.verify,
                timeout=settings.timeout,
                transport=self._transport,
            )

    def reconfigure(self, config: Config) -> None:
        """Use a reloaded config's slurm settings for later requests."""
        self._apply(config)

    # HTTP

    def _headers(self) -> dict[str, str]:
        try:
            token = self.config.token_file.expanduser().read_text().strip()
        except OSError as e:
            raise SlurmError(f"can't read the Slurm token: {e}") from e
        return {"X-SLURM-USER-NAME": self.config.user, "X-SLURM-USER-TOKEN": token}

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        # A connection for each request: slurmrestd (behind nginx) sends
        # bytes past each reply's Content-Length, which break the next
        # request on a kept-alive connection
        headers = {**self._headers(), "Connection": "close"}
        try:
            return self._client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as e:
            raise SlurmError(f"slurmrestd: {e}") from e

    def api_version(self) -> str:
        """The configured REST API version, else the newest the server
        offers (looked up once)."""
        if self._version is None:
            response = self._request("GET", "/openapi/v3")
            if response.status_code != 200:
                raise SlurmError(f"slurmrestd /openapi/v3: HTTP {response.status_code}")
            try:
                paths = response.json().get("paths", {})
            except ValueError as e:
                raise SlurmError(f"slurmrestd /openapi/v3: {e}") from e
            versions = [
                m.group(1)
                for path in paths
                if (m := re.fullmatch(r"/slurm/(v[\d.]+)/job/submit", path))
            ]
            if not versions:
                raise SlurmError("slurmrestd offers no job submission API")
            self._version = max(
                versions, key=lambda v: tuple(int(n) for n in v[1:].split("."))
            )
            logger.info("Using Slurm REST API %s", self._version)
        return self._version

    def _call(self, method: str, path: str, **kwargs: Any) -> dict:
        """A request to /slurm/<version>/<path>; its JSON, or SlurmError
        with the errors Slurm gave."""
        response = self._request(
            method, f"/slurm/{self.api_version()}/{path}", **kwargs
        )
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            text = response.text.strip()[:200]
            raise SlurmError(f"HTTP {response.status_code}: {text or 'no reply'}")
        if errors := body.get("errors"):
            raise SlurmError("; ".join(_slurm_error(e) for e in errors))
        if response.status_code != 200:
            raise SlurmError(f"HTTP {response.status_code}")
        return body

    # Backend

    def job_description(self, job: dict, workdir: Path) -> dict[str, Any]:
        settings = self.config
        _, name = parse_target(job["target"])
        stage = job["stage"]
        desc: dict[str, Any] = {
            "name": f"pal-{stage}-{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}",
            "current_working_directory": str(workdir),
            "standard_output": str(workdir / "job.log"),
            "standard_error": str(workdir / "job.log"),
            "environment": [f"{k}={v}" for k, v in settings.environment.items()],
            "tasks": 1,
            "cpus_per_task": settings.request_cpus.get(stage, 4),
            "memory_per_node": {"set": True, "number": settings.memory_mib_for(stage)},
        }
        if (minutes := settings.time_limit_for(stage)) is not None:
            desc["time_limit"] = {"set": True, "number": minutes}
        for field in ("partition", "account", "qos"):
            if value := getattr(settings, field):
                desc[field] = value
        if settings.avoid_hosts:
            desc["excluded_nodes"] = settings.avoid_hosts
        desc.update(settings.extra)
        return desc

    def submit(self, job: dict, workdir: Path) -> str:
        request = {
            "script": f"#!/bin/bash\nexec {shlex.quote(str(workdir / 'run.sh'))}\n",
            "job": self.job_description(job, workdir),
        }
        (workdir / "slurm.json").write_text(json.dumps(request, indent=2) + "\n")
        reply = self._call("POST", "job/submit", json=request)
        job_id = reply.get("job_id")
        if not job_id:
            raise SlurmError(f"Slurm returned no job id: {reply}")
        return str(job_id)

    def _states(self, ids: list[str]) -> dict[str, list[str]] | None:
        """Slurm's state for each of `ids` it still knows; None if it can't
        be asked. Asking for one it has forgotten fails the whole query, so
        then each is asked for alone."""
        try:
            reply = self._call("GET", "jobs/state/", params={"job_id": ",".join(ids)})
        except SlurmError as e:
            if len(ids) == 1:
                logger.warning("Slurm job state for %s: %s", ids[0], e)
                return None
            out: dict[str, list[str]] = {}
            for one in ids:
                states = self._states([one])
                if states is None:
                    return None
                out.update(states)
            return out
        return {
            str(j.get("job_id")): list(j.get("state") or j.get("job_state") or [])
            for j in reply.get("jobs") or []
        }

    def poll(self, jobs: list[dict]) -> dict[int, tuple[str, str | None]]:
        by_id = {j["backend_id"]: j for j in jobs if j.get("backend_id")}
        if not by_id:
            return {}
        try:
            states = self._states(list(by_id))
        except SlurmError as e:
            logger.warning("Slurm job states: %s", e)
            return {}
        if states is None:
            return {}
        now = self._clock()
        out: dict[int, tuple[str, str | None]] = {}
        for backend_id, job in by_id.items():
            state = states.get(backend_id)
            if state is None:
                out[job["id"]] = (
                    "lost",
                    "left the Slurm queue without writing an exit code",
                )
                continue
            out[job["id"]] = self._state(backend_id, set(state), now)
        # Forget jobs no longer asked about
        for backend_id in list(self._ended):
            if backend_id not in by_id:
                del self._ended[backend_id]
        return out

    def _state(
        self, backend_id: str, state: set[str], now: float
    ) -> tuple[str, str | None]:
        if "COMPLETING" not in state:
            if "CANCELLED" in state:
                return "cancelled", None
            if ended := sorted(state & _SLURM_ENDED):
                first = self._ended.setdefault(backend_id, now)
                label = "/".join(ended)
                if now - first < SLURM_EXIT_GRACE:
                    return "running", f"Slurm: {label}; waiting for its exit code"
                return "lost", f"ended in Slurm ({label}) without writing an exit code"
        if state & _SLURM_HELD:
            return "held", "Slurm: " + "/".join(sorted(state & _SLURM_HELD))
        if state & _SLURM_RUNNING:
            if "SUSPENDED" in state or "STOPPED" in state:
                return "running", "Slurm: suspended"
            return "running", None
        return "submitted", None

    def cancel(self, job: dict) -> None:
        if not job.get("backend_id"):
            return
        try:
            self._call("DELETE", f"job/{job['backend_id']}")
        except SlurmError as e:
            logger.warning("Cancelling Slurm job %s: %s", job["backend_id"], e)


# Use evaluated ClassAd values: MemoryUsage in particular is commonly an
# expression (not a number) in `condor_history -json`.
_CONDOR_USAGE_FIELDS = {
    "peak_memory_mib": "MemoryUsage",
    "requested_memory_mib": "RequestMemory",
    "requested_cpus": "RequestCpus",
    "allocated_cpus": "CpusProvisioned",
    "user_cpu_seconds": "CumulativeRemoteUserCpu ?: RemoteUserCpu",
    "system_cpu_seconds": "CumulativeRemoteSysCpu ?: RemoteSysCpu",
    "wall_seconds": "RemoteWallClockTime",
    "disk_usage_kib": "DiskUsage",
    "starts": "NumJobStarts",
    "started_at": "JobCurrentStartExecutingDate",
    "finished_at": "CompletionDate",
    "exit_signal": "ExitSignal",
}
_CONDOR_SUBMIT_SKEW = 300


def condor_history(jobs: list[dict]) -> dict[int, dict[str, float | str]]:
    """Final resource usage by PAL job id, when the schedd has archived it."""
    by_id = {
        job["backend_id"]: job
        for job in jobs
        if re.fullmatch(r"[0-9]+\.[0-9]+", job["backend_id"])
    }
    if not by_id:
        return {}
    ids = ", ".join(f'"{backend_id}"' for backend_id in by_id)
    earliest = (
        int(min(job["created_at"] for job in by_id.values())) - _CONDOR_SUBMIT_SKEW
    )
    try:
        result = subprocess.run(
            [
                "condor_history",
                "-constraint",
                f'member(strcat(ClusterId, ".", ProcId), {{{ids}}})',
                "-since",
                f"EnteredCurrentStatus < {earliest}",
                "-limit",
                str(len(by_id)),
                "-af:jt",
                "QDate",
                "LastRemoteHost",
                *_CONDOR_USAGE_FIELDS.values(),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except subprocess.CalledProcessError as e:
        logger.warning(
            "condor_history exited %s: %s", e.returncode, (e.stderr or "").strip()
        )
        return {}
    except subprocess.TimeoutExpired:
        logger.warning("condor_history timed out")
        return {}
    except OSError as e:
        logger.warning("Could not read Condor job history: %s", e)
        return {}

    usage: dict[int, dict[str, float | str]] = {}
    for line in result.stdout.splitlines():
        columns = line.split("\t")
        if len(columns) != 3 + len(_CONDOR_USAGE_FIELDS):
            continue
        backend_id, qdate, host, *values = columns
        job = by_id.get(backend_id)
        # A pool can reuse cluster numbers. Check when this one was queued.
        if job is None or not qdate.isdecimal():
            continue
        if not (
            job["created_at"] - _CONDOR_SUBMIT_SKEW
            <= int(qdate)
            <= job["submitted_at"] + _CONDOR_SUBMIT_SKEW
        ):
            continue
        fields: dict[str, float | str] = {}
        if host and host not in ("undefined", "error"):
            fields["last_host"] = host
        for name, value in zip(_CONDOR_USAGE_FIELDS, values, strict=True):
            try:
                number = float(value)
            except ValueError:
                continue
            if math.isfinite(number) and (
                number > 0
                or (
                    number == 0
                    and name not in ("started_at", "finished_at", "exit_signal")
                )
            ):
                fields[name] = number
        usage.setdefault(job["id"], fields)
    return usage


def make_frontend(config: Config) -> Backend:
    """What runs `frontend` jobs: detached processes here, except that a
    dry run never runs anything."""
    if config.backend.kind == "dry-run":
        return DryRunBackend()
    return DetachedBackend()


def make_backend(config: Config) -> Backend:
    kind = config.backend.kind
    if kind == "condor":
        return CondorBackend(config)
    if kind == "slurm":
        return SlurmBackend(config)
    if kind == "local":
        return LocalBackend(config.backend.local_workers)
    return DryRunBackend()


# Results


MERGE_JSON = "dials.merge.json"
MERGE_COLUMNS = (
    "n_obs",
    "n_uniq",
    "multiplicity",
    "completeness",
    "i_over_sigma_mean",
    "r_merge",
    "r_meas",
    "r_pim",
    "r_split",
    "cc_one_half",
    "cc_anom",
)


def _resolution(stats: dict) -> dict[str, float | None]:
    """d_min and d_max (Å) from dials' d_star_sq_min/max. dials names these
    the wrong way round (d_star_sq_max is the low-resolution end), so take
    the larger 1/d² as d_min when both are there."""
    lo, hi = stats.get("d_star_sq_max"), stats.get("d_star_sq_min")
    if lo and hi and lo > hi:
        lo, hi = hi, lo

    def d(v: float | None) -> float | None:
        return round(1 / v**0.5, 3) if v else None

    return {"d_min": d(hi), "d_max": d(lo)}


def _merging_stats(path: Path) -> dict | None:
    """The merging_stats section of a dials.merge json (first wavelength)."""
    if not path.is_file():
        return None
    data = json.loads(path.read_text())
    if not data:
        return None
    return data[next(iter(data))].get("merging_stats") or {}


def _summary(merging: dict) -> dict | None:
    """Overall, lowest- and highest-resolution-bin rows of a merging_stats
    section, as dials' "Table 1" reports them; each has d_max, d_min and
    MERGE_COLUMNS. None if there are no bins."""
    n = len(merging.get("n_obs") or [])
    if not n:
        return None

    def row(i: int) -> dict:
        return {
            **_resolution(
                {
                    k: (merging.get(k) or [None] * n)[i]
                    for k in ("d_star_sq_min", "d_star_sq_max")
                }
            ),
            **{k: (merging.get(k) or [None] * n)[i] for k in MERGE_COLUMNS},
        }

    overall = merging.get("overall", {})
    return {
        "overall": {
            **_resolution(overall),
            **{k: overall.get(k) for k in MERGE_COLUMNS},
        },
        "low": row(0),
        "high": row(n - 1),
    }


def _merge_stats(product_dir: Path) -> dict | None:
    """A product's overall merging statistics, and in "merging" its
    overall/low/high table (_summary), so the UI needn't read the json,
    which runs to tens of MB."""
    merging = _merging_stats(product_dir / "LogFiles" / MERGE_JSON)
    if merging is None:
        return None
    overall = merging.get("overall", {})
    stats = {
        k: overall.get(k)
        for k in (
            "completeness",
            "multiplicity",
            "cc_one_half",
            "i_over_sigma_mean",
            "n_obs",
            "n_uniq",
        )
    }
    stats.update({k: v for k, v in _resolution(overall).items() if v})
    stats["merging"] = _summary(merging)
    return stats


_DIMPLE_R = re.compile(r"R/Rfree\s+[\d.]+/[\d.]+\s*-+>\s*([\d.]+)/([\d.]+)")
_DIMPLE_R_SIMPLE = re.compile(r"R/Rfree[^\d]*([\d.]+)\s*/\s*([\d.]+)")


def parse_dimple_log(text: str) -> dict | None:
    matches = _DIMPLE_R.findall(text) or _DIMPLE_R_SIMPLE.findall(text)
    if not matches:
        return None
    r_work, r_free = matches[-1]
    return {"r_work": float(r_work), "r_free": float(r_free)}


# dimple.log's [find-blobs] section: `blobs: [[x, y, z], ...]` and
# `scores: [s, ...]`, best first
_DIMPLE_BLOBS = re.compile(r"^blobs:\s*(\[.*\])\s*$", re.M)
_DIMPLE_SCORES = re.compile(r"^scores:\s*(\[.*\])\s*$", re.M)


def parse_dimple_blobs(text: str) -> list[dict]:
    """The unmodelled blobs dimple's find-blobs reported, best first, as
    {"xyz": [x, y, z], "score": s}; empty if it found none or didn't run."""
    blobs = _DIMPLE_BLOBS.search(text)
    if blobs is None:
        return []
    try:
        xyzs = json.loads(blobs.group(1))
        scores_match = _DIMPLE_SCORES.search(text)
        scores = json.loads(scores_match.group(1)) if scores_match else []
    except ValueError:
        return []
    out = []
    for i, xyz in enumerate(xyzs):
        if not (isinstance(xyz, list) and len(xyz) == 3):
            continue
        score = scores[i] if i < len(scores) else None
        out.append(
            {
                "xyz": [float(v) for v in xyz],
                "score": float(score) if isinstance(score, (int, float)) else None,
            }
        )
    return out


CELLS_SCHEMA = "https://github.com/ndevenish/quickening/schemas/quicken-screen-cells.v1.schema.json"


def count_ranges(text: str) -> int:
    """How many image numbers quicken's output.selected lists: inclusive
    ranges (`12`, `15-20`), one per line; `path:` lines name files."""
    n = 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.endswith(":"):
            continue
        first, _, last = line.partition("-")
        n += int(last or first) - int(first) + 1
    return n


def _cells_summary(path: Path) -> tuple[dict | None, str | None]:
    """The parts of quicken's output.cells pal keeps, or why it can't be read."""
    if not path.is_file():
        return None, None
    data = json.loads(path.read_text())
    if data.get("$schema") != CELLS_SCHEMA or data.get("schema_version") != 1:
        return None, (
            f"{path.name}: unknown format {data.get('$schema')!r} "
            f"version {data.get('schema_version')!r}"
        )
    candidates = data.get("candidates") or []
    return {
        "status": data["status"],
        "summary": data["summary"],
        "warnings": [w["message"] for w in data.get("warnings", [])],
        "frames": data.get("frames"),
        "best": data.get("best"),
        "runner_up": data.get("runner_up"),
        "ln_bayes_factor": data.get("ln_bayes_factor"),
        "ln_bayes_factor_bootstrap_5pct": data.get("ln_bayes_factor_bootstrap_5pct"),
        "candidates": [
            {
                "name": c["name"],
                "posterior": c["posterior"],
                "ln_lr": c["ln_lr"],
                "implied_unit_cell": c["implied_unit_cell"],
            }
            for c in candidates
            if not c["decoy"]
        ],
        "decoy_ln_lr": next((c["ln_lr"] for c in candidates if c["decoy"]), None),
    }, None


def screen_stats(workdir: Path) -> dict[str, Any]:
    """A quicken characterise job's results: the hits `select` passed, and
    the cell decision if it made one. The per-frame table (screen.json) stays
    in the workdir; for now only its length is read."""
    # TODO: summarise the per-frame table (quicken-screen-table.v1) for plots
    table = workdir / "screen.json"
    frames = len(json.loads(table.read_text())) if table.is_file() else None
    hits = count_ranges((workdir / "hits.txt").read_text())
    version = workdir / "quicken_version.txt"
    cells, error = _cells_summary(workdir / "cells.json")
    stats: dict[str, Any] = {
        "quicken_version": version.read_text().strip() if version.is_file() else None,
        "frames": frames,
        "hits": hits,
        "hit_rate": hits / frames if frames else None,
        "table": table.name if table.is_file() else None,
        "cells": cells,
    }
    if error:
        stats["cells_error"] = error
    return stats


def collect_results(config: Config, db: Database, job: dict) -> tuple[bool, str | None]:
    """Read a finished job's outputs into the database. Returns (ok, message)."""
    workdir = Path(job["workdir"])
    stage = job["stage"]
    if stage == "characterise" and (workdir / "hits.txt").is_file():
        stats = screen_stats(workdir)
        db.update_job(job["id"], stats=stats)
        if stats.get("cells_error"):
            return False, stats["cells_error"]
        wanted = (job.get("inputs") or {}).get("context", {}).get("candidates")
        if wanted and stats["cells"] is None:
            return False, "cells.json missing"
        return True, None
    if stage in ("characterise", "integrate"):
        stats_file = workdir / "pal_stats.json"
        if not stats_file.is_file():
            return False, "pal_stats.json missing"
        db.update_job(job["id"], stats=json.loads(stats_file.read_text()))
        return True, None

    if stage == "reduce":
        _, dataset = parse_target(job["target"])
        approach = config.approaches["reduce"].available.get(job["approach"])
        if approach is None:
            return False, f"approach {job['approach']} no longer defined"
        products: list[dict[str, Any]] = []
        missing = []
        for label in approach.product_labels():
            pdir = workdir / product_dir(approach, label)
            mtz = pdir / "DataFiles" / "merged.mtz"
            if not mtz.is_file():
                missing.append(label)
                continue
            products.append(
                {"label": label, "path": str(mtz), "stats": _merge_stats(pdir)}
            )
        db.replace_products(job["id"], dataset, products)
        all_stats = next((p["stats"] for p in products if p["label"] == "all"), None)
        db.update_job(job["id"], stats={"products": len(products), **(all_stats or {})})
        if missing:
            return False, f"no merged.mtz for: {', '.join(missing)}"
        return True, None

    if stage in ("xes", "xes_reduce"):
        stats = xes_stats(workdir)
        db.update_job(job["id"], stats=stats)
        if not stats["lines"]:
            return False, "xes wrote no merged spectra (no calibrated crystals?)"
        return True, None

    if stage == "xes_calibrate":
        if not (workdir / CALIBRATION_FILE).is_file():
            return False, f"no {CALIBRATION_FILE} written"
        try:
            stats = calibration_stats(workdir)
        except ValueError as e:
            return False, str(e)
        db.update_job(job["id"], stats=stats)
        if not stats["calibrated"]:
            return False, "no crystal was calibrated"
        return True, None

    if stage == "downstream":
        log = workdir / "out" / "dimple.log"
        text = (
            log.read_text()
            if log.is_file()
            else (workdir / "job.log").read_text(errors="replace")
        )
        stats = parse_dimple_log(text) or {}
        final = workdir / "out" / "final.mtz"
        if final.is_file():
            stats["final_mtz"] = str(final)
        db.update_job(job["id"], stats=stats)
        return True, None
    return False, f"unknown stage {stage}"


LOG_FILE = "job.log"
# Most read from the end of a log for its last lines, so a huge log is cheap
TAIL_BYTES = 512 * 1024


# Lines before the tail shown are counted only in this much of a log
COUNT_LINES_BYTES = 256 * 1024 * 1024


@dataclass
class Tail:
    """The end of a log, and what came before it."""

    text: str
    skipped_bytes: int  # before `text`
    skipped_lines: int | None  # likewise; None if too much to count
    end: int  # the offset read up to

    def event(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "skipped_bytes": self.skipped_bytes,
            "skipped_lines": self.skipped_lines,
        }


def _count_lines(path: Path, start: int, end: int) -> int | None:
    """Newlines in the file between two offsets, or None past
    `COUNT_LINES_BYTES`."""
    if end - start > COUNT_LINES_BYTES:
        return None
    n = 0
    with path.open("rb") as f:
        f.seek(start)
        left = end - start
        while left > 0:
            block = f.read(min(left, 1024 * 1024))
            if not block:
                break
            n += block.count(b"\n")
            left -= len(block)
    return n


def _tail(path: Path, lines: int) -> Tail:
    """The last `lines` lines of a file."""
    lines = max(1, lines)
    with path.open("rb") as f:
        size = f.seek(0, 2)
        start = max(0, size - TAIL_BYTES)
        f.seek(start)
        data = f.read(size - start)
    # Where the kept lines begin in `data`: after the newline ending the line
    # before them, or at a whole line if reading began mid-file
    first = 0
    if start:
        nl = data.find(b"\n")
        first = len(data) if nl < 0 else nl + 1
    cut, p = first, len(data) - (1 if data.endswith(b"\n") else 0)
    for _ in range(lines):
        j = data.rfind(b"\n", first, p)
        if j < 0:
            cut = first
            break
        cut, p = j + 1, j
    skipped_lines = _count_lines(path, 0, start)
    if skipped_lines is not None:
        skipped_lines += data[:cut].count(b"\n")
    return Tail(
        text=data[cut:].decode(errors="replace"),
        skipped_bytes=start + cut,
        skipped_lines=skipped_lines,
        end=size,
    )


# A running job that has written nothing to its log for this long is suspect:
# most likely its workers died and it waits for them forever (xia2.ssx_reduce's
# multiprocessing pool does when the kernel kills one for memory)
SUSPECT_AFTER = 3600.0


def last_output(job: dict) -> float | None:
    """When a job last wrote to its log or to any log in a subdirectory (a
    tool's own, e.g. dials.scale.log), else when it started, else None."""
    workdir = Path(job["workdir"])
    times = []
    for path in [workdir / LOG_FILE, *sub_logs(workdir)]:
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            continue
    if times:
        return max(times)
    try:
        return (workdir / STARTED_FILE).stat().st_mtime
    except OSError:
        return job.get("started_at")


def is_suspect(job: dict, quiet_since: float | None, now: float) -> bool:
    """Running, and quiet for longer than SUSPECT_AFTER."""
    return (
        job.get("state") == "running"
        and quiet_since is not None
        and now - quiet_since > SUSPECT_AFTER
    )


# Logs written by the tools a job runs, in its subdirectories, are shown
# interleaved with job.log
SUB_LOG_GLOB = "*.log"
SUB_LOG_DEPTH = 4
MAX_SUB_LOGS = 200

_OWN_STAMP = re.compile(r"^\s*\[?(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)")
_JOB_STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) ")


def sub_logs(workdir: Path) -> list[Path]:
    """The logs in a job's subdirectories (not job.log, nor the top
    directory's, like condor's), by path. Hidden directories (old attempts)
    and links are skipped."""
    found: list[Path] = []

    def walk(directory: Path, depth: int) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if len(found) >= MAX_SUB_LOGS:
                return
            try:
                if e.is_symlink():
                    continue
                if e.is_dir():
                    if depth < SUB_LOG_DEPTH and not e.name.startswith("."):
                        walk(Path(e.path), depth + 1)
                elif depth > 0 and fnmatch.fnmatch(e.name, SUB_LOG_GLOB):
                    found.append(Path(e.path))
            except OSError:
                continue

    walk(workdir, 0)
    return found


def _own_time(line: str) -> float | None:
    """The time at the start of a line, if it has one (local time)."""
    m = _OWN_STAMP.match(line)
    if not m:
        return None
    try:
        y, mo, d, h, mi, sec = (int(g) for g in m.groups())
        return time.mktime((y, mo, d, h, mi, sec, 0, 0, -1))
    except (ValueError, OverflowError):
        return None


def _job_time(line: str) -> float | None:
    """The time run.sh put at the start of a job.log line."""
    m = _JOB_STAMP.match(line)
    if not m:
        return None
    return time.mktime(time.strptime(m.group(1), LINE_TIME_FORMAT))


def _label(workdir: Path, path: Path) -> str:
    return str(path.relative_to(workdir))


class _SubLog:
    """One of a job's subdirectory logs, read as complete lines each with a
    time: its own if it has them (a line without one takes the last line's
    that did), else when it was first seen."""

    def __init__(self, workdir: Path, path: Path):
        self.path = path
        self.label = _label(workdir, path)
        self.offset = 0
        self.inode: int | None = None
        self.pending = b""
        self.last: float | None = None

    def stamped(self, line: str, seen: float) -> tuple[float, str]:
        own = _own_time(line)
        if own is not None:
            self.last = own
        t = self.last if self.last is not None else seen
        stamp = time.strftime(LINE_TIME_FORMAT, time.localtime(t))
        return t, f"{stamp} [{self.label}] {line}"

    def tail(self, lines: int) -> tuple[list[tuple[float, str]], int, int]:
        """The last `lines` lines (those without a time of their own taken as
        seen at the file's last write) and how many bytes and lines came
        before; positions to read on from the end."""
        try:
            st = self.path.stat()
            t = _tail(self.path, lines)
        except OSError:
            return [], 0, 0
        self.inode = st.st_ino
        self.offset = t.end
        self.pending = b""
        self.last = None
        text = t.text
        if text and not text.endswith("\n"):  # still being written
            cut = text.rfind("\n") + 1
            self.pending = text[cut:].encode()
            text = text[:cut]
        out = [self.stamped(line, st.st_mtime) for line in text.splitlines(True)]
        return out, t.skipped_bytes, t.skipped_lines or 0

    def read(self, seen: float, limit: int) -> list[tuple[float, str]]:
        """New complete lines since the last read."""
        try:
            st = self.path.stat()
        except OSError:
            return []
        if st.st_ino != self.inode or st.st_size < self.offset:
            self.inode, self.offset, self.pending, self.last = st.st_ino, 0, b"", None
        if st.st_size == self.offset:
            return []
        with self.path.open("rb") as f:
            f.seek(self.offset)
            data = f.read(min(st.st_size - self.offset, limit))
        self.offset += len(data)
        data = self.pending + data
        cut = data.rfind(b"\n") + 1
        self.pending = data[cut:]
        text = data[:cut].decode(errors="replace")
        return [self.stamped(line, seen) for line in text.splitlines(True)]

    @property
    def caught_up(self) -> bool:
        try:
            return self.path.stat().st_size == self.offset
        except OSError:
            return True


def _merge_lines(
    main: list[tuple[float, str]], subs: list[tuple[float, str]]
) -> list[str]:
    """job.log's lines with the sub-logs' among them by time (ties keep
    job.log first)."""
    return [line for _, line in sorted(main + subs, key=lambda x: x[0])]


def _timed(text: str) -> list[tuple[float, str]]:
    """job.log's lines, each with its time (an unstamped line has the last
    one's)."""
    out: list[tuple[float, str]] = []
    last = 0.0
    for line in text.splitlines(True):
        t = _job_time(line)
        if t is not None:
            last = t
        out.append((last, line))
    return out


def log_tail(job: dict, lines: int = 200) -> str:
    workdir = Path(job["workdir"])
    log = workdir / LOG_FILE
    subs = sub_logs(workdir)
    if not log.is_file():
        return "(no log yet)" if not subs else _interleaved_tail(workdir, subs, lines)
    if not subs:
        return _tail(log, lines).text
    return _interleaved_tail(workdir, subs, lines)


def _interleaved_tail(workdir: Path, subs: list[Path], lines: int) -> str:
    follower = LogFollower(workdir, lines)
    for event, data in follower.poll():
        if event == "reset":
            return data["text"]
    return ""


def interleaved_log(workdir: Path) -> str:
    """The whole of job.log and the sub-logs, merged by time."""
    log = workdir / LOG_FILE
    main = _timed(log.read_text(errors="replace")) if log.is_file() else []
    subs: list[tuple[float, str]] = []
    for path in sub_logs(workdir):
        sub = _SubLog(workdir, path)
        try:
            mtime = path.stat().st_mtime
            text = path.read_text(errors="replace")
        except OSError:
            continue
        if text and not text.endswith("\n"):
            text += "\n"
        subs += [sub.stamped(line, mtime) for line in text.splitlines(True)]
    return "".join(_merge_lines(main, subs))


class LogFollower:
    """Follows a job log as it grows, like `tail -f`, with the logs in its
    subdirectories interleaved: their lines are prefixed with a time and
    their path, `<time> [sub/dir/x.log] <line>`, like job.log's own.

    Each `poll()` returns ("reset", `Tail.event()`: the last lines, and how
    many lines and bytes came before them) the first time the log is seen or
    after it was truncated or replaced, then ("append", text) for new output.
    """

    MAX_CHUNK = 1024 * 1024

    def __init__(self, workdir: Path | str, lines: int = 400):
        self.workdir = Path(workdir)
        self.path = self.workdir / LOG_FILE
        self.lines = lines
        self.offset: int | None = None
        self.inode: int | None = None
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.subs: dict[Path, _SubLog] = {}
        self.began = False

    def _find_subs(self) -> list[_SubLog]:
        """The sub-logs, the new ones added to `self.subs`; returned are
        those that were not there before."""
        new = []
        for path in sub_logs(self.workdir):
            if path not in self.subs:
                self.subs[path] = _SubLog(self.workdir, path)
                new.append(self.subs[path])
        return new

    def _reset(self) -> list[tuple[str, Any]]:
        self.began = True
        st = None
        try:
            st = self.path.stat()
        except FileNotFoundError:
            pass
        main: list[tuple[float, str]] = []
        skipped_bytes = 0
        counted: int | None = 0
        text = ""
        if st is not None:
            tail = _tail(self.path, self.lines)
            self.offset = tail.end
            self.inode = st.st_ino
            self.decoder.reset()
            text = tail.text
            skipped_bytes = tail.skipped_bytes
            counted = tail.skipped_lines
            main = _timed(text)
        self.subs = {}
        subs: list[tuple[float, str]] = []
        for sub in self._find_subs():
            got, nbytes, nlines = sub.tail(self.lines)
            subs += got
            skipped_bytes += nbytes
            if counted is not None:
                counted += nlines
        if not subs:
            return [
                (
                    "reset",
                    Tail(text, skipped_bytes, counted, self.offset or 0).event(),
                )
            ]
        merged = _merge_lines(main, subs)
        dropped = merged[: max(0, len(merged) - self.lines)]
        merged = merged[len(dropped) :]
        skipped_bytes += sum(len(x.encode()) for x in dropped)
        if counted is not None:
            counted += len(dropped)
        return [("reset", Tail("".join(merged), skipped_bytes, counted, 0).event())]

    def poll(self) -> list[tuple[str, Any]]:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            st = None
        if st is None:
            if not self.began and sub_logs(self.workdir):
                return self._reset()
            return self._poll_subs([])
        if self.offset is None or st.st_size < self.offset or st.st_ino != self.inode:
            return self._reset()
        events: list[tuple[str, Any]] = []
        text = ""
        if st.st_size != self.offset:
            if st.st_size - self.offset > self.MAX_CHUNK:
                skip_to = st.st_size - self.MAX_CHUNK
                skipped = skip_to - self.offset
                n = _count_lines(self.path, self.offset, skip_to)
                what = (
                    f"{n} lines, {skipped} bytes"
                    if n is not None
                    else f"{skipped} bytes"
                )
                events.append(
                    ("append", f"\n[... {what} skipped: see plain text ...]\n")
                )
                self.offset = skip_to
                self.decoder.reset()
            with self.path.open("rb") as f:
                f.seek(self.offset)
                data = f.read(st.st_size - self.offset)
            self.offset += len(data)
            text = self.decoder.decode(data)
            if text:
                events.append(("append", text))
        # Another log's lines can't go in the middle of an unfinished line
        if text and not text.endswith("\n"):
            return events
        return self._poll_subs(events)

    def _poll_subs(self, events: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
        seen = time.time()
        self._find_subs()
        lines: list[tuple[float, str]] = []
        for sub in self.subs.values():
            lines += sub.read(seen, self.MAX_CHUNK)
        if lines:
            events.append(("append", "".join(_merge_lines([], lines))))
        return events

    @property
    def caught_up(self) -> bool:
        """Everything in the file (and the sub-logs) has been read (or there
        is no file)."""
        self._find_subs()
        try:
            main = self.path.stat().st_size == self.offset
        except FileNotFoundError:
            main = True
        return main and all(s.caught_up for s in self.subs.values())


def shell_quote(value: str) -> str:
    return shlex.quote(value)
