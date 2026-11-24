import json

import h5py
from click.testing import CliRunner

from pal.cli import main
from pal.jobs import parse_dimple_log
from pal.rayonix2nxs import main as rayonix2nxs
from pal.synthetic import write_rayonix_h5


def test_rayonix2nxs_links_data(tmp_path):
    source = write_rayonix_h5(tmp_path / "0000005.h5", 5, n_frames=4, shape=(32, 48))
    rayonix2nxs([str(source), "-o", str(tmp_path / "0000005.nxs")])
    with h5py.File(tmp_path / "0000005.nxs", "r") as f:
        assert f["entry/definition"][()] == b"NXmx"
        assert f["entry/data/data_000001"].shape == (4, 32, 48)
        assert f["entry/instrument/detector/distance"].attrs["units"] == "millimeter"
        assert f["entry/sample/transformations/omega"].shape == (4,)


def test_dimple_log_parsing():
    assert parse_dimple_log("R/Rfree 0.3000/0.3400 -> 0.2011/0.2412") == {
        "r_work": 0.2011,
        "r_free": 0.2412,
    }
    assert parse_dimple_log("nothing here") is None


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
