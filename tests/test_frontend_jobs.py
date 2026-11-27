"""Jobs pal runs itself on the server machine (`characterise.cluster: frontend`)."""

import json
import os
import socket
import time
from pathlib import Path

from conftest import QUICKEN_DATA, FakeBackend, write_quicken_outputs
from test_scheduler import run_until_idle, setup

from pal.jobs import EXIT_FILE, DetachedBackend, _proc_start_time
from pal.scheduler import Scheduler
from pal.watcher import Watcher

FRONTEND = {
    "characterise": {"enabled": True, "samples": ["cld"], "cluster": "frontend"}
}


class HoldingBackend:
    """Accepts jobs and leaves them running until `finish`."""

    def __init__(self, name: str):
        self.name = name
        self.submitted: list[dict] = []
        self.workdirs: dict[int, Path] = {}

    def submit(self, job: dict, workdir: Path) -> str:
        self.submitted.append(job)
        self.workdirs[job["id"]] = workdir
        return f"{self.name}-{job['id']}"

    def poll(self, jobs):
        return {j["id"]: ("running", None) for j in jobs}

    def cancel(self, job):
        pass

    def finish(self, job_id: int) -> None:
        workdir = self.workdirs[job_id]
        write_quicken_outputs(workdir)
        (workdir / EXIT_FILE).write_text("0")


def _scheduler(factory, db, clock, runs, updates=None):
    config, _, backend = setup(factory, db, clock, runs, updates=updates or FRONTEND)
    frontend = HoldingBackend("frontend")
    return config, Scheduler(config, db, backend, frontend=frontend), backend, frontend


def test_one_at_a_time_oldest_first(factory, db, clock):
    config, scheduler, backend, frontend = _scheduler(factory, db, clock, [3, 1, 2])
    scheduler.tick()
    assert [j["target"] for j in frontend.submitted] == ["run:1"]
    assert backend.submitted == []
    scheduler.tick()
    assert len(frontend.submitted) == 1  # still running

    frontend.finish(frontend.submitted[0]["id"])
    scheduler.tick()
    job = db.jobs(stage="characterise", target="run:1")[0]
    assert job["state"] == "done" and job["backend"] == "frontend"
    assert job["stats"]["hits"] == 5
    assert [j["target"] for j in frontend.submitted] == ["run:1", "run:2"]


def test_reruns_wait_behind_first_characterisations(factory, db, clock):
    config, scheduler, backend, frontend = _scheduler(factory, db, clock, [1, 2])
    scheduler.tick()
    frontend.finish(frontend.submitted[0]["id"])
    scheduler.tick()  # run 1 done; run 2 started
    assert [j["target"] for j in frontend.submitted] == ["run:1", "run:2"]
    # A person reruns run 1, then runs 3 and 4 arrive
    rerun = db.jobs(stage="characterise", target="run:1")[0]
    db.update_job(rerun["id"], state="failed")
    assert scheduler.retry(rerun["id"], "me").startswith("queued")
    for run in (3, 4):
        factory.add_run(run)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    for _ in range(4):
        frontend.finish(frontend.submitted[-1]["id"])
        scheduler.tick()
    assert [j["target"] for j in frontend.submitted] == [
        "run:1",
        "run:2",
        "run:3",
        "run:4",
        "run:1",
    ]


def test_a_job_cancelled_before_it_ran_doesnt_make_a_rerun(factory, db, clock):
    config, scheduler, backend, frontend = _scheduler(factory, db, clock, [1, 2])
    scheduler.auto_create()
    first = db.jobs(stage="characterise", target="run:2")[0]
    db.update_job(first["id"], state="cancelled", message="inputs changed")
    scheduler.auto_create()  # run 2's again, now newest
    scheduler.tick()
    frontend.finish(frontend.submitted[0]["id"])
    scheduler.tick()
    assert [j["target"] for j in frontend.submitted] == ["run:1", "run:2"]


def test_frontend_jobs_leave_the_backend_free(factory, db, clock):
    factory.data["backend"] = {"kind": "dry-run", "max_in_flight": 1}
    config, scheduler, backend, frontend = _scheduler(factory, db, clock, [1, 2])
    db.annotate([1, 2], {"sample": "cld"})
    db.confirm([1, 2], "test")
    scheduler.tick()
    # One characterise here, and integrate on the backend, one at a time
    assert len(frontend.submitted) == 1
    assert [j["stage"] for j in backend.submitted] == ["integrate"]
    run_until_idle(scheduler)
    assert [j["target"] for j in backend.submitted] == ["run:1", "run:2"]


def test_backend_characterise_limits_dont_apply(factory, db, clock):
    updates = {
        "characterise": {**FRONTEND["characterise"], "max_in_flight": 1},
        "frontend": {"max_in_flight": 3},
    }
    config, scheduler, backend, frontend = _scheduler(
        factory, db, clock, [1, 2, 3, 4], updates
    )
    scheduler.tick()
    assert len(frontend.submitted) == 3


