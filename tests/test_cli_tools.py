import json
import os

import h5py
import pytest
from click.testing import CliRunner

from pal.cli import main
from pal.jobs import parse_dimple_blobs, parse_dimple_log
from pal.rayonix2nxs import main as rayonix2nxs
from pal.synthetic import write_rayonix_h5
from pal.watcher import Watcher


def test_rayonix2nxs_links_data(tmp_path):
    source = write_rayonix_h5(tmp_path / "0000005.h5", 5, n_frames=4, shape=(32, 48))
    rayonix2nxs([str(source), "-o", str(tmp_path / "0000005.nxs")])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["0000005.h5", "0000005.nxs"]
    with h5py.File(tmp_path / "0000005.nxs", "r") as f:
        assert f["entry/definition"][()] == b"NXmx"
        assert f["entry/data/data_000001"].shape == (4, 32, 48)
        assert f["entry/instrument/detector/distance"].attrs["units"] == "millimeter"
        assert f["entry/sample/transformations/omega"].shape == (4,)


def test_rayonix2nxs_output_directory(tmp_path):
    # An absolute input path once made -o DIR write beside the input
    source = write_rayonix_h5(tmp_path / "raw" / "0000005.h5", 5)
    out = tmp_path / "out"
    out.mkdir()
    rayonix2nxs([str(source.resolve()), "-o", str(out)])
    assert [p.name for p in out.iterdir()] == ["0000005.nxs"]
    assert not (source.parent / "0000005.nxs").exists()


def test_rayonix2nxs_copies_chosen_frames(tmp_path):
    source = write_rayonix_h5(tmp_path / "0000005.h5", 5, n_frames=6, shape=(32, 48))
    out = tmp_path / "out.nxs"
    rayonix2nxs([str(source), "-o", str(out), "--frames", "2,4-5"])
    with h5py.File(source, "r") as raw, h5py.File(out, "r") as f:
        (run,) = raw.keys()
        frames = raw[f"{run}/scan_dat/raymx_data"]
        data = f["entry/data/data_000001"]
        assert not isinstance(
            f["entry/data"].get("data_000001", getlink=True), h5py.ExternalLink
        )
        assert data.shape == (3, 32, 48)
        assert (data[0] == frames[1]).all() and (data[2] == frames[4]).all()
        assert list(data.attrs["source_frames"]) == [2, 4, 5]
        assert f["entry/sample/transformations/omega"].shape == (3,)
        assert f["entry/instrument/beam/incident_wavelength"].shape == (3,)
    source.unlink()  # stands alone
    with h5py.File(out, "r") as f:
        assert f["entry/data/data_000001"][1].shape == (32, 48)


def test_rayonix2nxs_rejects_frames_outside_the_run(tmp_path):
    source = write_rayonix_h5(tmp_path / "0000005.h5", 5, n_frames=4)
    with pytest.raises(SystemExit, match="frame 5 is outside 1-4"):
        rayonix2nxs([str(source), "-o", str(tmp_path / "x.nxs"), "--frames", "3-5"])


def test_pal_extract(factory, db, clock, tmp_path):
    factory.write(nexus={"distance": {"1-": 150}})
    config = factory.load()
    factory.add_run(1)
    watcher = Watcher(config, db, clock=clock)
    watcher.scan()
    clock.advance(20)
    watcher.scan()
    out = tmp_path / "extracted"
    out.mkdir()
    result = CliRunner().invoke(
        main, ["extract", "-c", str(factory.path), "1", "2-3", "-o", str(out)]
    )
    assert result.exit_code == 0, result.output
    (made,) = out.iterdir()
    assert made.name == "0000001_2-3.nxs"
    with h5py.File(made, "r") as f:
        assert f["entry/data/data_000001"].shape[0] == 2
        assert f["entry/instrument/detector/distance"][()] == pytest.approx(150)


def test_dimple_log_parsing():
    assert parse_dimple_log("R/Rfree 0.3000/0.3400 -> 0.2011/0.2412") == {
        "r_work": 0.2011,
        "r_free": 0.2412,
    }
    assert parse_dimple_log("nothing here") is None


def test_dimple_blob_parsing():
    text = (
        "[find-blobs]\nblobs: [[-36.4, -49.77, -14.29], [1, 2, 3]]\n"
        "scores: [58.82]\ndensity_info: ...\n"
    )
    assert parse_dimple_blobs(text) == [
        {"xyz": [-36.4, -49.77, -14.29], "score": 58.82},
        {"xyz": [1.0, 2.0, 3.0], "score": None},
    ]
    assert parse_dimple_blobs("blobs: []\nscores: []\n") == []
    assert parse_dimple_blobs("no find-blobs here") == []
    assert parse_dimple_blobs("blobs: [[1, 2\n") == []


