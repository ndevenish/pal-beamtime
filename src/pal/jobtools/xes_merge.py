"""Sum the calibrated XES spectra from the detector-space calibration groups."""

import csv
import json
import math
import re
import tomllib
from collections import defaultdict
from pathlib import Path

HEADER = ("energy_ev", "wavelength_a", "signal_photons", "error", "n_rois")
HC_EV_A = 12398.419843


Bin = tuple[float, float, int]
Row = tuple[float, float, float, int]


def read_group(directory: Path, files: list[str]) -> dict[str, tuple[float, list[Row]]]:
    labels = [
        Path(file).name.removeprefix("run_").removesuffix("_sum.h5") for file in files
    ]
    label = (
        labels[0] if len(labels) == 1 else f"{labels[0]}-{labels[-1]}_{len(labels)}runs"
    )
    with (directory / "xes.toml").open("rb") as stream:
        step = tomllib.load(stream).get("merge_step_ev", 0.25)
    if not math.isfinite(step) or step < 0.0001:
        raise ValueError(f"{directory}: invalid energy bin width {step}")
    lines = {}
    for path in sorted((directory / "spectra").glob(f"run_{label}_*.csv")):
        tag = path.stem.removeprefix(f"run_{label}_")
        if not re.fullmatch(r"[A-Z][a-z]?K[ab]", tag):
            continue
        with path.open(newline="") as stream:
            reader = csv.DictReader(stream)
            if tuple(reader.fieldnames or ()) != HEADER:
                continue
            rows = [
                (
                    float(row["energy_ev"]),
                    float(row["signal_photons"]),
                    float(row["error"]) ** 2,
                    int(row["n_rois"]),
                )
                for row in reader
            ]
        if not rows or any(
            not all(map(math.isfinite, row))
            or not math.isclose(row[0], rows[0][0] + i * step, abs_tol=0.00011)
            for i, row in enumerate(rows)
        ):
            raise ValueError(f"{path}: invalid spectrum or energy grid")
        lines[tag] = (step, rows)
    if not lines:
        raise ValueError(
            f"{directory}: no calibrated spectra for all expected runs ({label})"
        )
    return lines


def rebin(
    rows: list[Row], step: float, left: float, width: float, size: int
) -> list[Bin]:
    """Distribute photons and counting variance by bin overlap, as xes does."""
    output: list[Bin] = [(0.0, 0.0, 0)] * size
    start = rows[0][0] - step / 2
    for i, (_, signal, variance, rois) in enumerate(rows):
        lo = (start - left + i * step) / width
        hi = (start - left + (i + 1) * step) / width
        for j in range(max(0, math.floor(lo)), min(size, math.ceil(hi))):
            fraction = max(0.0, min(hi, j + 1) - max(lo, j)) * width / step
            if fraction <= 1e-10:
                continue
            s, v, n = output[j]
            output[j] = s + fraction * signal, v + fraction * variance, max(n, rois)
    return output


def write_spectrum(path: Path, energies: list[float], bins: list[Bin]) -> None:
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADER)
        for energy, (signal, variance, rois) in zip(energies, bins, strict=True):
            writer.writerow(
                (energy, HC_EV_A / energy, signal, math.sqrt(variance), rois)
            )


def merge(directory: Path, files_by_group: list[list[str]]) -> None:
    lines: dict[str, list[tuple[int, float, list[Row]]]] = defaultdict(list)
    for i, files in enumerate(files_by_group, start=1):
        for tag, (step, rows) in read_group(
            directory / f"calibration-{i}", files
        ).items():
            lines[tag].append((i, step, rows))

    spectra = directory / "spectra"
    components = spectra / "calibrations"
    components.mkdir(parents=True)
    for tag, inputs in lines.items():
        width = max(step for _, step, _ in inputs)
        left = min(rows[0][0] - step / 2 for _, step, rows in inputs)
        right = max(rows[0][0] + (len(rows) - 0.5) * step for _, step, rows in inputs)
        size = math.ceil(round((right - left) / width, 10))
        energies = [left + (i + 0.5) * width for i in range(size)]
        rebinned = []
        for index, step, rows in inputs:
            bins = rebin(rows, step, left, width, size)
            write_spectrum(components / f"{index}_{tag}.csv", energies, bins)
            rebinned.append(bins)
        summed = [
            (
                sum(s for s, _, _ in bins),
                sum(v for _, v, _ in bins),
                sum(n for _, _, n in bins),
            )
            for bins in zip(*rebinned, strict=True)
        ]
        write_spectrum(spectra / f"run_combined_{tag}.csv", energies, summed)
    print(
        f"Combined {len(files_by_group)} XES calibration groups across {len(lines)} emission lines"
    )


if __name__ == "__main__":
    directory = Path.cwd()
    job = json.loads((directory / "job.json").read_text(encoding="utf-8"))
    merge(directory, [group["files"] for group in job["context"]["calibration_groups"]])
