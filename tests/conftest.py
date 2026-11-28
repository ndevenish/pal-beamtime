from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from pal.config import load_config
from pal.db import Database
from pal.jobs import EXIT_FILE
from pal.synthetic import mark_still_writing, write_jungfrau_h5, write_rayonix_h5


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
            "cld_a": {"sample": "cld", "tags": ["A"]},
            "cld_split": {
                "sample": "cld",
                "tags": ["B"],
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
        self,
        run: int,
        n_frames: int = 3,
        jungfrau: bool = False,
        writing=False,
        jungfrau_frames: int | None = None,
    ) -> Path:
        """writing: still being written, so it never becomes ready.
        jungfrau_frames: the Jungfrau's frame count, if not n_frames."""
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
            write_jungfrau_h5(
                jf,
                run,
                n_frames=n_frames if jungfrau_frames is None else jungfrau_frames,
            )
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


QUICKEN_DATA = Path(__file__).parent / "data" / "quicken"


def quicken_cells(
    best: str = "cld", runner_up: str = "ctxm", status: str = "decisive"
) -> dict:
    """A real cells.json (quicken screen on PAL run 340, TDO_31 decisive over
    TDO_21), with its candidates renamed to `best` and `runner_up`."""
    data = json.loads((QUICKEN_DATA / "cells.json").read_text())
    names = {"TDO_31": best, "TDO_21": runner_up}
    for c in data["candidates"]:
        c["name"] = names.get(c["name"], c["name"])
    data["best"], data["runner_up"] = best, runner_up
    data["status"] = status
    data["summary"] = f"{best}: {status}"
    return data


def write_quicken_outputs(workdir: Path, cells: dict | None = None) -> None:
    """What the quicken-v1 characterise script leaves: the table and hits,
    and cells.json if it was given candidates."""
    for name in ("screen.json", "hits.txt"):
        (workdir / name).write_text((QUICKEN_DATA / name).read_text())
    (workdir / "quicken_version.txt").write_text("quicken 0.1.0\n")
    context = json.loads((workdir / "job.json").read_text())["context"]
    if context["candidates"]:
        (workdir / "cells.json").write_text(json.dumps(cells or quicken_cells()))


def write_xes_outputs(workdir: Path) -> None:
    """What `xes process` writes: a merged Fe Kα spectrum, peaking at Kα1, and
    one crystal's (with an uncalibrated-looking row, which is skipped)."""
    context = json.loads((workdir / "job.json").read_text())["context"]
    runs = [Path(f).name.removeprefix("run_").split("_")[0] for f in context["files"]]
    label = runs[0] if len(runs) == 1 else f"{runs[0]}-{runs[-1]}_{len(runs)}runs"
    out = workdir / "spectra"
    out.mkdir()
    if not context["combine"]:
        (out / f"run_{label}_sum.h5").write_bytes(b"sum")
    else:  # as with --align-runs
        (out / f"run_{label}_run_offsets.csv").write_text(
            "run,y_offset,signal_photons,frames\n"
            + "".join(f"{r},{-20 - i},{1000.0 + i},1000\n" for i, r in enumerate(runs))
        )
    # Per-frame record: 10 frames per run, the last run's frame 7 a hit (excluded)
    frames = ["run,frame,ka_area_kev,kb_area_kev,detector_kev,excluded"]
    for k, r in enumerate(runs):
        for f in range(10):
            hit = k == len(runs) - 1 and f == 7
            ka = 6403.84 if hit else 64.0384
            frames.append(f"{r},{f},{ka:.4f},70.5798,1000.0,{int(hit)}")
    (out / f"run_{label}_frames.csv").write_text("\n".join(frames) + "\n")
    rows = ["energy_ev,wavelength_a,signal_photons,error,n_rois"]
    for i in range(5):
        e = 6402.84 + 0.5 * i
        rows.append(f"{e:.4f},{12398.42 / e:.6f},{100 - 20 * abs(i - 2)},10.0,2")
    (out / f"run_{label}_FeKa.csv").write_text("\n".join(rows) + "\n")
    (out / f"run_{label}_FeKa_y61.csv").write_text(
        "x_physical,energy_ev,wavelength_a,signal_photons,error,background_photons\n"
        "390,6403.8400,1.936100,50.0,7.0,3.0\n"
        "391,,,1.0,1.0,0.0\n"
    )
    (workdir / "xes_version.txt").write_text("xes 0.1.0\n")
    with (workdir / "job.log").open("a") as log:
        for f in context["files"]:
            log.write(
                f"2026-11-28T03:00:00 {Path(f).name[:7]}: 1000 frames of 512×1024 from {f}\n"
            )
        log.write(
            f"2026-11-28T03:00:01 run {label}: y offset -27 rows (ROI signal 1 photons; 0 at offset 0)\n"
        )


