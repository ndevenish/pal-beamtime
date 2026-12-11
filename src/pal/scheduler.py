"""Decide what to run, submit it, and follow it to completion.

Automatic rules (anything else needs a person):
  - characterise (if enabled): a ready run that has never had a job (one a
    person cancelled counts). A run with no sample when the job is made also
    gets a cell decision, which only suggests a sample; a person still
    confirms. A sample assigned meanwhile doesn't change the job.
  - integrate: a confirmed, ready run that has never had a job, with each
    approach it is needed with (pipeline.run_approaches: the current one,
    or those its datasets are pinned to). A run that has had a job and is
    now needed with another approach waits for a person. xes likewise.
  - reduce: a dataset whose member runs are all complete, unless the reduce
    approach changed since its last job. Automatic reduces wait until no run
    that would go into the dataset has an integrate job or is pending.
  - downstream: a current reduce product, unless the downstream approach
    changed since its last job.
  - xes (if xes.enabled): a run, not marked (or marked with one of
    xes.process_marks, e.g. non-diffracting), whose Jungfrau file is ready
    and that has never had a job (it needs no confirmation).
  - xes_reduce (if xes.enabled): like reduce, once every confirmed member
    run with Jungfrau data has a current xes result.
  - xes_calibrate: never; only on request (the XES calibration page). A
    requested one is promoted to the front of the queue and the queue is
    submitted at once, so it starts now.
Jobs are created `queued`, and go oldest first, except that a promoted job
(one a person brought forward, or a requested XES calibration) goes before
everything, most recently promoted first; then xes, xes_reduce and reduce
jobs (PRIORITY_STAGES: quick, and what people wait for) go before all
others; and characterise reruns wait behind runs' first characterise jobs.
Each stage's jobs run on the backend or, for characterise with
`characterise.cluster: frontend`, on this
machine (jobs.DetachedBackend). Backend jobs are submitted only while fewer
than `backend.max_in_flight` are active, and characterise ones only while
fewer than `characterise.max_in_flight` in all, and fewer than
`characterise.max_per_group` from the same group of runs (fold.py), are
submitted or running; frontend jobs only while fewer than
`frontend.max_in_flight` are. Serving several visits, their schedulers can
share a SharedLimit for each (`backend.max_in_flight` and
`frontend.max_in_flight` in visits.yaml), which caps the backend, or the
frontend, jobs of all of them together. The server starts making each run's .nxs once the run is ready; a job that reads it waits, queued, until it exists
(see nexus.py).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Literal, Protocol

from . import nexus, notifications
from .binaries import CopyFailed, NotReady, Pinner
from .config import RUN_STAGES, Config
from .db import ACTIVE_STATES, Database, read_started
from .fold import fold_groups
from .jobs import (
    Backend,
    CondorBackend,
    DryRunBackend,
    collect_results,
    condor_history,
    create_job,
    make_backend,
    make_frontend,
    prepare_workdir,
    read_exit_code,
)
from .pipeline import (
    Plan,
    Unresolvable,
    current_products,
    dataset_target,
    job_stage_target,
    nexus_target,
    plan_characterise,
    plan_downstream,
    plan_for_target,
    plan_reduce,
    plan_xes,
    plan_xes_reduce,
    run_approaches,
    run_stage_targets,
    run_target,
    target_state,
    xes_processed,
)

logger = logging.getLogger(__name__)

MAKING_NXS = "waiting for its .nxs"
BUILDING = "waiting for its program to finish building"
CONDOR_HISTORY_INTERVAL = 30
CONDOR_HISTORY_LOOKBACK = 7 * 24 * 60 * 60

QueueAction = Literal["promote", "boost_condor", "move_to_frontend", "move_to_backend"]


class Listener(Protocol):
    def run_ready(self, run: int) -> None: ...

    def job_finished(self, job: dict) -> None: ...


class SharedLimit:
    """A cap on backend (or, as a second instance, frontend) jobs submitted or
    running across the schedulers of several visits, on top of each one's own
    `max_in_flight`. A scheduler holds `lock` while it submits, so two visits
    can't both take the last slot. `limit` may be changed at any time (a
    reloaded visits file)."""

    def __init__(self, limit: int):
        if limit < 1:
            raise ValueError("max_in_flight must be at least 1")
        self.limit = limit
        self.lock = threading.Lock()
        self._counters: list[Callable[[], int]] = []

    def add(self, active: Callable[[], int]) -> None:
        """Count one more scheduler's active jobs."""
        self._counters.append(active)

    def active(self) -> int:
        return sum(count() for count in self._counters)

    def room(self) -> int:
        return self.limit - self.active()


