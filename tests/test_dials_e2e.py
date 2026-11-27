"""End-to-end with real DIALS, using the cunir_serial test images from dials-data.

Skipped unless both are set:
  PAL_TEST_DIALS_BIN  directory containing xia2.ssx, dials.python, ...
  PAL_TEST_CUNIR      the dials-data cunir_serial directory
"""

import json
import os
import time
from pathlib import Path

import pytest
import yaml

from pal.config import load_config
from pal.db import Database
from pal.jobs import LocalBackend
from pal.pipeline import suggest_sample, target_state
from pal.scheduler import Scheduler
from pal.watcher import Watcher

DIALS_BIN = os.environ.get("PAL_TEST_DIALS_BIN", "")
CUNIR = os.environ.get("PAL_TEST_CUNIR", "")

pytestmark = [
    pytest.mark.dials,
    pytest.mark.skipif(
        not (DIALS_BIN and CUNIR), reason="needs PAL_TEST_DIALS_BIN and PAL_TEST_CUNIR"
    ),
]

FAKE_DIMPLE = """
mkdir -p out
echo "pretend refinement of {{ mtz }} against {{ sample.pdb }}"
echo "refmac5 R/Rfree 0.3000/0.3400 -> 0.2500/0.2900" > out/dimple.log
"""


def test_integrate_reduce_downstream(tmp_path):
    cunir = Path(CUNIR)
    raw = tmp_path / "visit" / "raw_data"
    for run, frames in ((1, range(17000, 17003)), (2, range(17003, 17005))):
        d = raw / f"{run:07d}"
        d.mkdir(parents=True)
        for n in frames:
            (d / f"merlin0047_{n}.cbf").symlink_to(cunir / f"merlin0047_{n}.cbf")

    config_data = {
        "visit": {"name": "ue_e2e", "root": str(tmp_path / "visit")},
        "server": {"db": str(tmp_path / "pal.sqlite")},
        "detectors": {"cbf": {"glob": "*/*.cbf", "role": "process"}},
        "readiness": {"stable_seconds": 0, "lone_stable_seconds": 0},
        "software": {
            "setup": f'export PATH="{DIALS_BIN}:$PATH"',
            "dials_python": str(Path(DIALS_BIN) / "python"),
        },
        "backend": {"kind": "local", "local_workers": 2},
        "samples": {
            "cunir": {
                "name": "CuNiR",
                "space_group": "P213",
                "unit_cell": [96.4, 96.4, 96.4],
                "pdb": str(cunir / "2BW4.pdb"),
            }
        },
        "approaches": {
            "reduce": {"current": "default-v1"},
            "downstream": {
                "current": "fake-dimple",
                "available": {"fake-dimple": {"script": FAKE_DIMPLE}},
            },
        },
        "datasets": {"cunir_all": {"sample": "cunir"}},
    }
    (tmp_path / "pal.yaml").write_text(yaml.safe_dump(config_data))
    config = load_config(tmp_path / "pal.yaml")
    db = Database(config.db_path())
    Watcher(config, db).scan()
    assert all((db.run(r) or {}).get("ready_at") for r in (1, 2))
    db.annotate([1, 2], {"sample": "cunir"})
    db.confirm([1, 2], "test")

    scheduler = Scheduler(config, db, LocalBackend(2))
    deadline = time.time() + 600
    while time.time() < deadline:
        scheduler.tick()
        downstream = db.jobs(stage="downstream")
        if downstream and downstream[0]["state"] in ("done", "failed"):
            break
        failed = db.jobs(states=("failed",))
        if failed:
            log = (Path(failed[0]["workdir"]) / "job.log").read_text()[-3000:]
            pytest.fail(f"job failed: {failed[0]['message']}\n{log}")
        time.sleep(2)

    integrate = {j["target"]: j for j in db.jobs(stage="integrate")}
    assert integrate["run:1"]["stats"]["n_images"] == 3
    assert integrate["run:2"]["stats"]["n_images"] == 2
    assert integrate["run:1"]["stats"]["n_integrated"] >= 1

    pia = (
        (tmp_path / "visit" / "processed" / "hitfind_results" / "1" / "pia.json")
        .read_text()
        .splitlines()
    )
    assert len(pia) == 3 and "n_spots_total" in json.loads(pia[0])

    reduce_job = db.jobs(stage="reduce")[0]
    assert reduce_job["state"] == "done", reduce_job["message"]
    product = db.products(reduce_job["id"])[0]
    assert product["label"] == "all" and Path(product["path"]).is_file()
    assert product["stats"]["completeness"] > 0

    downstream = db.jobs(stage="downstream")[0]
    assert downstream["state"] == "done"
    assert downstream["stats"]["r_free"] == 0.29
    assert target_state(config, db, "reduce", "dataset:cunir_all").status == "current"


def test_characterise_suggests_the_right_sample(tmp_path):
    cunir = Path(CUNIR)
    raw = tmp_path / "visit" / "raw_data" / "0000001"
    raw.mkdir(parents=True)
    for n in range(17000, 17005):
        (raw / f"merlin0047_{n}.cbf").symlink_to(cunir / f"merlin0047_{n}.cbf")

    config_data = {
        "visit": {"name": "ue_e2e", "root": str(tmp_path / "visit")},
        "server": {"db": str(tmp_path / "pal.sqlite")},
        "detectors": {"cbf": {"glob": "*/*.cbf", "role": "process"}},
        "readiness": {"stable_seconds": 0, "lone_stable_seconds": 0},
        "software": {
            "setup": f'export PATH="{DIALS_BIN}:$PATH"',
            "dials_python": str(Path(DIALS_BIN) / "python"),
        },
        "backend": {"kind": "local", "local_workers": 1},
        "samples": {
            "cunir": {
                "name": "CuNiR",
                "space_group": "P213",
                "unit_cell": [96.4, 96.4, 96.4],
            },
            "decoy": {
                "name": "Decoy",
                "space_group": "C121",
                "unit_cell": [119.2, 77.8, 99.1, 90, 116, 90],
            },
        },
        "characterise": {
            "enabled": True,
            "max_images": 3,
            "samples": ["cunir", "decoy"],
        },
        "approaches": {"characterise": {"current": "default-v1"}},
    }
    (tmp_path / "pal.yaml").write_text(yaml.safe_dump(config_data))
    config = load_config(tmp_path / "pal.yaml")
    db = Database(config.db_path())
    Watcher(config, db).scan()

    scheduler = Scheduler(config, db, LocalBackend(1))
    deadline = time.time() + 300
    job = None
    while time.time() < deadline:
        scheduler.tick()
        jobs = db.jobs(stage="characterise")
        if jobs and jobs[0]["state"] in ("done", "failed"):
            job = jobs[0]
            break
        time.sleep(2)
    assert job is not None, "characterise did not finish"
    if job["state"] != "done":
        log = (Path(job["workdir"]) / "job.log").read_text()[-3000:]
        pytest.fail(f"job failed: {job['message']}\n{log}")

    stats = job["stats"]
    assert stats["n_images"] == 3
    assert stats["candidates"]["cunir"]["n_indexed_images"] >= 1
    assert stats["candidates"]["decoy"]["n_indexed_images"] == 0
    # Indexing stills with no cell often fails on so few images; it ran, though
    assert stats["no_cell"] is not None
    suggestion = suggest_sample(config, stats)
    assert suggestion is not None and suggestion.sample == "cunir"
