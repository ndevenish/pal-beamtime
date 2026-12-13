from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from pal.bundle import BundleError, export_bundle, import_bundle, read_manifest
from pal.cli import main
from pal.config import FROZEN, load_config
from pal.db import Database
from pal.watcher import Watcher


def _job(db: Database, stage: str, target: str, workdir: Path, state="done") -> int:
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "job.log").write_text("ok\n")
    job_id = db.create_job(
        stage=stage,
        target=target,
        approach="default-v1",
        fingerprint="f",
        input_hash="h",
        inputs={},
        workdir=str(workdir),
    )
    db.update_job(job_id, state=state)
    return job_id


@pytest.fixture
def visit(factory, clock):
    """A visit with two runs (one with Jungfrau data), a frozen run, a
    geometry, mask, sample pdb, an applied XES calibration and old jobs."""
    for run in (1, 2):
        factory.add_run(run, jungfrau=True)
    root = factory.root
    proc = root / "visit" / "proc"
    (root / "geom").mkdir()
    (root / "geom" / "a.expt").write_text("{}")
    (root / "m.mask").write_bytes(b"mask")
    config = factory.load()
    db = Database(config.db_path())
    Watcher(config, db, clock=clock).scan()
    calibrate = _job(
        db, "xes_calibrate", "run:1", proc / "xes_calibrate" / "x" / "0000001-aa"
    )
    (proc / "xes_calibrate" / "x" / "0000001-aa" / "xes.toml").write_text("[x]\n")
    copy = proc / "calibration" / f"xes_0000001_job{calibrate}.toml"
    copy.parent.mkdir(parents=True)
    copy.write_text("[x]\n")
    integrate = _job(db, "integrate", "run:1", proc / "integrate" / "x" / "0000001-bb")
    _job(
        db,
        "xes_calibrate",
        "run:2",
        proc / "xes_calibrate" / "x" / "0000002-cc",
        "running",
    )
    db.set_mark([2], FROZEN)
    factory.write(
        geometry={"1-": str(root / "geom" / "a.expt")},
        mask={"1-": str(root / "m.mask")},
        xes={"calibration": {"1-": str(copy)}},
    )
    return {
        "factory": factory,
        "db": db,
        "calibrate": calibrate,
        "integrate": integrate,
    }


def test_export_and_import(visit, tmp_path):
    factory = visit["factory"]
    bundle = tmp_path / "out" / "visit.tar.gz"
    result = export_bundle(factory.load(), bundle)
    assert result.missing == []
    manifest = read_manifest(bundle)
    assert manifest["kept_jobs"] == {
        str(visit["calibrate"]): "xes_calibrate/x/0000001-aa"
    }
    assert manifest["counts"]["marks"] == {FROZEN: 1}

    # The data was copied elsewhere, keeping its layout
    data = tmp_path / "home" / "data"
    shutil.copytree(factory.root / "visit" / "raw_data", data / "raw_data")
    shutil.copytree(factory.root / "visit" / "raw_data_jf", data / "raw_data_jf")
    # Nothing of the old place is left
    shutil.rmtree(factory.root / "visit")
    shutil.rmtree(factory.root / "geom")
    for name in ("m.mask", "ref.pdb", "pal.yaml", "pal.sqlite"):
        (factory.root / name).unlink()

    dest = tmp_path / "home" / "analysis"
    imported = import_bundle(bundle, dest, data_root=data)
    config = load_config(dest / "pal.yaml")
    assert config.visit.root == dest
    assert config.visit.proc_path() == dest / "proc"
    assert config.detector_path("rayonix") == data / "raw_data"
    assert config.detector_path("jungfrau") == data / "raw_data_jf"
    assert config.geometry_for(1) == dest / "refs" / "geometry" / "a.expt"
    assert config.mask_for(1) == dest / "refs" / "mask" / "m.mask"
    assert config.samples["cld"].pdb == dest / "refs" / "samples" / "ref.pdb"
    calibration = config.xes_calibration_for(1)
    assert (
        calibration
        == dest / "proc" / "calibration" / f"xes_0000001_job{visit['calibrate']}.toml"
    )
    assert calibration is not None and calibration.is_file()
    assert config.file_warnings() == []
    # The config is written relative to its folder
    text = yaml.safe_load((dest / "pal.yaml").read_text())
    assert text["visit"]["root"] == "." and text["server"]["db"] == "pal.sqlite"
    assert text["geometry"] == {"1-": "refs/geometry/a.expt"}

    db = Database(config.db_path())
    paths = sorted(f["path"] for f in db.files())
    assert paths and all(p.startswith(str(data)) for p in paths)
    assert all(Path(p).is_file() for p in paths)
    assert imported.files_moved == len(paths)
    # Old jobs dropped, but the finished calibration, at its new place
    jobs = db.jobs()
    assert [j["id"] for j in jobs] == [visit["calibrate"]]
    workdir = Path(jobs[0]["workdir"])
    assert workdir == dest / "proc" / "xes_calibrate" / "x" / "0000001-aa"
    assert (workdir / "xes.toml").is_file()
    assert imported.jobs_dropped == 2
    # Frozen stays frozen, and the checklist says what that means
    assert (db.run(2) or {})["mark"] == FROZEN
    assert imported.frozen == 1 and imported.unfrozen == 0
    assert any("1 frozen runs stay frozen" in c for c in imported.checklist)
    # A new job doesn't take an old one's id
    new = db.create_job(
        stage="integrate", target="run:1", approach="a", fingerprint="f",
        input_hash="h", inputs={}, workdir="w",
    )  # fmt: skip
    assert new > visit["integrate"] + 1