CALIBRATED_TOML = """merge_step_ev = 0.25

[[roi]]
name = "FeKa_y63"
element = "Fe"
emission = "Ka"
y = [54, 72]
x = [140, 563]
enabled = true
fwhm_ev = 3.3

[roi.calibration]
reflection = "Si(333)"
method = "Kα1/Kα2 doublet fit"

[[roi]]
name = "FeKb_y96"
element = "Fe"
emission = "Kb"
y = [91, 99]
x = [396, 742]
enabled = false
note = "poor resolution"
"""


def write_xes_calibration(workdir: Path) -> None:
    """What an xes_calibrate job leaves: xes.toml with one calibrated
    crystal (two rows down and two columns right of xes156.toml's, as
    tests write it) and one disabled, and the diagnostic images."""
    context = json.loads((workdir / "job.json").read_text())["context"]
    label = f"{context['run']:07d}"
    if context.get("previous"):
        shutil.copy(context["previous"], workdir / "previous.toml")
    (workdir / "xes.toml").write_text(CALIBRATED_TOML)
    out = workdir / "out"
    (out / "previous").mkdir(parents=True)
    names = [f"calibration_{label}.png", f"calibration_{label}_spectra.png"]
    if context["find_rois"]:
        names.append(f"rois_{label}.png")
    for name in names:
        (out / name).write_bytes(b"\x89PNG")
    if context.get("previous"):
        (out / "previous" / f"sum_{label}.png").write_bytes(b"\x89PNG")


class FakeBackend:
    """Completes jobs immediately by writing plausible output files."""

    name = "fake"

    def __init__(
        self,
        fail_targets: set[str] | None = None,
        characterise_stats: dict | None = None,
        cells: dict | None = None,
    ):
        self.cells = cells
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
        if job["stage"] == "characterise" and job["approach"] == "quicken-v1":
            write_quicken_outputs(workdir, self.cells)
        elif job["stage"] == "characterise":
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
                (workdir / d / "DataFiles" / "merged_full.mtz").write_bytes(b"full")
                (workdir / d / "LogFiles").mkdir()
                # As dials writes them: d_star_sq_max is the low-resolution end
                (workdir / d / "LogFiles" / "dials.merge.json").write_text(
                    json.dumps(
                        {
                            "1.0": {
                                "merging_stats": {
                                    "overall": {
                                        "completeness": 95.0,
                                        "multiplicity": 4.2,
                                        "cc_one_half": 0.98,
                                        "d_star_sq_min": 0.25,
                                        "d_star_sq_max": 0.01,
                                    },
                                    "d_star_sq_min": [0.04, 0.25],
                                    "d_star_sq_max": [0.01, 0.04],
                                    "n_obs": [100, 50],
                                    "cc_one_half": [0.99, 0.5],
                                }
                            }
                        }
                    )
                )
                (workdir / d / "LogFiles" / "dials.merge.html").write_text(
                    "<!DOCTYPE html>\n<head>\n</head>\n<h1>DIALS merge report</h1>"
                )
        elif job["stage"] in ("xes", "xes_reduce"):
            write_xes_outputs(workdir)
        elif job["stage"] == "xes_calibrate":
            write_xes_calibration(workdir)
        elif job["stage"] == "downstream":
            (workdir / "out").mkdir()
            (workdir / "out" / "dimple.log").write_text(
                "refmac5 ... R/Rfree 0.3000/0.3400 -> 0.2011/0.2412\n"
                "[find-blobs]\n"
                "blobs: [[-36.4, -49.77, -14.29], [1.0, 2.0, 3.0]]\n"
                "scores: [58.82, 21.5]\n"
            )
            (workdir / "out" / "final.pdb").write_text("END\n")
        (workdir / EXIT_FILE).write_text("0")
        return f"fake-{job['id']}"

    def poll(self, jobs):
        return {j["id"]: ("running", None) for j in jobs}

    def cancel(self, job):
        pass
