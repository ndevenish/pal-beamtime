"""Synthetic PAL Rayonix h5 files, for tests and demos.

Mirrors the structure rayonix2nxs reads; the pixel data is noise. Real files
may differ in details: check against real data at the beamtime.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np


def write_rayonix_h5(
    path: Path,
    run: int,
    n_frames: int = 4,
    shape: tuple[int, int] = (64, 64),
    distance_mm: float = 120.0,
    wavelength: float = 1.2,
    rate_hz: float = 30.0,
    time: str = "2026-11-25 12:00:00",
) -> Path:
    import h5py

    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(run)
    with h5py.File(path, "w") as f:
        group = f.create_group(f"R{run:04d}")
        header = group.create_group("header")
        header["RunNumber"] = run
        header["time"] = time
        header["detector_0_modelname"] = "mx225hs"
        header["detector_0_name"] = "Rayonix"
        header["detector_0_distance"] = distance_mm
        header["detector_0_number_of_pixel"] = np.array(shape)
        header["xray_repetition_rate"] = rate_hz
        header["num_images"] = n_frames
        scan = group.create_group("scan_dat")
        scan.create_dataset(
            "raymx_data",
            data=rng.poisson(5, size=(n_frames, *shape)).astype(np.uint16),
            chunks=(1, *shape),
        )
        scan["photon_wavelength"] = np.full((n_frames,), wavelength)
    return path


def write_jungfrau_h5(
    path: Path, run: int, n_frames: int = 4, shape: tuple[int, int] = (16, 32)
) -> Path:
    """A PAL Jungfrau h5: corrected frames (keV) under one module's group."""
    import h5py

    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(run)
    with h5py.File(path, "w") as f:
        module = f.create_group(f"R{run:04d}/scan_dat/JF0.5M05_c0")
        module.create_dataset(
            "data",
            data=rng.normal(0, 0.3, size=(n_frames, *shape)).astype(np.float32),
            chunks=(1, *shape),
        )
        module["framenum"] = np.arange(n_frames, dtype=np.uint64)
    return path


def write_partial_copy(source: Path, dest: Path, fraction: float) -> Path:
    """Copy the first part of a file, as an in-progress transfer would leave it."""
    data = source.read_bytes()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data[: int(len(data) * fraction)])
    return dest


def mark_still_writing(path: Path) -> Path:
    """Set the superblock's "open for writing" flag, as in a copy rsync took
    while the detector was still writing the file. Needs a v0 superblock."""
    data = bytearray(path.read_bytes())
    if data[8] != 0:
        raise ValueError(f"{path}: superblock version {data[8]}, not 0")
    data[20] |= 1
    path.write_bytes(bytes(data))
    return path


def make_demo_visit(root: Path, runs: list[int], n_frames: int = 4) -> list[Path]:
    """A raw_data tree of synthetic runs, plus JUNGFRAU-like tracked files in
    raw_data_jf with the same run numbers."""
    out = []
    for run in runs:
        h5 = root / "raw_data" / f"{run:07d}" / f"{run:07d}.h5"
        out.append(write_rayonix_h5(h5, run, n_frames=n_frames))
        jf = root / "raw_data_jf" / f"{run:07d}" / f"{run:07d}_JFhM05_JF0.5M05_c0.h5"
        write_jungfrau_h5(jf, run, n_frames=n_frames)
    return out


def copy_tree(source: Path, dest: Path) -> None:
    shutil.copytree(source, dest, dirs_exist_ok=True)