def test_import_options(visit, tmp_path):
    factory = visit["factory"]
    bundle = tmp_path / "visit.tar.gz"
    export_bundle(factory.load(), bundle)
    old_jf = factory.root / "visit" / "raw_data_jf"
    proc = tmp_path / "scratch" / "proc"
    dest = tmp_path / "analysis"
    imported = import_bundle(
        bundle,
        dest,
        raw_data=factory.root / "visit" / "raw_data",
        proc=proc,
        keep_jobs=True,
        unfreeze=True,
    )
    config = load_config(dest / "pal.yaml")
    # Not given: where it was
    assert config.detector_path("jungfrau") == old_jf
    assert imported.data["jungfrau"][0] == imported.data["jungfrau"][1]
    assert config.visit.proc_path() == proc
    calibration = config.xes_calibration_for(1)
    assert calibration is not None and calibration.parent == proc / "calibration"
    assert calibration.is_file()
    assert not (dest / "proc").exists()
    db = Database(config.db_path())
    jobs = {j["id"]: j for j in db.jobs()}
    assert len(jobs) == 3
    assert jobs[visit["calibrate"]]["workdir"].startswith(str(proc))
    assert (db.run(2) or {})["mark"] is None
    assert db.annotation_log(2)[0]["who"] == "pal import"
    assert imported.unfrozen == 1


def test_import_refuses(visit, tmp_path):
    bundle = tmp_path / "visit.tar.gz"
    export_bundle(visit["factory"].load(), bundle)
    dest = tmp_path / "full"
    dest.mkdir()
    (dest / "x").write_text("")
    with pytest.raises(BundleError, match="isn't empty"):
        import_bundle(bundle, dest)
    with pytest.raises(BundleError, match="No detector nope"):
        import_bundle(bundle, tmp_path / "new", detector_data={"nope": tmp_path})
    not_bundle = tmp_path / "x.tar.gz"
    shutil.make_archive(str(tmp_path / "x"), "gztar", dest)
    with pytest.raises(BundleError, match="not a pal bundle"):
        import_bundle(not_bundle, tmp_path / "new2")


def test_cli(visit, tmp_path):
    factory = visit["factory"]
    runner = CliRunner()
    bundle = tmp_path / "visit.tar.gz"
    result = runner.invoke(main, ["export", "-c", str(factory.path), str(bundle)])
    assert result.exit_code == 0, result.output
    assert "2 runs" in result.output
    dest = tmp_path / "analysis"
    jf = factory.root / "visit" / "raw_data_jf"
    result = runner.invoke(
        main, ["import", str(bundle), str(dest), "--raw-data", f"jungfrau={jf}"]
    )
    assert result.exit_code == 0, result.output
    assert "2 old jobs dropped" in result.output
    assert "frozen" in result.output
    assert json.loads((dest / "manifest.json").read_text())["visit"] == "ue_test_SFX"