class Scheduler:
    def __init__(
        self,
        config: Config,
        db: Database,
        backend: Backend | None = None,
        listeners: list[Listener] | None = None,
        nexus: Literal["background", "inline"] = "inline",
        frontend: Backend | None = None,
        shared: SharedLimit | None = None,
        shared_frontend: SharedLimit | None = None,
    ):
        """`nexus`: how to make a run's .nxs before submitting a job that
        reads it. The server makes them in the `background`; one-off commands
        `inline`. Job scripts never make it themselves. `frontend` runs the
        jobs of stages whose cluster is `frontend`. `shared` caps backend jobs
        together with other visits' schedulers, `shared_frontend` frontend
        ones."""
        self.config = config
        self.db = db
        self.backend = backend or make_backend(config)
        self.frontend = (
            self.backend
            if isinstance(self.backend, DryRunBackend)
            else frontend or make_frontend(config)
        )
        # Copies of programs in a build tree (binaries.py)
        self.pinner = Pinner(self._pin_dir())
        self.listeners = listeners or []
        self.nexus = nexus
        # Runs whose .nxs has been asked for since this scheduler started
        self._nexus_asked: set[int] = set()
        self._next_condor_history = 0.0
        self.shared = shared
        if shared is not None:
            shared.add(self.active_on_backend)
        self.shared_frontend = shared_frontend
        if shared_frontend is not None:
            shared_frontend.add(self.active_on_frontend)

    # The loop

    def tick(self) -> dict[str, int]:
        finished = self.poll()
        self.prepare_nexus()
        created = self.auto_create()
        submitted = self.submit_queued()
        return {"finished": finished, "created": created, "submitted": submitted}

    def poll(self) -> int:
        active = self.db.jobs(states=("submitted", "running", "held"))
        finished = 0
        pending_poll = []
        for job in active:
            if job.get("started_at") is None:
                started = read_started(Path(job["workdir"]))
                if started is not None:
                    self.db.update_job(job["id"], started_at=started)
            code = read_exit_code(Path(job["workdir"]))
            if code is None:
                if not job.get("held_by"):
                    # A person's hold removed the job from the backend: asking
                    # about it would say "lost"
                    pending_poll.append(job)
                continue
            self._finish(job, code)
            finished += 1
        polled: dict[int, tuple[str, str | None]] = {}
        for backend, jobs in self._by_backend(pending_poll):
            polled.update(backend.poll(jobs))
        if pending_poll:
            for job_id, (state, message) in polled.items():
                job = next(j for j in pending_poll if j["id"] == job_id)
                if state == "lost":
                    # One last look: it may have just finished
                    code = read_exit_code(Path(job["workdir"]))
                    if code is not None:
                        self._finish(job, code)
                    else:
                        self.db.update_job(
                            job_id,
                            state="failed",
                            message=message,
                            finished_at=time.time(),
                        )
                    finished += 1
                elif state == "cancelled":
                    self.db.update_job(
                        job_id,
                        state="cancelled",
                        message="removed from the queue",
                        finished_at=time.time(),
                    )
                    finished += 1
                elif state != job["state"] or message != job.get("message"):
                    self.db.update_job(job_id, state=state, message=message)
        self._save_condor_history()
        return finished

    def _save_condor_history(self) -> None:
        now = time.time()
        if self.backend.name != CondorBackend.name or now < self._next_condor_history:
            return
        self._next_condor_history = now + CONDOR_HISTORY_INTERVAL
        # The exit-code file often appears before Condor archives the job.
        # Keep checking terminal jobs without usage, including recent jobs
        # completed before a server restart or the introduction of this field.
        jobs = self.db.jobs_without_condor_usage(now - CONDOR_HISTORY_LOOKBACK)
        usage = condor_history(jobs)
        if usage:
            with self.db.connect():
                for job_id, fields in usage.items():
                    self.db.update_job(job_id, condor_usage=fields)

    def _backend_for(self, job: dict) -> Backend:
        """The backend a submitted job is on, from the name it recorded."""
        if (
            job.get("backend") == self.frontend.name
            and self.frontend is not self.backend
        ):
            return self.frontend
        return self.backend

    def _by_backend(self, jobs: list[dict]) -> list[tuple[Backend, list[dict]]]:
        groups: dict[int, tuple[Backend, list[dict]]] = {}
        for job in jobs:
            backend = self._backend_for(job)
            groups.setdefault(id(backend), (backend, []))[1].append(job)
        return list(groups.values())

    def _finish(self, job: dict, code: int) -> None:
        now = time.time()
        if code != 0:
            self.db.update_job(
                job["id"],
                state="failed",
                exit_code=code,
                message=f"exit code {code}",
                finished_at=now,
            )
            logger.info("Job %s %s failed (exit %s)", job["id"], job["target"], code)
            return
        try:
            ok, message = collect_results(self.config, self.db, job)
        except Exception as e:  # noqa: BLE001 - a bad output must not stop the loop
            ok, message = False, f"collecting results: {type(e).__name__}: {e}"
        self.db.update_job(
            job["id"],
            state="done" if ok else "failed",
            exit_code=code,
            message=message,
            finished_at=now,
        )
        logger.info(
            "Job %s %s %s",
            job["id"],
            job["target"],
            "done" if ok else f"failed: {message}",
        )
        finished = self.db.job(job["id"]) if ok else None
        if finished is not None and finished["stage"] == "reduce":
            try:
                notifications.reduce_finished(self.db, finished)
            except Exception:  # noqa: BLE001 - a notice must not stop the loop
                logger.exception("notifying job %s", job["id"])
        if finished is not None:
            for listener in self.listeners:
                try:
                    listener.job_finished(finished)
                except Exception:  # noqa: BLE001
                    logger.exception("listener failed")

    # Automatic job creation

    def _has_jobs(self, stage: str, target: str) -> list[dict]:
        return [
            j
            for j in self.db.jobs(stage=stage, target=target)
            if j["state"] != "cancelled"
        ]

    def _has_run_jobs(self, stage: str, target: str) -> bool:
        """Whether a per-run stage has a job that stops it being made
        automatically: any but a cancelled one. A person's cancel is final; one
        by the scheduler isn't."""
        return any(
            j["state"] != "cancelled" or is_cancelled_by_person(j)
            for j in self.db.jobs(stage=stage, target=target)
        )

    def _approach_changed(self, plan: Plan, jobs: list[dict]) -> bool:
        return any(
            j["approach"] != plan.approach_name or j["fingerprint"] != plan.fingerprint
            for j in jobs
        )

    def auto_create(self) -> int:
        created = self._auto_create_characterise()
        for row in self.db.runs():
            if row["ready_at"] is None or row["confirmed_at"] is None or row["bad"]:
                continue
            target = run_target(row["run"])
            if self._has_run_jobs("integrate", target):
                continue
            for handle in run_stage_targets(self.config, self.db, row, "integrate"):
                try:
                    plan = plan_for_target(self.config, self.db, "integrate", handle)
                except Unresolvable as e:
                    logger.debug("%s confirmed but unresolvable: %s", handle, e)
                    continue
                create_job(self.config, self.db, plan, requested_by="auto")
                created += 1

        for name in self.config.datasets:
            try:
                plan = plan_reduce(self.config, self.db, name)
            except Unresolvable:
                continue
            if blocked := self._reduce_blocked_for(name):
                logger.debug("Reduce for %s waits: %s", name, blocked)
                continue
            created += self._auto_create_plan(plan)

        for dataset, label in current_products(self.config, self.db):
            try:
                plan = plan_downstream(self.config, self.db, dataset, label)
            except Unresolvable:
                continue
            created += self._auto_create_plan(plan)
        return created + self._auto_create_xes()

    def _reduce_blocked_for(self, name: str) -> str | None:
        """Why a dataset's automatic reduce should wait: a pending run that
        would go into it, or an integrate job for a run that would go in."""
        rule = self.config.datasets[name]
        active = {
            int(job["target"].partition(":")[2])
            for job in self.db.jobs(stage="integrate", states=ACTIVE_STATES)
            if job["target"].startswith("run:")
        }
        for row in self.db.runs():
            if row["ready_at"] is None or row["bad"]:
                continue
            ann = {k: row.get(k) for k in ("sample", "chip", "tags")}
            if not rule.matches(row["run"], ann):
                continue
            if row["confirmed_at"] is None:
                return f"run {row['run']} pending"
            if row["run"] in active:
                return f"run {row['run']} integrating"
        return None

    def _auto_create_xes(self) -> int:
        if not self.config.xes.enabled:
            return 0
        created = 0
        for row in self.db.runs():
            if not xes_processed(self.config, row) or self._has_run_jobs(
                "xes", run_target(row["run"])
            ):
                continue
            for approach in run_approaches(self.config, row, "xes"):
                try:
                    plan = plan_xes(self.config, self.db, row["run"], approach)
                except Unresolvable as e:
                    logger.debug("Run %s: no xes yet: %s", row["run"], e)
                    break
                create_job(self.config, self.db, plan, requested_by="auto")
                created += 1
        for name in self.config.datasets:
            try:
                plan = plan_xes_reduce(self.config, self.db, name)
            except Unresolvable:
                continue
            created += self._auto_create_plan(plan)
        return created

    def _auto_create_characterise(self) -> int:
        if not self.config.characterise.enabled:
            return 0
        created = 0
        for row in self.db.runs():
            if row["ready_at"] is None or row["bad"]:
                continue
            target = run_target(row["run"])
            if self._has_run_jobs("characterise", target):
                continue
            try:
                plan = plan_characterise(self.config, self.db, row["run"])
            except Unresolvable as e:
                logger.debug("Run %s can't be characterised: %s", row["run"], e)
                continue
            create_job(self.config, self.db, plan, requested_by="auto")
            created += 1
        return created

    def _auto_create_plan(self, plan: Plan) -> int:
        if self.db.job_for_hash(plan.stage, plan.target, plan.input_hash):
            return 0
        previous = self._has_jobs(plan.stage, plan.target)
        if previous and self._approach_changed(plan, previous):
            return 0
        create_job(self.config, self.db, plan, requested_by="auto")
        return 1

    # Submission

    def queued_backend(self, job: dict) -> Backend:
        cluster = job.get("queue_backend") or self.config.cluster_for(job["stage"])
        return self.frontend if cluster == "frontend" else self.backend

    def queue_actions(self, job: dict) -> list[QueueAction]:
        separate = self.frontend.name == "frontend" and self.backend.name != "frontend"
        actions: list[QueueAction]
        if job["state"] == "queued":
            actions = ["promote"]
            if separate:
                actions.append(
                    "move_to_backend"
                    if self.queued_backend(job) is self.frontend
                    else "move_to_frontend"
                )
            return actions
        if (
            job["state"] == "submitted"
            and job.get("backend") == CondorBackend.name
            and isinstance(self.backend, CondorBackend)
            and job.get("backend_id")
        ):
            actions = ["boost_condor"]
            if separate and job.get("started_at") is None:
                actions.append("move_to_frontend")
            return actions
        return []

    def change_queue(self, job: dict, action: QueueAction, who: str) -> None:
        if action not in self.queue_actions(job):
            raise ValueError("This action is unavailable in the job's current state")
        if action == "boost_condor":
            assert isinstance(self.backend, CondorBackend)
            self.backend.boost_priority(job)
        elif action == "promote":
            self.db.update_job(job["id"], promoted_at=time.time())
        else:
            destination = "frontend" if action == "move_to_frontend" else "backend"
            fields: dict = {"queue_backend": destination, "promoted_at": time.time()}
            if job["state"] == "submitted":
                assert isinstance(self.backend, CondorBackend)
                self.backend.remove_idle(job)
                fields.update(
                    state="queued",
                    backend=None,
                    backend_id=None,
                    submitted_at=None,
                    started_at=None,
                    message=None,
                )
            self.db.update_job(job["id"], **fields)
        logger.info("%s: %s job %s", who, action, job["id"])

    def active_on_backend(self) -> int:
        """Jobs submitted or running on the backend, not the frontend."""
        front = self.frontend.name
        return self.db.count_active(
            exclude_backend=front if front != self.backend.name else None
        )

    def active_on_frontend(self) -> int:
        """Jobs submitted or running on the frontend, when it is separate."""
        front = self.frontend.name
        if front == self.backend.name:
            return 0
        return self.db.count_active(backend=front)

    def submit_queued(self) -> int:
        # Always backend then frontend, so two schedulers can't deadlock
        with (
            self.shared.lock if self.shared else nullcontext(),
            self.shared_frontend.lock if self.shared_frontend else nullcontext(),
        ):
            return self._submit_queued()

    def _submit_queued(self) -> int:
        front = self.frontend.name
        separate = front != self.backend.name
        slots = self.config.backend.max_in_flight - self.active_on_backend()
        if self.shared is not None:
            slots = min(slots, self.shared.room())
        front_slots = self.config.frontend.max_in_flight - self.active_on_frontend()
        if self.shared_frontend is not None:
            front_slots = min(front_slots, self.shared_frontend.room())
        submitted = 0
        queued = self._queue_order(self.db.jobs(states=("queued",)))
        group_room = self._characterise_group_room(queued)
        char_room = self._characterise_room()
        blockers: dict[str, str | None] = {}
        for job in queued:
            if job["stage"] == "reduce" and job["requested_by"] == "auto":
                name = job["target"].partition(":")[2]
                if name not in blockers:
                    blockers[name] = self._reduce_blocked_for(name)
                if blockers[name]:
                    continue
            if slots <= 0 and front_slots <= 0:
                break
            backend = self.queued_backend(job)
            on_frontend = separate and backend is self.frontend
            if on_frontend:
                if front_slots <= 0:
                    continue
            elif slots <= 0:
                continue
            if (
                not on_frontend
                and job["stage"] == "characterise"
                and char_room is not None
                and char_room <= 0
            ):
                continue
            group = None
            if (
                not on_frontend
                and group_room is not None
                and job["stage"] == "characterise"
            ):
                group = group_room[0].get(_target_run(job))
                if group is not None and group_room[1].get(group, group_room[2]) <= 0:
                    continue
            try:
                plan = plan_for_target(
                    self.config,
                    self.db,
                    job["stage"],
                    job_stage_target(self.config, job),
                    cells=(job.get("inputs") or {}).get("cells"),
                    partial="partial_of" in (job.get("inputs") or {}),
                    approach=job["approach"] if job["stage"] in RUN_STAGES else None,
                    calibrate=(job.get("inputs") or {}).get("calibrate"),
                )
            except Unresolvable as e:
                self.db.update_job(
                    job["id"],
                    state="failed",
                    message=f"no longer resolvable: {e}",
                    finished_at=time.time(),
                )
                continue
            if plan.input_hash != job["input_hash"] and not self._replan(job, plan):
                continue
            if not self._nexus_ready(job, plan):
                continue
            if "nproc" in plan.context and (
                on_frontend or job["stage"] == "characterise"
            ):
                plan.context["nproc"] = (
                    self.config.frontend.nproc if on_frontend else None
                )
            if not self._program_ready(job, plan):
                continue
            try:
                workdir = prepare_workdir(self.config, plan, job["id"], self.db)
                backend_id = backend.submit(job, workdir)
            except Exception as e:  # noqa: BLE001
                logger.exception("Submitting job %s", job["id"])
                self.db.update_job(
                    job["id"],
                    state="failed",
                    message=f"submit failed: {e}",
                    finished_at=time.time(),
                )
                continue
            self.db.update_job(
                job["id"],
                state="submitted",
                **(
                    {"message": None}
                    if job.get("message") in (MAKING_NXS, BUILDING)
                    else {}
                ),
                backend=backend.name,
                backend_id=backend_id,
                submitted_at=time.time(),
            )
            submitted += 1
            if on_frontend:
                front_slots -= 1
                continue
            slots -= 1
            if job["stage"] == "characterise" and char_room is not None:
                char_room -= 1
            if group_room is not None and group is not None:
                room = group_room[1]
                room[group] = room.get(group, group_room[2]) - 1
        return submitted

    def _replan(self, job: dict, plan: Plan) -> bool:
        """A queued job whose inputs changed before submission (new files, a
        new xes version) goes ahead with them, as anyone queueing it with
        current inputs meant, unless its approach changed (that waits for a
        person) or another job already has them. Returns whether it goes."""
        other = self.db.job_for_hash(plan.stage, plan.target, plan.input_hash)
        if (
            job["approach"] != plan.approach_name
            or job["fingerprint"] != plan.fingerprint
            or (other and other["id"] != job["id"] and other["state"] != "cancelled")
        ):
            self.db.update_job(
                job["id"],
                state="cancelled",
                message="inputs changed before submission",
                finished_at=time.time(),
            )
            return False
        inputs = {**plan.inputs, "context": plan.context}
        for key in ("cells", "partial_of", "calibrate"):
            if key in (job.get("inputs") or {}):
                inputs.setdefault(key, job["inputs"][key])
        self.db.update_job(
            job["id"],
            input_hash=plan.input_hash,
            inputs=json.dumps(inputs, default=str),
            workdir=str(plan.workdir(self.config)),
        )
        job.update(input_hash=plan.input_hash, inputs=inputs)
        logger.info(
            "Job %s: inputs changed while queued; going with the new ones", job["id"]
        )
        return True

    def _queue_order(self, queued: list[dict]) -> list[dict]:
        """Promoted jobs first, most recently promoted first. Otherwise,
        oldest first within each tier: a job in PRIORITY_STAGES goes first and a
        characterise rerun (of a run that has had one submitted before) waits
        behind every first one, so rerunning old runs never holds up new data."""
        first: dict[str, int] = {}
        if any(j["stage"] == "characterise" for j in queued):
            for job in self.db.jobs(stage="characterise"):
                if job["submitted_at"] is not None:
                    t = job["target"]
                    first[t] = min(first.get(t, job["id"]), job["id"])

        def key(job: dict) -> tuple[int, float, int]:
            if (promoted := job.get("promoted_at")) is not None:
                return -1, -promoted, -job["id"]
            if job["stage"] in PRIORITY_STAGES:
                return 0, 0, job["id"]
            rerun = (
                job["stage"] == "characterise"
                and first.get(job["target"], job["id"]) < job["id"]
            )
            return 2 if rerun else 1, 0, job["id"]

        return sorted(queued, key=key)

    def _characterise_room(self) -> int | None:
        """How many more characterise jobs `characterise.max_in_flight`
        allows to be submitted now, or None for no limit."""
        limit = self.config.characterise.max_in_flight
        if limit is None:
            return None
        active = self._backend_characterise_jobs()
        return limit - sum(j["state"] != "queued" for j in active)

    def _backend_characterise_jobs(self) -> list[dict]:
        """Active characterise jobs, but not those on the frontend."""
        return [
            j
            for j in self.db.jobs(stage="characterise", states=ACTIVE_STATES)
            if self.frontend is self.backend or j.get("backend") != self.frontend.name
        ]

    def _characterise_group_room(
        self, queued: list[dict]
    ) -> tuple[dict[int, int], dict[int, int], int] | None:
        """For `characterise.max_per_group`: each run's group, how many more
        characterise jobs each group with active ones may have, and the limit
        (for groups with none). None when there's no limit or nothing to limit."""
        limit = self.config.characterise.max_per_group
        if limit is None or not any(j["stage"] == "characterise" for j in queued):
            return None
        groups = fold_groups(self.db.runs(), self.db.detector_counts())
        room: dict[int, int] = {}
        for job in self._backend_characterise_jobs():
            group = groups.get(_target_run(job))
            if job["state"] != "queued" and group is not None:
                room[group] = room.get(group, limit) - 1
        return groups, room, limit

    def prepare_nexus(self) -> int:
        """In the background only: start making the .nxs of each ready run
        not marked bad, so it is there when a person confirms the run (and a
        failure shows in the log before then). Each run is asked about once.
        Returns how many were started."""
        if self.nexus != "background" or not self.config.nexus.enabled:
            return 0
        started = 0
        for row in self.db.runs():
            run = row["run"]
            if run in self._nexus_asked or row["ready_at"] is None or row["bad"]:
                continue
            self._nexus_asked.add(run)
            try:
                state, _ = nexus.status(nexus_target(self.config, self.db, run))
            except Unresolvable:
                continue  # not a Rayonix run
            started += state == "making"
        return started

    def _pin_dir(self) -> Path:
        return self.config.visit.proc_path() / ".pal-bin"

    def _program_ready(self, job: dict, plan: Plan) -> bool:
        """Whether the job can go as far as its programs (quicken, xes) are
        concerned. If the approach runs one from a build tree, the job runs a
        copy (made here, logged), and waits while a build is under way. A
        copy that doesn't run fails the job."""
        for key in PINNED_PROGRAMS:
            command = plan.context.get(key)
            if not command or f"{{{{ {key} }}}}" not in (plan.approach.script or ""):
                continue
            self.pinner.cache_dir = self._pin_dir()
            try:
                program, record = self.pinner.program(command)
            except NotReady as e:
                logger.info("Job %s waits: %s", job["id"], e)
                if job.get("message") != BUILDING:
                    self.db.update_job(job["id"], message=BUILDING)
                return False
            except CopyFailed as e:
                logger.warning("Job %s: %s", job["id"], e)
                self.db.update_job(
                    job["id"], state="failed", message=str(e), finished_at=time.time()
                )
                return False
            if record is not None:
                plan.context[key] = program
                plan.context[f"{key}_copy"] = record
                job["inputs"] = {**(job.get("inputs") or {}), key: record}
                self.db.update_job(
                    job["id"], inputs=json.dumps(job["inputs"], default=str)
                )
        return True

    def _nexus_ready(self, job: dict, plan: Plan) -> bool:
        """Whether the job can go: its run's .nxs is made, or it reads none.
        A job whose .nxs can't be made fails here, since its script won't
        make it."""
        if not plan.context.get("nxs_file"):
            return True
        try:
            target = nexus_target(self.config, self.db, int(plan.context["run"]))
            state, message = nexus.status(target, background=self.nexus == "background")
        except Unresolvable as e:
            state, message = "failed", f"no .nxs: {e}"
        if state == "making":
            if job.get("message") != MAKING_NXS:
                self.db.update_job(job["id"], message=MAKING_NXS)
            return False
        if state == "failed":
            logger.warning("Job %s: %s", job["id"], message)
            self.db.update_job(
                job["id"], state="failed", message=message, finished_at=time.time()
            )
            return False
        return True

    # Human actions

    def request(
        self,
        stage: str,
        targets: list[str],
        who: str | None,
        force: bool = False,
        calibrate: dict | None = None,
    ) -> dict[str, str]:
        """Queue jobs for targets with their current inputs. Returns
        per-target outcome. A target already done with them is skipped unless
        `force` (to run again what the inputs don't capture, such as a new
        build of the program); one with a job under way always is.
        `calibrate`: an xes_calibrate job's options."""
        outcome: dict[str, str] = {}
        skip = ACTIVE_STATES if force else (*ACTIVE_STATES, "done")
        for target in targets:
            try:
                plan = plan_for_target(
                    self.config, self.db, stage, target, calibrate=calibrate
                )
            except Unresolvable as e:
                outcome[target] = f"not queued: {e}"
                continue
            outcome[target] = self._queue(plan, who, skip)
        return outcome

    def _queue(self, plan: Plan, who: str | None, skip: tuple[str, ...]) -> str:
        existing = self.db.job_for_hash(plan.stage, plan.target, plan.input_hash)
        if existing and existing["state"] in skip:
            return f"already {existing['state']} (job {existing['id']})"
        job_id = create_job(self.config, self.db, plan, requested_by=who)
        return f"queued (job {job_id})"

    def reprocess_stale(
        self, stage: str, who: str | None, targets: list[str] | None = None
    ) -> dict[str, str]:
        from .pipeline import all_targets

        candidates = targets or all_targets(self.config, self.db)[stage]
        stale = [
            t
            for t in candidates
            if target_state(self.config, self.db, stage, t).status == "stale"
        ]
        return self.request(stage, stale, who)

    def cancel(self, job_id: int, who: str | None = None) -> bool:
        """Cancel an active job. Returns whether it was one."""
        job = self.db.job(job_id)
        if job is None or job["state"] not in ACTIVE_STATES:
            return False
        if job["state"] != "queued":
            self._backend_for(job).cancel(job)
        self.db.update_job(
            job_id,
            state="cancelled",
            message=f"{CANCELLED_BY}{who or 'user'}",
            finished_at=time.time(),
        )
        return True

    def hold(self, job_id: int, who: str | None) -> bool:
        """Hold an active job at a person's request: it won't be submitted
        while held, and one that is in the backend's queue (submitted, or held
        by the batch system) is removed from it. A running job can't be held
        (its work would be lost): raise for those, and for jobs no longer
        active. Returns whether it was newly held."""
        job = self.db.job(job_id)
        if job is None or job["state"] not in ACTIVE_STATES:
            raise ValueError(f"not active: {job['state'] if job else 'no such job'}")
        if job["state"] == "running":
            raise ValueError("a running job can't be held")
        if job.get("held_by"):
            return False  # already held by a person
        if job["state"] in ("submitted", "held"):
            self._backend_for(job).cancel(job)
        self.db.update_job(
            job_id,
            state="held",
            held_at=time.time(),
            held_by=who or "user",
        )
        logger.info("Job %s held by %s", job_id, who or "user")
        return True

    def unhold(self, job_id: int, who: str | None) -> bool:
        """Release a job a person held: it goes back to the queue. Raise if it
        isn't one."""
        job = self.db.job(job_id)
        if job is None or job["state"] not in ACTIVE_STATES or not job.get("held_by"):
            raise ValueError(f"not held: {job['state'] if job else 'no such job'}")
        self.db.update_job(job_id, state="queued", held_at=None, held_by=None)
        logger.info("Job %s released from its hold by %s", job_id, who or "user")
        return True

    def retry(self, job_id: int, who: str | None) -> str:
        """Run a held or failed job's target again with its current inputs.
        A held job is removed from the queue first. Unless the target couldn't
        be queued, the old job is cleared. Returns the outcome."""
        job = self.db.job(job_id)
        if job is None:
            return "no such job"
        if job["state"] not in ("held", "failed"):
            return f"not retried: {job['state']}"
        if job["state"] == "held":
            self._backend_for(job).cancel(job)
            reason = job.get("message") or "held"
            self.db.update_job(
                job_id,
                state="cancelled",
                message=f"removed to retry; was held: {reason}",
                finished_at=time.time(),
                held_at=None,
                held_by=None,
            )
        target = job_stage_target(self.config, job)
        result = self.request(
            job["stage"],
            [target],
            who,
            calibrate=(job.get("inputs") or {}).get("calibrate"),
        )[target]
        # The new attempt supersedes this one, so it leaves the failed list
        if not result.startswith("not queued"):
            self.db.set_cleared([job_id], who, True)
        return result

    def request_calibration(
        self, run: int, options: dict, who: str | None, force: bool = False
    ) -> tuple[int | None, str]:
        """Queue an XES calibration from a run (options: see
        pipeline.calibrate_options). If one with the same inputs is under
        way, or done (unless `force`), that one is the answer. A new one is
        a person's request: it goes to the front of the queue (promoted) and
        the queue is submitted at once, not at the next tick. Returns (job
        id, outcome)."""
        target = run_target(run)
        try:
            plan = plan_for_target(
                self.config, self.db, "xes_calibrate", target, calibrate=options
            )
        except Unresolvable as e:
            return None, f"not queued: {e}"
        existing = self.db.job_for_hash(plan.stage, plan.target, plan.input_hash)
        if existing and (
            existing["state"] in ACTIVE_STATES
            or (existing["state"] == "done" and not force)
        ):
            # The same calibration again: a dropped one comes back
            if self.db.set_dropped(existing["id"], who, False):
                return existing["id"], f"brought back (job {existing['id']})"
            return existing["id"], f"already {existing['state']} (job {existing['id']})"
        job_id = create_job(self.config, self.db, plan, requested_by=who)
        # Its priority is upped on its own, and the queue goes now
        self.db.update_job(job_id, promoted_at=time.time())
        self.submit_queued()
        return job_id, f"queued (job {job_id})"

    def reduce_now(
        self, dataset: str, who: str | None, stage: str = "reduce"
    ) -> dict[str, str]:
        """Reduce (or xes_reduce) a dataset now; if it is incomplete, over the
        runs with results so far (plan_reduce's `partial`). The complete
        reduce still follows."""
        target = dataset_target(dataset)
        try:
            plan = plan_for_target(self.config, self.db, stage, target, partial=True)
        except Unresolvable as e:
            return {target: f"not queued: {e}"}
        if stage == "reduce":
            existing = self.db.job_for_hash(plan.stage, plan.target, plan.input_hash)
            if (
                existing
                and existing["state"] == "queued"
                and existing["requested_by"] == "auto"
            ):
                self.db.update_job(existing["id"], requested_by=who)
                return {target: f"queued (job {existing['id']})"}
        if stage == "xes_reduce":
            # One XES reduce at a time: the new one replaces those over fewer runs
            blocker, replaced = xes_reduce_now(self.db, plan)
            if blocker:
                return {target: blocker}
            for job in replaced:
                self.cancel(
                    job["id"], f"{who or 'user'} (XES reduce now over more runs)"
                )
        return {target: self._queue(plan, who, (*ACTIVE_STATES, "done"))}