def test_cli_refuses_locked_runs(factory):
    factory.add_run(1)
    factory.write(server={**factory.data["server"], "runs_locked": True})
    runner = CliRunner()
    cfg = str(factory.path)
    for args in (
        ["annotate", "-c", cfg, "1", "--chip", "a"],
        ["confirm", "-c", cfg, "1"],
    ):
        result = runner.invoke(main, args)
        assert result.exit_code != 0 and "locked" in result.output, result.output


def test_cli_flow(factory, tmp_path):
    runner = CliRunner()
    cfg = str(factory.path)
    for run in (1, 2):
        factory.add_run(run)
    assert runner.invoke(main, ["check", "-c", cfg]).exit_code == 0
    assert runner.invoke(main, ["scan", "-c", cfg]).exit_code == 0

    # Not ready yet: resolve explains, and confirm refuses
    result = runner.invoke(main, ["resolve", "-c", cfg, "1"])
    assert result.exit_code == 1
    result = runner.invoke(main, ["confirm", "-c", cfg, "1"])
    assert "refused 1" in result.output

    result = runner.invoke(
        main, ["annotate", "-c", cfg, "1-2", "--sample", "cld", "--tags", "a,b"]
    )
    assert result.exit_code == 0, result.output
    result = runner.invoke(main, ["annotate", "-c", cfg, "1", "--sample", "nope"])
    assert result.exit_code != 0

    result = runner.invoke(main, ["status", "-c", cfg])
    assert "arriving" in result.output

    result = runner.invoke(main, ["example-config"])
    assert "detectors:" in result.output


def test_demo_and_fixtures(tmp_path):
    runner = CliRunner()
    result = runner.invoke(main, ["demo", str(tmp_path / "demo"), "--runs", "1-3"])
    assert result.exit_code == 0, result.output
    cfg = str(tmp_path / "demo" / "pal.yaml")
    assert runner.invoke(main, ["check", "-c", cfg]).exit_code == 0
    assert runner.invoke(main, ["scan", "-c", cfg]).exit_code == 0
    result = runner.invoke(main, ["fixtures", "-c", cfg, str(tmp_path / "fx")])
    assert result.exit_code == 0, result.output
    dcs = json.loads((tmp_path / "fx" / "visit_dc.json").read_text())
    assert [d["dataCollectionId"] for d in dcs] == [1, 2, 3]


def test_rayonix2nxs_geometry(tmp_path, capsys):
    """Pixel size from the MarCCD frame header and beam centre from the pyFAI
    calibration, as in the November 2026 files."""
    import struct

    import numpy as np

    source = write_rayonix_h5(tmp_path / "0000006.h5", 6, n_frames=2, shape=(40, 40))
    with h5py.File(source, "a") as f:
        header = np.zeros((2, 4096), np.uint8)
        frame = bytearray(4096)
        frame[:4] = b"II*\x00"
        struct.pack_into("<ii", frame, 1024 + 772, 156400, 156400)
        header[:] = np.frombuffer(bytes(frame), np.uint8)
        f["R0006/scan_dat/raymx_header"] = header
        ai = f.create_group("R0006/header/ai_setting")
        for key, value in dict(
            dim1=40, dim2=40, distance=147.5, poni1=3.0, poni2=3.2, rot1=0.0, rot2=0.0
        ).items():
            ai[key] = value
    out = tmp_path / "0000006.nxs"
    rayonix2nxs([str(source), "-o", str(out)])
    with h5py.File(out, "r") as f:
        det = f["entry/instrument/detector"]
        assert det["x_pixel_size"][()] == pytest.approx(156.4e-6)
        # pyFAI's distance is ignored: the distance is measured separately
        assert det["distance"][()] == pytest.approx(120)
        assert det["beam_center_x"][()] == pytest.approx(3.2 / 0.1564)
        assert det["beam_center_y"][()] == pytest.approx(3.0 / 0.1564)
        assert det["saturation_value"][()] == 65534
        # Zeros are the distortion-correction padding
        assert det["underload_value"][()] == 1
        offset = det["module/module_offset"].attrs["offset"]
        assert offset[:2] == pytest.approx([3.2e-3, 3.0e-3])

    # Overrides win
    rayonix2nxs([str(source), "-o", str(out), "-d", "130", "-b", "20,21"])
    assert "header detector_0_distance is 120.00" in capsys.readouterr().out
    with h5py.File(out, "r") as f:
        det = f["entry/instrument/detector"]
        assert det["distance"][()] == pytest.approx(130)
        assert det["beam_center_x"][()] == pytest.approx(20)

    # Shifts, from the stored (pyFAI) centre or the panel centre
    stored_x, stored_y = 3.2 / 0.1564, 3.0 / 0.1564
    for extra, expected in [
        (["--beam-shift=-1.5,2"], (stored_x - 1.5, stored_y + 2)),
        (["--beam-shift", "1,-1", "--shift-from", "panel"], (21, 19)),
    ]:
        rayonix2nxs([str(source), "-o", str(out), *extra])
        with h5py.File(out, "r") as f:
            det = f["entry/instrument/detector"]
            assert det["beam_center_x"][()] == pytest.approx(expected[0])
            assert det["beam_center_y"][()] == pytest.approx(expected[1])
            offset = det["module/module_offset"].attrs["offset"]
            assert offset[:2] == pytest.approx(
                [expected[0] * 156.4e-6, expected[1] * 156.4e-6]
            )
    with pytest.raises(SystemExit):
        rayonix2nxs([str(source), "-o", str(out), "-b", "1,1", "--beam-shift", "1,1"])


