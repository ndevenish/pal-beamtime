"""run.sh: runs job.sh, timestamping each output line, then writes the exit code."""

import re
import subprocess
import time
from pathlib import Path

import pytest
from test_scheduler import setup

from pal.config import Approach
from pal.jobs import EXIT_FILE, DetachedBackend, parse_dimple_log, prepare_workdir
from pal.pipeline import plan_integrate

STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d ")


def _workdir(factory, db, clock, body: str) -> Path:
    config, _, _ = setup(factory, db, clock, [1])
    db.annotate([1], {"sample": "cld"})
    plan = plan_integrate(config, db, 1)
    plan.approach = Approach(script=body)
    return prepare_workdir(config, plan, 1)


def _run(workdir: Path) -> None:
    log = (workdir / "job.log").open("wb")
    subprocess.run(["bash", str(workdir / "run.sh")], stdout=log, stderr=log)


def test_every_line_is_timestamped(factory, db, clock):
    workdir = _workdir(factory, db, clock, "echo out\necho err >&2\nprintf 'a\\nb\\n'")
    before = time.strftime("%Y-%m-%dT%H:%M:%S")
    _run(workdir)
    lines = (workdir / "job.log").read_text().splitlines()
    assert [STAMP.sub("", line) for line in lines] == ["out", "err", "a", "b"]
    assert all(STAMP.match(line) for line in lines)
    assert lines[0][:19] >= before
    assert (workdir / EXIT_FILE).read_text().strip() == "0"
    assert (workdir / ".started").is_file()
    # The approach is in job.sh, not run.sh
    assert "echo out" in (workdir / "job.sh").read_text()
    assert "echo out" not in (workdir / "run.sh").read_text()


@pytest.mark.parametrize(
    ("body", "code"),
    [("exit 3", 3), ("false\necho never", 1), ("ls /nonexistent | cat", 2)],
)
def test_the_exit_code_is_the_jobs(factory, db, clock, body, code):
    workdir = _workdir(factory, db, clock, body)
    _run(workdir)
    assert (workdir / EXIT_FILE).read_text().strip() == str(code)
    assert "never" not in (workdir / "job.log").read_text()


def test_an_unfinished_last_line_is_kept(factory, db, clock):
    workdir = _workdir(factory, db, clock, "printf 'no newline'")
    _run(workdir)
    assert STAMP.sub("", (workdir / "job.log").read_text()) == "no newline\n"


def test_cancel_stops_the_whole_job(factory, db, clock):
    workdir = _workdir(factory, db, clock, "echo started\nsleep 30\necho never")
    runner = DetachedBackend()
    job = {"id": 1, "workdir": str(workdir)}
    job["backend_id"] = runner.submit(job, workdir)
    deadline = time.time() + 10
    while "started" not in (workdir / "job.log").read_text():
        assert time.time() < deadline
        time.sleep(0.05)
    runner.cancel(job)
    while runner.poll([job])[1][0] != "lost":
        assert time.time() < deadline
        time.sleep(0.05)
    assert (workdir / EXIT_FILE).is_file()
    assert "never" not in (workdir / "job.log").read_text()
    assert (
        subprocess.run(["pgrep", "-f", str(workdir)], capture_output=True).stdout == b""
    )


def test_dimple_results_read_through_timestamps():
    text = "2026-11-28T02:31:05 refmac5 ... R/Rfree 0.3000/0.3400 -> 0.2011/0.2412\n"
    assert parse_dimple_log(text) == {"r_work": 0.2011, "r_free": 0.2412}
