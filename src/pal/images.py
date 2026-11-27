"""Read single frames from a run's raw Rayonix h5 for the web image viewer.

Frames are served as raw little-endian u16 with the geometry diffrant needs to
draw resolution rings, taken from, in order: the run's refined reference
geometry (the `geometry` table), the measured distance (nexus.distance; the
distance only, as jobs give it to dials.import), and the run's .nxs, which is
made here if the integrate job hasn't made it yet (or it's older than the h5). Without a .nxs (nexus disabled, run not ready, or making
it failed) the h5's own values stand in, as rayonix2nxs would write them. The
wavelength is always the h5's, per frame.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from dataclasses import dataclass
from pathlib import Path

import h5py
import numpy as np
import pint

from .config import Config
from .db import Database
from .pipeline import NexusTarget, Unresolvable, nexus_target, write_nexus
from .rayonix2nxs import PALRayonixRun

logger = logging.getLogger(__name__)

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
    beam_centre_source: str
    wavelength: float | None  # Å


@dataclass
class DetectorGeometry:
    pixel_size: tuple[float, float]  # fast, slow, mm
    beam_centre: tuple[float, float]  # fast, slow, pixels
    distance: float  # mm
    shape: tuple[int, int] | None = None  # slow, fast, if known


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


def _vec(values: list[float]) -> np.ndarray:
    v = np.asarray(values, dtype=float)
    if v.shape != (3,) or not np.all(np.isfinite(v)):
        raise ValueError(f"not a 3-vector: {values}")
    return v


def _parse_refined(path: Path) -> DetectorGeometry:
    """The first experiment's detector in a DIALS .expt (JSON): one flat panel,
    whose axes and origin are in the lab frame, and where the beam meets it."""
    with path.open() as f:
        expts = json.load(f)
    panels = expts["detector"][0]["panels"]
    if len(panels) != 1:
        raise ValueError(f"{len(panels)} panels; expected one")
    panel = panels[0]
    fast, slow = _vec(panel["fast_axis"]), _vec(panel["slow_axis"])
    origin = _vec(panel["origin"])
    normal = np.cross(fast, slow)
    beams = expts.get("beam") or [{}]
    # dxtbx's beam direction points back at the source
    direction = -_vec(beams[0].get("direction", [0, 0, 1]))
    direction /= np.linalg.norm(direction)
    along = float(direction @ normal)
    if abs(along) < 1e-6:
        raise ValueError("the beam doesn't meet the detector")
    hit = direction * float(origin @ normal) / along - origin
    pixel = (float(panel["pixel_size"][0]), float(panel["pixel_size"][1]))
    size_f, size_s = (int(n) for n in panel["image_size"])
    return DetectorGeometry(
        pixel_size=pixel,
        beam_centre=(float(hit @ fast) / pixel[0], float(hit @ slow) / pixel[1]),
        distance=abs(float(origin @ normal)),
        shape=(size_s, size_f),
    )


_refined_cache: dict[tuple[Path, float], DetectorGeometry] = {}


def refined_geometry(path: Path) -> DetectorGeometry:
    try:
        key = (path, path.stat().st_mtime)
        if key not in _refined_cache:
            _refined_cache[key] = _parse_refined(path)
        return _refined_cache[key]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise ImageError(f"Can't read refined geometry {path}: {e}", 409) from e


def _mm(dataset: h5py.Dataset) -> float:
    units = dataset.attrs.get("units", "mm")
    if isinstance(units, bytes):
        units = units.decode()
    return float(pint.Quantity(float(dataset[()]), units).to("mm").magnitude)


def nexus_geometry(path: Path) -> DetectorGeometry:
    """What rayonix2nxs wrote into a .nxs."""
    try:
        with h5py.File(path, "r") as f:
            det = f["entry/instrument/detector"]
            return DetectorGeometry(
                pixel_size=(_mm(det["x_pixel_size"]), _mm(det["y_pixel_size"])),
                beam_centre=(
                    float(det["beam_center_x"][()]),
                    float(det["beam_center_y"][()]),
                ),
                distance=_mm(det["distance"]),
            )
    except (OSError, KeyError, ValueError, pint.errors.PintError) as e:
        raise ImageError(f"Can't read geometry from {path}: {e}", 409) from e


_nexus_locks: dict[Path, threading.Lock] = {}
_nexus_locks_guard = threading.Lock()
# .nxs files that couldn't be made, keyed by the h5's mtime, so a failure
# isn't retried for every frame
_nexus_failures: dict[tuple[Path, float], str] = {}


def ensure_nexus(target: NexusTarget) -> Path:
    """The run's .nxs, made here (on the server) if the integrate job hasn't
    made it yet. Raises ImageError if it can't be made."""
    with _nexus_locks_guard:
        lock = _nexus_locks.setdefault(target.nxs, threading.Lock())
    with lock:
        if target.current():
            return target.nxs
        try:
            key = (target.nxs, target.raw.stat().st_mtime)
        except OSError as e:
            raise ImageError(f"Can't read {target.raw}: {e}", 409) from e
        if key in _nexus_failures:
            raise ImageError(_nexus_failures[key], 409)
        logger.info("Making %s for the image viewer", target.nxs)
        try:
            write_nexus(target)
        except RuntimeError as e:
            _nexus_failures[key] = message = f"Can't make {target.nxs.name}: {e}"
            logger.warning(message)
            raise ImageError(message, 409) from e
        return target.nxs


