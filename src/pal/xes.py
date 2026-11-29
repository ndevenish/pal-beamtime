"""Reading the spectra `xes process` writes (the xes and xes_reduce stages).

In a job's spectra/ directory, for its one label (the run, or for --combine
`<first>-<last>_<n>runs`):
  run_<label>_<El><Ka|Kb>.csv  merged over crystals, on a common energy grid:
                               energy_ev, wavelength_a, signal_photons, error, n_rois
  run_<label>_<roi>.csv        one analyser crystal, per physical pixel: x_physical,
                               energy_ev, wavelength_a, signal_photons, error,
                               background_photons (energy empty if uncalibrated)
ROI names start with their line's tag (FeKa_y61 belongs to FeKa).
With --combine --align-runs, also:
  run_<label>_run_offsets.csv  each run's own y offset before the runs were added:
                               run, y_offset, signal_photons, frames
From xes versions that keep a per-frame record, also:
  run_<label>_frames.csv       each frame's energy (keV) in the Kα and Kβ crystal
                               areas: run, frame, ka_area_kev, kb_area_kev,
                               detector_kev, excluded (by --reject-frames)
"""

from __future__ import annotations

import csv
import math
import re
import statistics
import tomllib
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
    calibrations: list[Spectrum] = field(default_factory=list)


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


def spectra_files(workdir: Path) -> list[Path]:
    """The CSVs of a job's results worth downloading: each merged line
    (`run_<label>_FeKa.csv`), the per-run offsets and the per-frame record.
    The per-crystal and per-calibration files are left out."""
    spectra = workdir / SPECTRA_DIR
    if not spectra.is_dir():
        return []
    return sorted(
        path
        for path in spectra.glob("run_*.csv")
        if path.is_file()
        and (
            _MERGED.match(path.stem) or path.stem.endswith(("_run_offsets", "_frames"))
        )
    )


def read_lines(
    workdir: Path, calibration_names: tuple[str, ...] = ()
) -> tuple[str | None, list[Line]]:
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
        calibrations = []
        paths = (spectra / "calibrations").glob(f"*_{tag}.csv")
        for path in sorted(paths, key=lambda p: int(p.stem.split("_", 1)[0])):
            component = _read(path, _MERGED_HEADER)
            if component is None:
                continue
            index = int(path.stem.split("_", 1)[0])
            component.name = (
                calibration_names[index - 1]
                if 1 <= index <= len(calibration_names)
                else f"Calibration {index}"
            )
            calibrations.append(component)
        lines.append(Line(tag, element, emission, spectrum, crystals, calibrations))
    lines.sort(key=lambda line: (line.element, line.emission))
    return label, lines


_RUN_OFFSETS_HEADER = ["run", "y_offset", "signal_photons", "frames"]


@dataclass
class RunOffset:
    """One run's y offset in a combine with --align-runs."""

    label: str  # as xes names the run, e.g. 0000283
    run: int | None  # the label as a run number, if it is one
    y_offset: int  # rows, relative to the calibration
    signal: float  # photons in the scoring crystals at that offset
    frames: int


