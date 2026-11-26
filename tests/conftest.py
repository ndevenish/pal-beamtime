from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from pal.config import load_config
from pal.db import Database
from pal.jobs import EXIT_FILE
from pal.synthetic import mark_still_writing, write_rayonix_h5


def base_config(root: Path) -> dict:
    return {
        "visit": {"name": "ue_test_SFX", "root": str(root / "visit")},
        "server": {"db": str(root / "pal.sqlite")},
        "detectors": {
            "rayonix": {
                "glob": "*/*.h5",
                "run_regex": r"^(?P<run>\d+)/(?P=run)\.h5$",
                "kind": "rayonix",
                "role": "process",
            },
            "jungfrau": {
                "raw_data": "raw_data_jf",
                "glob": "*/*_JF*.h5",
                "run_regex": r"^(?P<run>\d+)/(?P=run)_JF[^/]*\.h5$",
                "role": "track",
            },
        },
        "readiness": {"stable_seconds": 10, "lone_stable_seconds": 100},
        "backend": {"kind": "dry-run", "max_in_flight": 10},
        "samples": {
            "cld": {
                "name": "Cld",
                "space_group": "P1",
                "unit_cell": [52.6, 53.1, 55.2, 107.2, 98.4, 110.1],
                "pdb": str(root / "ref.pdb"),
            },
            "ctxm": {
                "name": "CTX-M-15",
                "space_group": "P212121",
                "unit_cell": [44.9, 45.4, 117.6],
            },
        },
        "datasets": {
            "cld_a": {"sample": "cld", "condition": "A"},
            "cld_split": {
                "sample": "cld",
                "condition": "B",
                "approach": "split-odd-even-v1",
            },
        },
    }


class ConfigFactory:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "pal.yaml"
        (root / "ref.pdb").write_text("CRYST1\n")
        self.data = base_config(root)
        self.write()

    def write(self, **updates) -> Path:
        self.data.update(updates)
        self.path.write_text(yaml.safe_dump(self.data))
        return self.path

    def load(self):
        return load_config(self.path)

    def add_run(
        self, run: int, n_frames: int = 3, jungfrau: bool = False, writing=False
    ) -> Path:
        """writing: still being written, so it never becomes ready."""
        path = self.root / "visit" / "raw_data" / f"{run:07d}" / f"{run:07d}.h5"
        write_rayonix_h5(path, run, n_frames=n_frames)
        if writing:
            mark_still_writing(path)
        if jungfrau:
            jf = (
                self.root
                / "visit"
                / "raw_data_jf"
                / f"{run:07d}"
                / f"{run:07d}_JFhM05_JF0.5M05_c0.h5"
            )
            jf.parent.mkdir(parents=True, exist_ok=True)
            jf.write_bytes(b"\0" * 100)
        return path


@pytest.fixture
def factory(tmp_path: Path) -> ConfigFactory:
    return ConfigFactory(tmp_path)


@pytest.fixture
def db(factory: ConfigFactory) -> Database:
    return Database(factory.load().db_path())


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


class FakeBackend:
    """Completes jobs immediately by writing plausible output files."""

    name = "fake"

    def __init__(
        self,
        fail_targets: set[str] | None = None,
        characterise_stats: dict | None = None,
    ):
        self.submitted: list[dict] = []
        self.fail_targets = fail_targets or set()
        self.characterise_stats = characterise_stats or {
            "n_images": 1000,
            "n_hits": 200,
            "hit_threshold": 10,
            "candidates": {
                "cld": {"n_indexed_images": 120, "n_lattices": 130},
                "ctxm": {"n_indexed_images": 3, "n_lattices": 3},
            },
            "no_cell": None,
        }

    def submit(self, job: dict, workdir: Path) -> str:
        self.submitted.append(job)
        if job["target"] in self.fail_targets:
            (workdir / EXIT_FILE).write_text("1")
            return f"fake-{job['id']}"
        if job["stage"] == "characterise":
            (workdir / "pal_stats.json").write_text(json.dumps(self.characterise_stats))
        elif job["stage"] == "integrate":
            (workdir / "pal_stats.json").write_text(
                json.dumps(
                    {
                        "n_images": 3,
                        "n_hits": 2,
                        "n_indexed_images": 1,
                        "n_lattices": 1,
                        "n_integrated": 1,
                    }
                )
            )
        elif job["stage"] == "reduce":
            context = json.loads((workdir / "job.json").read_text())["context"]
            dirs = ["all", *(g["dir"] for g in context["groups"])]
            for d in dirs:
                (workdir / d / "DataFiles").mkdir(parents=True)
                (workdir / d / "DataFiles" / "merged.mtz").write_bytes(b"mtz")
                (workdir / d / "LogFiles").mkdir()
                (workdir / d / "LogFiles" / "dials.merge.json").write_text(
                    json.dumps(
                        {
                            "1.0": {
                                "merging_stats": {
                                    "overall": {
                                        "completeness": 95.0,
                                        "multiplicity": 4.2,
                                        "cc_one_half": 0.98,
                                        "d_star_sq_max": 0.25,
                                    }
                                }
                            }
                        }
                    )
                )
        elif job["stage"] == "downstream":
            (workdir / "out").mkdir()
            (workdir / "out" / "dimple.log").write_text(
                "refmac5 ... R/Rfree 0.3000/0.3400 -> 0.2011/0.2412\n"
            )
        (workdir / EXIT_FILE).write_text("0")
        return f"fake-{job['id']}"

    def poll(self, jobs):
        return {j["id"]: ("running", None) for j in jobs}

    def cancel(self, job):
        pass