def read_geometry(
    config: Config, db: Database, run: int, path: Path, frame: int
) -> FrameGeometry:
    """Frame `frame` (from 1) of `path`, the run's Rayonix h5."""
    with _open(path) as f:
        group = _run_group(f)
        data = group["scan_dat/raymx_data"]
        index = _check_frame(data, frame)
        shape = (int(data.shape[1]), int(data.shape[2]))
        wavelength: float | None = None
        if "scan_dat/photon_wavelength" in group:
            values = group["scan_dat/photon_wavelength"]
            if index < values.shape[0]:
                wavelength = float(values[index])
        if wavelength is not None and not (
            math.isfinite(wavelength) and wavelength > 0
        ):
            wavelength = None
        raw = PALRayonixRun(None, group)
        raw_pixel, _ = raw.pixel_size(shape)
        raw_beam, raw_beam_source = raw.stored_beam_centre(shape)
        raw_distance = raw.detector_distance

    if refined := config.geometry_for(run):
        g = refined_geometry(refined)
        if g.shape is not None and g.shape != shape:
            raise ImageError(
                f"Refined geometry {refined.name} is for {g.shape[1]}x{g.shape[0]} "
                f"images, not {shape[1]}x{shape[0]}",
                409,
            )
        source = f"refined {refined.name}"
        return FrameGeometry(
            shape, g.pixel_size, g.beam_centre, g.distance, source, source, wavelength
        )

    geometry = DetectorGeometry(raw_pixel, raw_beam, raw_distance)
    distance_source, beam_source = "file header", raw_beam_source
    if config.nexus.enabled:
        try:
            nxs = ensure_nexus(nexus_target(config, db, run))
            geometry = nexus_geometry(nxs)
            distance_source = beam_source = nxs.name
        except Unresolvable as e:
            logger.debug("Run %d: no .nxs for the viewer: %s", run, e)
        except ImageError as e:
            beam_source += " (no .nxs)"
            logger.debug("Run %d: %s", run, e)
    if distance := config.nexus_distance_for(run):
        # As the jobs do at import: the .nxs has the h5 header's
        geometry.distance, distance_source = distance, "nexus.distance"
    return FrameGeometry(
        shape,
        geometry.pixel_size,
        geometry.beam_centre,
        geometry.distance,
        distance_source,
        beam_source,
        wavelength,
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