def read_run_offsets(workdir: Path) -> list[RunOffset]:
    """The per-run offsets of an xes_reduce job made with --align-runs, in the
    order the runs were given; empty without them."""
    spectra = workdir / SPECTRA_DIR
    paths = sorted(spectra.glob("run_*_run_offsets.csv")) if spectra.is_dir() else []
    if not paths:
        return []
    out = []
    with paths[0].open(newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        if next(reader, None) != _RUN_OFFSETS_HEADER:
            return []
        for row in reader:
            if len(row) != len(_RUN_OFFSETS_HEADER):
                continue
            dy, signal, frames = (_number(v) for v in row[1:])
            if dy is None or signal is None or frames is None:
                continue
            label = row[0]
            out.append(
                RunOffset(
                    label=label,
                    run=int(label) if label.isdigit() else None,
                    y_offset=int(dy),
                    signal=signal,
                    frames=int(frames),
                )
            )
    return out


_FRAMES_HEADER = [
    "run",
    "frame",
    "ka_area_kev",
    "kb_area_kev",
    "detector_kev",
    "excluded",
]


@dataclass
class FrameRunSpan:
    """One run's frames within a job's per-frame record."""

    label: str
    run: int | None
    start: int  # index of its first frame in the record
    frames: int


@dataclass
class FramePeak:
    """A frame far above its run's typical crystal-area intensity."""

    label: str
    run: int | None
    frame: int  # within its run
    index: int  # in the record
    ratio: float  # its Kα+Kβ area intensity / its run's median
    excluded: bool


@dataclass
class FrameSeries:
    """A job's per-frame crystal-area intensity, binned for plotting: each bin's
    median and maximum, so single-frame spikes survive binning."""

    unit: str  # "photons" (of the element's Kα1/Kβ1,3) or "keV"
    frames: int
    bin: int  # frames per bin
    runs: list[FrameRunSpan]
    x: list[int]  # first frame index of each bin
    ka_median: list[float]
    ka_max: list[float]
    kb_median: list[float]
    kb_max: list[float]
    excluded: list[int]  # record indices
    peaks: list[
        FramePeak
    ]  # the brightest frames relative to their run, brightest first


def _element(workdir: Path) -> str | None:
    """The element of a job's merged spectra (from run_<label>_<El><Ka|Kb>.csv)."""
    for path in sorted((workdir / SPECTRA_DIR).glob("run_*.csv")):
        match = _MERGED.match(path.stem)
        if match and match["element"] in LINES:
            return match["element"]
    return None


def read_frames(
    workdir: Path, max_points: int = 4000, n_peaks: int = 20
) -> FrameSeries | None:
    """A job's per-frame record, binned to at most `max_points` bins; None if
    it has none (made by an older xes)."""
    spectra = workdir / SPECTRA_DIR
    paths = sorted(spectra.glob("run_*_frames.csv")) if spectra.is_dir() else []
    if not paths:
        return None
    labels: list[str] = []
    frame_no: list[int] = []
    ka: list[float] = []
    kb: list[float] = []
    excluded: list[bool] = []
    with paths[0].open(newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        if next(reader, None) != _FRAMES_HEADER:
            return None
        for row in reader:
            if len(row) != len(_FRAMES_HEADER):
                continue
            a, b = _number(row[2]), _number(row[3])
            if a is None or b is None or not row[1].isdigit():
                continue
            labels.append(row[0])
            frame_no.append(int(row[1]))
            ka.append(a)
            kb.append(b)
            excluded.append(row[5] == "1")
    n = len(ka)
    if not n:
        return None
    element = _element(workdir)
    unit = "keV"
    if element is not None:
        ka = [v / (LINES[element]["Kα1"] / 1000) for v in ka]
        kb = [v / (LINES[element]["Kβ1,3"] / 1000) for v in kb]
        unit = "photons"
    runs: list[FrameRunSpan] = []
    for i, label in enumerate(labels):
        if not runs or runs[-1].label != label:
            runs.append(
                FrameRunSpan(label, int(label) if label.isdigit() else None, i, 0)
            )
        runs[-1].frames += 1
    peaks: list[FramePeak] = []
    for span in runs:
        idx = range(span.start, span.start + span.frames)
        totals = [ka[i] + kb[i] for i in idx]
        typical = statistics.median(
            [t for i, t in zip(idx, totals, strict=True) if not excluded[i]] or totals
        )
        if typical <= 0:
            continue
        for i, t in zip(idx, totals, strict=True):
            ratio = t / typical
            if ratio >= 2 or excluded[i]:
                peaks.append(
                    FramePeak(span.label, span.run, frame_no[i], i, ratio, excluded[i])
                )
    peaks.sort(key=lambda p: -p.ratio)
    size = max(1, math.ceil(n / max_points))
    out = FrameSeries(
        unit=unit,
        frames=n,
        bin=size,
        runs=runs,
        x=[],
        ka_median=[],
        ka_max=[],
        kb_median=[],
        kb_max=[],
        excluded=[i for i, e in enumerate(excluded) if e],
        peaks=peaks[:n_peaks],
    )
    for start in range(0, n, size):
        ka_bin = ka[start : start + size]
        kb_bin = kb[start : start + size]
        out.x.append(start)
        out.ka_median.append(statistics.median(ka_bin))
        out.ka_max.append(max(ka_bin))
        out.kb_median.append(statistics.median(kb_bin))
        out.kb_max.append(max(kb_bin))
    return out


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
        "y_offset": int(offsets[-1])
        if offsets and not (workdir / SPECTRA_DIR / "calibrations").is_dir()
        else None,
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


# Calibrations (the xes_calibrate stage): xes.toml as `xes calibrate` leaves
# it, an [[roi]] table per analyser crystal (y and x are [start, end) pixel
# ranges, y slow), with a [roi.calibration] table once calibrated.

CALIBRATION_FILE = "xes.toml"
PREVIOUS_FILE = "previous.toml"
# The diagnostic images of a calibration job, by the name the API serves
# them under: globs relative to its workdir
CALIBRATION_IMAGES = {
    "rois": "out/rois_*.png",
    "calibration": "out/calibration_*[0-9].png",
    "spectra": "out/calibration_*_spectra.png",
    "previous": "out/previous/sum_*.png",
}


@dataclass
class CalibrationRoi:
    name: str
    element: str
    emission: str  # Ka | Kb
    y: tuple[int, int]
    x: tuple[int, int]
    enabled: bool
    calibrated: bool
    reflection: str | None = None
    fwhm_ev: float | None = None
    method: str | None = None
    note: str | None = None


def read_calibration(path: Path) -> list[CalibrationRoi]:
    """The analyser crystals of an xes.toml. Raises ValueError if it can't
    be read."""
    try:
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ValueError(f"{path}: {e}") from None
    rois = []
    for roi in doc.get("roi", []):
        cal = roi.get("calibration") or {}
        rois.append(
            CalibrationRoi(
                name=str(roi.get("name", "")),
                element=str(roi.get("element", "")),
                emission=str(roi.get("emission", "")),
                y=_pair(roi.get("y")),
                x=_pair(roi.get("x")),
                enabled=bool(roi.get("enabled", True)),
                calibrated=bool(cal),
                reflection=cal.get("reflection"),
                fwhm_ev=roi.get("fwhm_ev"),
                method=cal.get("method"),
                note=roi.get("note"),
            )
        )
    return rois


def _pair(value: Any) -> tuple[int, int]:
    if isinstance(value, list) and len(value) == 2:
        return int(value[0]), int(value[1])
    return 0, 0


def _overlap(a: tuple[int, int], b: tuple[int, int], shift: int = 0) -> int:
    return max(0, min(a[1], b[1] + shift) - max(a[0], b[0] + shift))


def _same_line(a: CalibrationRoi, b: CalibrationRoi) -> bool:
    return a.element == b.element and a.emission == b.emission


# How far (rows) the crystals are searched for, as `xes process --y-search`
ROW_SEARCH = 80


def row_offset(
    rois: list[CalibrationRoi], previous: list[CalibrationRoi]
) -> int | None:
    """How many rows the crystals moved since the previous calibration, all
    together (the analyser images shift as one): the shift that best lines
    the previous crystals up with these, the smallest if several do. None if
    no shift lines any up."""
    best, best_score = None, 0
    for shift in sorted(range(-ROW_SEARCH, ROW_SEARCH + 1), key=abs):
        score = sum(
            max(
                (_overlap(r.y, p.y, shift) for p in previous if _same_line(r, p)),
                default=0,
            )
            for r in rois
        )
        if score > best_score:
            best, best_score = shift, score
    return best


def match_previous(
    rois: list[CalibrationRoi], previous: list[CalibrationRoi], offset: int = 0
) -> list[CalibrationRoi | None]:
    """For each crystal, the previous calibration's crystal it is: of the same
    line, the one whose rows, moved by `offset` (row_offset), overlap it
    most, each previous crystal used once."""
    pairs = sorted(
        (
            (_overlap(r.y, p.y, offset), i, j)
            for i, r in enumerate(rois)
            for j, p in enumerate(previous)
            if _same_line(r, p)
        ),
        reverse=True,
    )
    out: list[CalibrationRoi | None] = [None] * len(rois)
    used: set[int] = set()
    for overlap, i, j in pairs:
        if overlap > 0 and out[i] is None and j not in used:
            out[i] = previous[j]
            used.add(j)
    return out


def row_shift(roi: CalibrationRoi, before: CalibrationRoi) -> float:
    """How far a crystal moved (rows), centre to centre. Columns aren't
    compared: calibrate trims them to the energies the crystal covers."""
    return _centre(roi.y) - _centre(before.y)


def _centre(r: tuple[int, int]) -> float:
    return (r[0] + r[1]) / 2


def lost_crystals(
    rois: list[CalibrationRoi],
    previous: list[CalibrationRoi],
    matches: list[CalibrationRoi | None],
) -> list[str]:
    """The previous calibration's calibrated crystals this one doesn't
    calibrate: not found again, or found but failing its fit (as when they
    moved and weren't searched for)."""
    good = {
        m.name
        for r, m in zip(rois, matches, strict=True)
        if m is not None and r.enabled and r.calibrated
    }
    return [
        p.name for p in previous if p.enabled and p.calibrated and p.name not in good
    ]


def calibration_images(workdir: Path) -> dict[str, Path]:
    """The diagnostic images a calibration job wrote, by name."""
    found = {}
    for name, pattern in CALIBRATION_IMAGES.items():
        matches = sorted(workdir.glob(pattern))
        if matches:
            found[name] = matches[0]
    return found


def calibration_stats(workdir: Path) -> dict[str, Any]:
    """What pal keeps of a finished calibration: how many crystals it has,
    and how many of each line were calibrated."""
    version = workdir / VERSION_FILE
    rois = read_calibration(workdir / CALIBRATION_FILE)
    lines: dict[str, int] = {}
    for roi in rois:
        if roi.enabled and roi.calibrated:
            tag = f"{roi.element}{roi.emission}"
            lines[tag] = lines.get(tag, 0) + 1
    return {
        "xes_version": version.read_text(encoding="utf-8").strip()
        if version.is_file()
        else None,
        "crystals": len(rois),
        "calibrated": sum(lines.values()),
        "lines": lines,
    }