CANCELLED_BY = "cancelled by "
# Queued jobs of these stages are submitted before any others
PRIORITY_STAGES = ("xes", "xes_reduce", "reduce")


def active_xes_reduce(db: Database, plan: Plan) -> dict | None:
    """The queued or running xes_reduce job that already does what `plan`
    would: one with the same inputs, or one summing at least as many runs."""
    n = len(plan.inputs["xes_jobs"])
    for job in db.jobs(stage=plan.stage, target=plan.target, states=ACTIVE_STATES):
        runs = len((job.get("inputs") or {}).get("xes_jobs") or [])
        if job["input_hash"] == plan.input_hash or runs >= n:
            return job
    return None


def xes_reduce_now(db: Database, plan: Plan) -> tuple[str | None, list[dict]]:
    """For an xes_reduce plan made for "reduce now": why queuing it would do
    nothing (a job with these inputs is active or done, or an active one sums
    at least as many runs), else None and the active jobs over fewer runs
    that it replaces."""
    existing = db.job_for_hash(plan.stage, plan.target, plan.input_hash)
    if existing and existing["state"] in (*ACTIVE_STATES, "done"):
        return f"already {existing['state']} (job {existing['id']})", []
    n = len(plan.inputs["xes_jobs"])
    active = db.jobs(stage=plan.stage, target=plan.target, states=ACTIVE_STATES)
    for job in active:
        runs = len((job.get("inputs") or {}).get("xes_jobs") or [])
        if runs >= n:
            return f"job {job['id']} ({job['state']}) already sums {runs} runs", []
    return None, active


# Context keys naming a program a job runs that may be in a build tree
PINNED_PROGRAMS = ("quicken", "xes")


def is_cancelled_by_person(job: dict) -> bool:
    return job["state"] == "cancelled" and (job.get("message") or "").startswith(
        CANCELLED_BY
    )


def _target_run(job: dict) -> int:
    return int(job["target"].partition(":")[2])