def test_nexus_command(factory, db, clock):
    factory.write(nexus={"distance": {"1": 147.5}})
    runner = CliRunner()
    cfg = str(factory.path)
    for run in (1, 2, 3):
        factory.add_run(run)
    watcher = Watcher(factory.load(), db, clock=clock)
    watcher.scan()
    result = runner.invoke(main, ["nexus", "-c", cfg, "1"])
    assert result.exit_code == 1 and "data not ready" in result.output
    clock.advance(20)
    watcher.scan()

    # No sample, confirmation or distance needed
    result = runner.invoke(main, ["nexus", "-c", cfg, "1-2"])
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in factory.root.rglob("*.nxs")) == [
        "0000001.nxs",
        "0000002.nxs",
    ]
    (nxs,) = factory.root.rglob("0000001.nxs")
    assert not list(factory.root.rglob(".*.partial"))
    with h5py.File(nxs, "r") as f:
        # The measured distance (nexus.distance), not the h5's 120 mm. Jobs
        # still apply it at import too.
        assert f["entry/instrument/detector/distance"][()] == pytest.approx(147.5)

    result = runner.invoke(main, ["nexus", "-c", cfg, "1"])
    assert result.exit_code == 0 and "exists" in result.output

    # Remade once the h5 is newer
    raw = next(factory.root.rglob("0000001.h5"))
    old = raw.stat().st_mtime - 10
    os.utime(nxs, (old, old))
    result = runner.invoke(main, ["nexus", "-c", cfg, "1"])
    assert result.exit_code == 0 and "exists" not in result.output
    assert nxs.stat().st_mtime > raw.stat().st_mtime

    # The same name and distance the integrate job would use
    result = runner.invoke(main, ["annotate", "-c", cfg, "1", "--sample", "cld"])
    plan = json.loads(runner.invoke(main, ["resolve", "-c", cfg, "1"]).output)
    assert plan["nxs_file"] == str(nxs)


def test_rayonix2nxs_command(tmp_path):
    source = write_rayonix_h5(tmp_path / "0000005.h5", 5, n_frames=2, shape=(32, 48))
    out = tmp_path / "x.nxs"
    result = CliRunner().invoke(
        main, ["rayonix2nxs", str(source), "-o", str(out), "-d", "120"]
    )
    assert result.exit_code == 0, result.output
    assert out.exists()


def test_rayonix2nxs_failure_leaves_no_file(tmp_path, monkeypatch):
    source = write_rayonix_h5(tmp_path / "0000005.h5", 5, n_frames=2, shape=(32, 48))

    def fail(self, node):
        node["half"] = 1
        raise OSError("disk full")

    monkeypatch.setattr("pal.rayonix2nxs.NXroot.apply_to_node", fail)
    with pytest.raises(OSError, match="disk full"):
        rayonix2nxs([str(source), "-o", str(tmp_path / "0000005.nxs")])
    assert [p.name for p in tmp_path.iterdir()] == ["0000005.h5"]
