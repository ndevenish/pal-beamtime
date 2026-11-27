"""Read single frames from a run's raw Rayonix h5 for the web image viewer.

Frames are served as raw little-endian u16 with the geometry diffrant needs to
draw resolution rings. The geometry is what rayonix2nxs would write without a
refined reference geometry: pixel size and beam centre from the file, distance
from nexus.distance (else the file header), wavelength per frame.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import h5py
import numpy as np

from .config import Config
from .db import Database
from .rayonix2nxs import PALRayonixRun

# keV·Å
HC = 12.398419843320026
# dxtbx's highest trusted count for these files (see rayonix2nxs); 65535 is saturated
TRUSTED_MAX = 65534


class ImageError(Exception):
    """The run has no readable images, or not this frame. `status` is the HTTP
    status to answer with."""

    def __init__(self, message: str, status: int = 404) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class FrameGeometry:
    shape: tuple[int, int]  # slow, fast
    pixel_size: tuple[float, float]  # fast, slow, mm
    beam_centre: tuple[float, float]  # fast, slow, pixels
    distance: float  # mm
    distance_source: str
    wavelength: float | None  # Å


def rayonix_file(config: Config, db: Database, run: int) -> Path:
    """The run's Rayonix h5, whatever the detector's role."""
    if db.run(run) is None:
        raise ImageError(f"Run {run} not seen")
    paths = [
        Path(f["path"])
        for f in db.files(run)
        if (det := config.detectors.get(f["detector"])) and det.kind == "rayonix"
    ]
    if not paths:
        raise ImageError(f"Run {run} has no Rayonix file")
    if len(paths) > 1:
        raise ImageError(f"Run {run} has {len(paths)} Rayonix files", 409)
    return paths[0]


def _open(path: Path) -> h5py.File:
    try:
        return h5py.File(path, "r")
    except OSError as e:
        # Missing, or still being written/copied
        raise ImageError(f"Can't open {path.name}: {e}", 409) from e


def _run_group(f: h5py.File) -> h5py.Group:
    groups = [k for k in f if k.startswith("R") and k[1:].isdigit()]
    if len(groups) != 1 or "scan_dat/raymx_data" not in f[groups[0]]:
        raise ImageError(f"{f.filename}: not a PAL Rayonix run file", 409)
    return f[groups[0]]


def frame_count(path: Path) -> int:
    with _open(path) as f:
        return int(_run_group(f)["scan_dat/raymx_data"].shape[0])


def _check_frame(data: h5py.Dataset, frame: int) -> int:
    """1-based frame number → 0-based index."""
    if not 1 <= frame <= data.shape[0]:
        raise ImageError(f"Frame {frame} out of range 1-{data.shape[0]}")
    return frame - 1


def read_geometry(path: Path, frame: int, distance: float | None) -> FrameGeometry:
    with _open(path) as f:
        group = _run_group(f)
        data = group["scan_dat/raymx_data"]
        index = _check_frame(data, frame)
        shape = (int(data.shape[1]), int(data.shape[2]))
        run = PALRayonixRun(None, group)
        pixel_mm, _ = run.pixel_size(shape)
        beam_px, _ = run.stored_beam_centre(shape)
        if distance:
            distance_source = "nexus.distance"
        else:
            distance, distance_source = run.detector_distance, "file header"
        wavelength: float | None = None
        if "scan_dat/photon_wavelength" in group:
            values = group["scan_dat/photon_wavelength"]
            if index < values.shape[0]:
                wavelength = float(values[index])
        if wavelength is not None and not (
            math.isfinite(wavelength) and wavelength > 0
        ):
            wavelength = None
        return FrameGeometry(
            shape, pixel_mm, beam_px, distance, distance_source, wavelength
        )


def read_frame(path: Path, frame: int) -> np.ndarray:
    """One frame as a (slow, fast) little-endian uint16 array."""
    with _open(path) as f:
        data = _run_group(f)["scan_dat/raymx_data"]
        index = _check_frame(data, frame)
        try:
            pixels = data[index]
        except OSError as e:
            raise ImageError(f"Can't read frame {frame}: {e}", 409) from e
    return np.ascontiguousarray(pixels, dtype="<u2")


def energy_kev(wavelength: float | None) -> float | None:
    return HC / wavelength if wavelength else None
