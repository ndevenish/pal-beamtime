"""Decide what to run, submit it, and follow it to completion.

Automatic rules (anything else needs a person):
  - characterise (if enabled): a ready run with no sample that has never had
    a job (one a person cancelled counts). Its result only suggests a sample; a
    person still confirms.
  - integrate: a confirmed, ready run that has never had a job.
  - reduce: a dataset whose member runs are all complete, unless the reduce
    approach changed since its last job.
  - downstream: a current reduce product, unless the downstream approach
    changed since its last job.
Jobs are created `queued`, and submitted only while fewer than
`backend.max_in_flight` are active, and characterise jobs only while fewer
than `characterise.max_in_flight` in all, and fewer than
`characterise.max_per_group` from the same group of runs (fold.py), are
submitted or running. The server starts making each run's .nxs once the run is ready; a job that reads it waits, queued, until it exists
(see nexus.py).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Literal, Protocol

from . import nexus
from .config import Config
from .db import ACTIVE_STATES, Database, read_started
from .fold import fold_groups
from .jobs import (
    Backend,
    collect_results,
    create_job,
    make_backend,
    prepare_workdir,
    read_exit_code,
)
from .pipeline import (
    Plan,
    Unresolvable,
    current_products,
    dataset_target,
    nexus_target,
    plan_characterise,
    plan_downstream,
    plan_for_target,
    plan_integrate,
    plan_reduce,
    run_target,
    target_state,
)

logger = logging.getLogger(__name__)

MAKING_NXS = "waiting for its .nxs"


class Listener(Protocol):
    def run_ready(self, run: int) -> None: ...

    def job_finished(self, job: dict) -> None: ...


class Scheduler:
    def __init__(
        self,
        config: Config,
        db: Database,
        backend: Backend | None = None,
        listeners: list[Listener] | None = None,
        nexus: Literal["background", "inline"] = "inline",
    ):
        """`nexus`: how to make a run's .nxs before submitting a job that
        reads it. The server makes them in the `background`; one-off commands
        `inline`. Job scripts never make it themselves."""
        self.config = config
        self.db = db
        self.backend = backend or make_backend(config)
        self.listeners = listeners or []
        self.nexus = nexus
        # Runs whose .nxs has been asked for since this scheduler started
        self._nexus_asked: set[int] = set()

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
                pending_poll.append(job)
                continue
            self._finish(job, code)
            finished += 1
        if pending_poll:
            for job_id, (state, message) in self.backend.poll(pending_poll).items():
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
        return finished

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
            if self._has_jobs("integrate", target):
                continue
            try:
                plan = plan_integrate(self.config, self.db, row["run"])
            except Unresolvable as e:
                logger.debug("Run %s confirmed but unresolvable: %s", row["run"], e)
                continue
            create_job(self.config, self.db, plan, requested_by="auto")
            created += 1

        for name in self.config.datasets:
            try:
                plan = plan_reduce(self.config, self.db, name)
            except Unresolvable:
                continue
            created += self._auto_create_plan(plan)

        for dataset, label in current_products(self.config, self.db):
            try:
                plan = plan_downstream(self.config, self.db, dataset, label)
            except Unresolvable:
                continue
            created += self._auto_create_plan(plan)
        return created

    def _auto_create_characterise(self) -> int:
        if not self.config.characterise.enabled:
            return 0
        created = 0
        for row in self.db.runs():
            if row["ready_at"] is None or row["bad"] or row.get("sample"):
                continue
            target = run_target(row["run"])
            # A person's cancel is final; one by the scheduler isn't
            if any(
                j["state"] != "cancelled" or is_cancelled_by_person(j)
                for j in self.db.jobs(stage="characterise", target=target)
            ):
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

    def submit_queued(self) -> int:
        self._cancel_characterise_with_sample()
        slots = self.config.backend.max_in_flight - self.db.count_active()
        if slots <= 0:
            return 0
        submitted = 0
        queued = sorted(self.db.jobs(states=("queued",)), key=lambda j: j["id"])
        group_room = self._characterise_group_room(queued)
        char_room = self._characterise_room()
        for job in queued:
            if submitted >= slots:
                break
            if (
                job["stage"] == "characterise"
                and char_room is not None
                and char_room <= 0
            ):
                continue
            group = None
            if group_room is not None and job["stage"] == "characterise":
                group = group_room[0].get(_target_run(job))
                if group is not None and group_room[1].get(group, group_room[2]) <= 0:
                    continue
            try:
                plan = plan_for_target(
                    self.config, self.db, job["stage"], job["target"]
                )
            except Unresolvable as e:
                self.db.update_job(
                    job["id"],
                    state="failed",
                    message=f"no longer resolvable: {e}",
                    finished_at=time.time(),
                )
                continue
            if plan.input_hash != job["input_hash"]:
                self.db.update_job(
                    job["id"],
                    state="cancelled",
                    message="inputs changed before submission",
                    finished_at=time.time(),
                )
                continue
            if not self._nexus_ready(job, plan):
                continue
            try:
                workdir = prepare_workdir(self.config, plan, job["id"])
                backend_id = self.backend.submit(job, workdir)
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
                **({"message": None} if job.get("message") == MAKING_NXS else {}),
                backend=self.backend.name,
                backend_id=backend_id,
                submitted_at=time.time(),
            )
            submitted += 1
            if job["stage"] == "characterise" and char_room is not None:
                char_room -= 1
            if group_room is not None and group is not None:
                room = group_room[1]
                room[group] = room.get(group, group_room[2]) - 1
        return submitted

    def _cancel_characterise_with_sample(self) -> None:
        """Cancel queued automatic characterise jobs whose run has been given
        a sample, whether or not a limit would let them go yet."""
        for job in self.db.jobs(stage="characterise", states=("queued",)):
            if job["requested_by"] != "auto":
                continue
            run = self.db.run(_target_run(job)) or {}
            if run.get("sample"):
                self.db.update_job(
                    job["id"],
                    state="cancelled",
                    message="sample assigned before it started",
                    finished_at=time.time(),
                )

    def _characterise_room(self) -> int | None:
        """How many more characterise jobs `characterise.max_in_flight`
        allows to be submitted now, or None for no limit."""
        limit = self.config.characterise.max_in_flight
        if limit is None:
            return None
        active = self.db.jobs(stage="characterise", states=ACTIVE_STATES)
        return limit - sum(j["state"] != "queued" for j in active)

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
        for job in self.db.jobs(stage="characterise", states=ACTIVE_STATES):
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
        self, stage: str, targets: list[str], who: str | None
    ) -> dict[str, str]:
        """Queue jobs for targets with their current inputs. Returns per-target outcome."""
        outcome: dict[str, str] = {}
        for target in targets:
            try:
                plan = plan_for_target(self.config, self.db, stage, target)
            except Unresolvable as e:
                outcome[target] = f"not queued: {e}"
                continue
            existing = self.db.job_for_hash(stage, target, plan.input_hash)
            if existing and existing["state"] in (*ACTIVE_STATES, "done"):
                outcome[target] = f"already {existing['state']} (job {existing['id']})"
                continue
            job_id = create_job(self.config, self.db, plan, requested_by=who)
            outcome[target] = f"queued (job {job_id})"
        return outcome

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
            self.backend.cancel(job)
        self.db.update_job(
            job_id,
            state="cancelled",
            message=f"{CANCELLED_BY}{who or 'user'}",
            finished_at=time.time(),
        )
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
            self.backend.cancel(job)
            reason = job.get("message") or "held"
            self.db.update_job(
                job_id,
                state="cancelled",
                message=f"removed to retry; was held: {reason}",
                finished_at=time.time(),
            )
        result = self.request(job["stage"], [job["target"]], who)[job["target"]]
        # The new attempt supersedes this one, so it leaves the failed list
        if not result.startswith("not queued"):
            self.db.set_cleared([job_id], who, True)
        return result

    def reduce_now(self, dataset: str, who: str | None) -> dict[str, str]:
        return self.request("reduce", [dataset_target(dataset)], who)


CANCELLED_BY = "cancelled by "


def is_cancelled_by_person(job: dict) -> bool:
    return job["state"] == "cancelled" and (job.get("message") or "").startswith(
        CANCELLED_BY
    )


def _target_run(job: dict) -> int:
    return int(job["target"].partition(":")[2])