def test_frontend_nproc_in_the_script(factory, db, clock):
    updates = {**FRONTEND, "frontend": {"nproc": 6}}
    config, scheduler, backend, frontend = _scheduler(factory, db, clock, [1], updates)
    scheduler.tick()
    script = (frontend.workdirs[frontend.submitted[0]["id"]] / "job.sh").read_text()
    assert "NPROC=6\n" in script and "_CONDOR_JOB_AD" not in script


def test_cancel_and_poll_go_to_the_jobs_backend(factory, db, clock):
    config, scheduler, backend, frontend = _scheduler(factory, db, clock, [1])
    cancelled = []
    frontend.cancel = cancelled.append  # type: ignore[method-assign]
    scheduler.tick()
    job = db.jobs(stage="characterise")[0]
    assert scheduler.cancel(job["id"], "me")
    assert [j["id"] for j in cancelled] == [job["id"]]


# The detached runner itself


def _workdir(tmp_path: Path, body: str) -> Path:
    workdir = tmp_path / "job"
    workdir.mkdir()
    (workdir / "run.sh").write_text(
        f'set -e\ncd "$(dirname "$0")"\ntrap \'echo $? > {EXIT_FILE}\' EXIT\n{body}\n'
    )
    return workdir


def _wait(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_proc_start_time():
    assert _proc_start_time(os.getpid()) is not None
    assert _proc_start_time(2**22 + 12345) is None


def test_detached_job_outlives_its_starter(tmp_path):
    workdir = _workdir(tmp_path, "sleep 0.5\necho hi")
    runner = DetachedBackend()
    job = {"id": 1, "workdir": str(workdir)}
    job["backend_id"] = runner.submit(job, workdir)
    host, pid, start = job["backend_id"].rsplit(":", 2)
    assert host == socket.gethostname() and int(start) > 0
    assert runner.poll([job]) == {1: ("running", None)}

    # Another pal process (a restarted server, or the next `pal tick`)
    other = DetachedBackend()
    assert other.poll([job]) == {1: ("running", None)}
    _wait(lambda: (workdir / EXIT_FILE).is_file())
    runner.poll([job])  # reaps it
    assert other.poll([job])[1][0] == "lost"  # the scheduler then reads the code
    assert (workdir / EXIT_FILE).read_text().strip() == "0"
    assert (workdir / "job.log").read_text() == "hi\n"


def test_cancel_kills_the_job_and_its_children(tmp_path):
    workdir = _workdir(tmp_path, "sleep 30 & wait")
    runner = DetachedBackend()
    job = {"id": 1, "workdir": str(workdir)}
    job["backend_id"] = runner.submit(job, workdir)
    pid = int(job["backend_id"].split(":")[1])
    runner.cancel(job)
    _wait(lambda: runner.poll([job])[1][0] == "lost")
    assert (workdir / EXIT_FILE).is_file()
    # Nothing left in its process group
    _wait(lambda: not any(_in_group(p, pid) for p in os.listdir("/proc")))


def _in_group(entry: str, pgid: int) -> bool:
    if not entry.isdigit():
        return False
    try:
        stat = Path(f"/proc/{entry}/stat").read_text()
    except OSError:
        return False
    fields = stat[stat.rindex(")") + 2 :].split()
    return fields[0] != "Z" and int(fields[2]) == pgid


def test_job_on_another_host_is_left_alone(tmp_path):
    runner = DetachedBackend()
    job = {"id": 1, "workdir": str(tmp_path), "backend_id": "elsewhere:123:456"}
    assert runner.poll([job]) == {1: ("running", "on elsewhere")}
    runner.cancel(job)  # nothing to do here


def test_characterise_end_to_end_with_a_fake_quicken(factory, db, clock, tmp_path):
    quicken = tmp_path / "quicken"
    quicken.write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == --version ]]; then echo "quicken 9.9"; exit 0; fi\n'
        f'cp "{QUICKEN_DATA}/screen.json" "{QUICKEN_DATA}/hits.txt" .\n'
        'for a in "$@"; do\n'
        f'  [[ "$a" == output.cells=* ]] && cp "{QUICKEN_DATA}/cells.json" "${{a#*=}}"\n'
        "done\n"
        'echo "$@" > args.txt\n'
    )
    quicken.chmod(0o755)
    factory.data["software"] = {"quicken": str(quicken)}
    factory.data["backend"] = {"kind": "condor"}
    config, _, backend = setup(factory, db, clock, [1], updates=FRONTEND)
    scheduler = Scheduler(config, db, FakeBackend())
    assert isinstance(scheduler.frontend, DetachedBackend)
    scheduler.tick()
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "submitted" and job["backend"] == "frontend"
    _wait(lambda: (Path(job["workdir"]) / EXIT_FILE).is_file())
    scheduler.tick()
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "done", job["message"]
    assert job["stats"]["quicken_version"] == "quicken 9.9"
    assert job["stats"]["cells"]["status"] == "decisive"
    args = (Path(job["workdir"]) / "args.txt").read_text()
    assert "--nproc 8" in args and "cell.candidate=cld:" in args
    assert json.loads((Path(job["workdir"]) / "job.json").read_text())["job_id"]
