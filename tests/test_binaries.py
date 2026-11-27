"""Copies of programs in a build tree (target/<profile>/...)."""

import logging
import os
import time
from pathlib import Path

import pytest
from conftest import QUICKEN_DATA
from test_scheduler import run_until_idle, setup

from pal.binaries import SETTLE_SECONDS, CopyFailed, NotReady, Pinner, build_dir
from pal.jobs import EXIT_FILE


def _program(path: Path, version: str, age: float = 60) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\necho {version}\n")
    path.chmod(0o755)
    then = time.time() - age
    os.utime(path, (then, then))
    return path


def test_build_dir():
    assert build_dir(Path("/q/target/release/quicken")) == "target/release"
    assert build_dir(Path("/q/target/debug/quicken")) == "target/debug"
    assert build_dir(Path("/q/target/x86_64/release/quicken")) == "target/x86_64"
    assert build_dir(Path("/q/target/quicken")) is None  # not in target/<something>
    assert build_dir(Path("/opt/bin/quicken")) is None
    assert build_dir(Path("/targets/release/quicken")) is None


def test_outside_a_build_tree_is_used_as_is(tmp_path):
    pinner = Pinner(tmp_path / "cache")
    program = _program(tmp_path / "bin" / "quicken", "v1")
    assert pinner.program(str(program)) == (str(program), None)
    assert pinner.program("quicken") == ("quicken", None)
    assert not (tmp_path / "cache").exists()


def test_one_copy_per_build(tmp_path, caplog):
    pinner = Pinner(tmp_path / "cache")
    program = _program(tmp_path / "q" / "target" / "release" / "quicken", "v1")
    with caplog.at_level(logging.INFO, logger="pal.binaries"):
        first, record = pinner.program(str(program))
    assert Path(first).parent == tmp_path / "cache"
    assert Path(first).read_text() == program.read_text()
    assert record is not None and record["source"] == str(program)
    assert "under a build directory (target/release)" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="pal.binaries"):
        assert pinner.program(str(program))[0] == first  # reused, quietly
    assert caplog.text == ""

    # A rebuild: a new copy; the old one, which jobs may be running, stays
    _program(program, "v2")
    second, _ = pinner.program(str(program))
    assert second != first
    assert "v1" in Path(first).read_text() and "v2" in Path(second).read_text()
    # A fresh Pinner (a restarted server) finds the existing copy
    assert Pinner(tmp_path / "cache").program(str(program))[0] == second


def test_waits_while_it_is_being_built(tmp_path):
    pinner = Pinner(tmp_path / "cache")
    program = _program(
        tmp_path / "target" / "release" / "quicken", "v1", age=SETTLE_SECONDS / 2
    )
    with pytest.raises(NotReady):
        pinner.program(str(program))
    assert not (tmp_path / "cache").exists()


def test_a_copy_that_doesnt_run_is_refused(tmp_path):
    pinner = Pinner(tmp_path / "cache")
    program = _program(tmp_path / "target" / "release" / "quicken", "v1")
    program.write_text("#!/bin/bash\nexit 3\n")
    os.utime(program, (time.time() - 60, time.time() - 60))
    with pytest.raises(CopyFailed, match="exit 3"):
        pinner.program(str(program))
    assert list((tmp_path / "cache").iterdir()) == []
    with pytest.raises(CopyFailed, match="doesn't exist"):
        pinner.program(str(tmp_path / "target" / "release" / "nope"))


def _fake_quicken(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == --version ]]; then echo "quicken dev"; exit 0; fi\n'
        f'cp "{QUICKEN_DATA}/screen.json" "{QUICKEN_DATA}/hits.txt" .\n'
    )
    path.chmod(0o755)
    then = time.time() - 60
    os.utime(path, (then, then))
    return path


def test_jobs_run_the_copy(factory, db, clock):
    quicken = _fake_quicken(
        factory.root / "quickening" / "target" / "release" / "quicken"
    )
    factory.data["software"] = {"quicken": str(quicken)}
    config, scheduler, backend = setup(
        factory, db, clock, [1], updates={"characterise": {"enabled": True}}
    )
    scheduler.tick()
    job = db.jobs(stage="characterise")[0]
    copy = Path(job["inputs"]["quicken"]["copy"])
    assert copy.parent == config.visit.proc_path() / ".pal-bin" and copy.is_file()
    script = (Path(job["workdir"]) / "run.sh").read_text()
    assert f'"{copy}" screen' in script and str(quicken) not in script


def test_a_job_waits_for_a_build_to_settle(factory, db, clock):
    quicken = _fake_quicken(factory.root / "target" / "release" / "quicken")
    os.utime(quicken)  # just built
    factory.data["software"] = {"quicken": str(quicken)}
    config, scheduler, backend = setup(
        factory, db, clock, [1], updates={"characterise": {"enabled": True}}
    )
    scheduler.tick()
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "queued" and "finish building" in job["message"]
    then = time.time() - 60
    os.utime(quicken, (then, then))
    run_until_idle(scheduler)
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "done" and job["message"] is None


def test_the_dials_approach_doesnt_need_quicken(factory, db, clock):
    factory.data["software"] = {"quicken": str(factory.root / "target" / "x" / "gone")}
    config, scheduler, backend = setup(
        factory,
        db,
        clock,
        [1],
        updates={
            "characterise": {"enabled": True},
            "approaches": {"characterise": {"current": "default-v1"}},
        },
    )
    run_until_idle(scheduler)
    job = db.jobs(stage="characterise")[0]
    assert job["state"] == "done" and "quicken" not in job["inputs"]
    assert (Path(job["workdir"]) / EXIT_FILE).is_file()
