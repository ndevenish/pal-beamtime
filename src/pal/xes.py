"""Reading the spectra `xes process` writes (the xes and xes_reduce stages).

In a job's spectra/ directory, for its one label (the run, or for --combine
`<first>-<last>_<n>runs`):
  run_<label>_<El><Ka|Kb>.csv  merged over crystals, on a common energy grid:
                               energy_ev, wavelength_a, signal_photons, error, n_rois
  run_<label>_<roi>.csv        one analyser crystal, per physical pixel: x_physical,
                               energy_ev, wavelength_a, signal_photons, error,
                               background_photons (energy empty if uncalibrated)
ROI names start with their line's tag (FeKa_y61 belongs to FeKa).
"""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SPECTRA_DIR = "spectra"
VERSION_FILE = "xes_version.txt"

HC_EV_A = 12398.419843

# K emission lines (eV), as xes's lines.rs has them (Bearden 1967 /
# Deslattes et al. 2003, rounded)
LINES: dict[str, dict[str, float]] = {
    "Mn": {"Kα1": 5898.75, "Kα2": 5887.65, "Kβ1,3": 6490.45, "Kβ2,5": 6535.2},
    "Fe": {"Kα1": 6403.84, "Kα2": 6390.84, "Kβ1,3": 7057.98, "Kβ2,5": 7108.1},
    "Co": {"Kα1": 6930.32, "Kα2": 6915.30, "Kβ1,3": 7649.43, "Kβ2,5": 7706.0},
    "Ni": {"Kα1": 7478.15, "Kα2": 7460.89, "Kβ1,3": 8264.66, "Kβ2,5": 8329.0},
    "Cu": {"Kα1": 8047.78, "Kα2": 8027.83, "Kβ1,3": 8905.29, "Kβ2,5": 8977.0},
    "Zn": {"Kα1": 8638.86, "Kα2": 8615.78, "Kβ1,3": 9572.0, "Kβ2,5": 9658.0},
}

_MERGED = re.compile(r"^run_(?P<label>.+)_(?P<element>[A-Z][a-z]?)(?P<emission>Ka|Kb)$")
_MERGED_HEADER = ["energy_ev", "wavelength_a", "signal_photons", "error", "n_rois"]
_ROI_HEADER = [
    "x_physical",
    "energy_ev",
    "wavelength_a",
    "signal_photons",
    "error",
    "background_photons",
]


def wavelength(energy_ev: float) -> float:
    return HC_EV_A / energy_ev


def reference_lines(element: str, emission: str) -> list[dict[str, Any]]:
    """The reference lines of an element's Kα or Kβ group, strongest first."""
    prefix = "Kα" if emission == "Ka" else "Kβ"
    return [
        {"label": label, "energy_ev": ev, "wavelength_a": wavelength(ev)}
        for label, ev in LINES.get(element.capitalize(), {}).items()
        if label.startswith(prefix)
    ]


@dataclass
class Spectrum:
    name: str
    energy: list[float] = field(default_factory=list)
    signal: list[float] = field(default_factory=list)
    error: list[float] = field(default_factory=list)
    n_rois: list[int] = field(default_factory=list)


@dataclass
class Line:
    """One emission line's merged spectrum and the crystals that went into it."""

    tag: str  # FeKa
    element: str
    emission: str  # Ka | Kb
    merged: Spectrum
    crystals: list[Spectrum]


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _read(path: Path, header: list[str]) -> Spectrum | None:
    """A spectrum CSV of the expected kind; rows with no energy (an
    uncalibrated crystal) are left out. None if it isn't one."""
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        if next(reader, None) != header:
            return None
        cols = {name: i for i, name in enumerate(header)}
        out = Spectrum(path.stem)
        for row in reader:
            if len(row) != len(header):
                continue
            energy = _number(row[cols["energy_ev"]])
            signal = _number(row[cols["signal_photons"]])
            if energy is None or signal is None:
                continue
            out.energy.append(energy)
            out.signal.append(signal)
            out.error.append(_number(row[cols["error"]]) or 0.0)
            if "n_rois" in cols:
                out.n_rois.append(int(_number(row[cols["n_rois"]]) or 0))
    return out


def read_lines(workdir: Path) -> tuple[str | None, list[Line]]:
    """A finished job's label and its lines' spectra, Kα before Kβ."""
    spectra = workdir / SPECTRA_DIR
    if not spectra.is_dir():
        return None, []
    merged: dict[str, tuple[str, str, str, Spectrum]] = {}
    label = None
    for path in sorted(spectra.glob("run_*.csv")):
        match = _MERGED.match(path.stem)
        if not match:
            continue
        spectrum = _read(path, _MERGED_HEADER)
        if spectrum is None:
            continue
        label = match["label"]
        tag = match["element"] + match["emission"]
        spectrum.name = tag
        merged[tag] = (tag, match["element"], match["emission"], spectrum)
    lines = []
    for tag, element, emission, spectrum in merged.values():
        crystals = []
        for path in sorted(spectra.glob(f"run_{label}_{tag}_*.csv")):
            crystal = _read(path, _ROI_HEADER)
            if crystal is not None and crystal.energy:
                crystal.name = path.stem.removeprefix(f"run_{label}_")
                crystals.append(crystal)
        lines.append(Line(tag, element, emission, spectrum, crystals))
    lines.sort(key=lambda line: (line.element, line.emission))
    return label, lines


def _log_facts(workdir: Path) -> dict[str, Any]:
    """Frames and y offset, from what xes printed (job.log)."""
    log = workdir / "job.log"
    if not log.is_file():
        return {}
    text = log.read_text(encoding="utf-8", errors="replace")
    frames = [int(m) for m in re.findall(r": (\d+) frames of \d+×\d+ from ", text)]
    offsets = re.findall(r"run \S+: y offset ([+-]?\d+) rows", text)
    return {
        "frames": sum(frames) if frames else None,
        "runs_read": len(frames),
        "y_offset": int(offsets[-1]) if offsets else None,
    }


def xes_stats(workdir: Path) -> dict[str, Any]:
    """What pal keeps of a finished job's spectra: each line's total signal
    and where it peaks."""
    label, lines = read_lines(workdir)
    version = workdir / VERSION_FILE
    out: dict[str, Any] = {
        "xes_version": version.read_text(encoding="utf-8").strip()
        if version.is_file()
        else None,
        "label": label,
        **_log_facts(workdir),
        "lines": {},
    }
    for line in lines:
        m = line.merged
        if not m.signal:
            continue
        peak = max(range(len(m.signal)), key=m.signal.__getitem__)
        out["lines"][line.tag] = {
            "photons": round(sum(m.signal), 1),
            "peak_ev": m.energy[peak],
            "crystals": max(m.n_rois, default=0),
        }
    return out
