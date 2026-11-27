"""Read single frames from a run's raw Rayonix h5 for the web image viewer.

Frames are served as raw little-endian u16 with the geometry diffrant needs to
draw resolution rings, taken from, in order: the run's refined reference
geometry (the `geometry` table), the measured distance (nexus.distance; the
distance only, as jobs give it to dials.import), and the run's .nxs, which is
made here (`nexus.ensure`) if it hasn't been made yet or is older than the h5.
Without a .nxs (nexus disabled, run not ready, or making it failed) the h5's
own values stand in, as rayonix2nxs would write them. The
wavelength is always the h5's, per frame.
"""

from __future__ import annotations

import io
import json
import logging
import math
import pickle
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import h5py
import numpy as np
import pint

from . import nexus
from .config import Config
from .db import Database
from .geometry import DetectorGeometry, GeometryError, read_refined
from .nexus import NexusError
from .pipeline import Unresolvable, nexus_target, run_target
from .rayonix2nxs import PALRayonixRun

logger = logging.getLogger(__name__)

# keV·Å
HC = 12.398419843320026
# dxtbx's highest trusted count for these files (see rayonix2nxs); 65535 is saturated
TRUSTED_MAX = 65534
# What masked pixels are served as: above TRUSTED_MAX, so diffrant draws them as
# masked (red with "Show mask") and leaves them out of its histogram
MASKED = 65535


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


def refined_geometry(path: Path) -> DetectorGeometry:
    try:
        return read_refined(path)
    except GeometryError as e:
        raise ImageError(str(e), 409) from e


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
            nxs = nexus.ensure(nexus_target(config, db, run))
            geometry = nexus_geometry(nxs)
            distance_source = beam_source = nxs.name
        except Unresolvable as e:
            logger.debug("Run %d: no .nxs for the viewer: %s", run, e)
        except (NexusError, ImageError) as e:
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


class _Flex:
    """Stands in for scitbx's flex.bool and flex.grid when unpickling a mask."""

    def __init__(self, *args: object) -> None:
        self.args = args
        self.state: object = None

    def __setstate__(self, state: object) -> None:
        self.state = state


class _MaskUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> type:
        if module == "scitbx_array_family_flex_ext" and name in ("bool", "grid"):
            return type(name, (_Flex,), {})
        raise pickle.UnpicklingError(f"{module}.{name} isn't part of a mask")


@lru_cache(maxsize=8)
def _read_mask(path: str, mtime_ns: int) -> np.ndarray:
    with open(path, "rb") as f:
        panels = _MaskUnpickler(io.BytesIO(f.read())).load()
    if not isinstance(panels, tuple) or len(panels) != 1:
        raise ValueError("not a single-panel mask")
    grid, data = panels[0].state
    (slow0, fast0), (slow1, fast1), _ = grid.args
    shape = (slow1 - slow0, fast1 - fast0)
    # flex.bool pickles as a size header then one b"0"/b"1" per pixel
    n = shape[0] * shape[1]
    if not isinstance(data, bytes) or len(data) < n:
        raise ValueError("pixel data too short")
    good = np.frombuffer(data[-n:], dtype=np.uint8)
    if not np.isin(good, (ord("0"), ord("1"))).all():
        raise ValueError("pixel data isn't a flex.bool")
    masked = (good == ord("0")).reshape(shape)
    masked.flags.writeable = False  # shared by the cache
    return masked


def read_mask(path: Path) -> np.ndarray:
    """A DIALS .mask (a pickled tuple of flex.bool, True = good) as a (slow, fast)
    array that is True where pixels are masked. Read without cctbx."""
    try:
        return _read_mask(str(path), path.stat().st_mtime_ns)
    except (
        OSError,
        pickle.UnpicklingError,
        ValueError,
        TypeError,
        AttributeError,
    ) as e:
        raise ImageError(f"Can't read mask {path.name}: {e}", 409) from e


def apply_mask(config: Config, run: int, pixels: np.ndarray) -> Path | None:
    """Set the pixels the run's assigned mask excludes to MASKED, in place.
    Returns the mask applied, if any."""
    path = config.mask_for(run)
    if path is None:
        return None
    mask = read_mask(path)
    if mask.shape != pixels.shape:
        raise ImageError(
            f"Mask {path.name} is for {mask.shape[1]}x{mask.shape[0]} images, "
            f"not {pixels.shape[1]}x{pixels.shape[0]}",
            409,
        )
    pixels[mask] = MASKED
    return path


def energy_kev(wavelength: float | None) -> float | None:
    return HC / wavelength if wavelength else None


# Indexing results, for stepping through the indexed frames in the viewer

Cell = tuple[float, float, float, float, float, float]


@dataclass
class Lattice:
    unit_cell: Cell
    space_group: str | None


@dataclass
class IndexedFrame:
    frame: int  # from 1, as the viewer numbers them
    lattices: list[Lattice] = field(default_factory=list)


def _cell(a: list[float], b: list[float], c: list[float]) -> Cell:
    """a, b, c, alpha, beta, gamma from the real-space vectors."""

    def dot(u: list[float], v: list[float]) -> float:
        return sum(x * y for x, y in zip(u, v, strict=True))

    la, lb, lc = (math.sqrt(dot(v, v)) for v in (a, b, c))

    def angle(u: list[float], v: list[float], lu: float, lv: float) -> float:
        return math.degrees(math.acos(max(-1.0, min(1.0, dot(u, v) / (lu * lv)))))

    alpha, beta, gamma = angle(b, c, lb, lc), angle(a, c, la, lc), angle(a, b, la, lb)
    return (
        round(la, 2),
        round(lb, 2),
        round(lc, 2),
        round(alpha, 2),
        round(beta, 2),
        round(gamma, 2),
    )


def _space_group(hall: str | None) -> str | None:
    if not hall:
        return None
    try:
        import gemmi

        sg = gemmi.find_spacegroup_by_ops(gemmi.symops_from_hall(hall))
    except Exception:  # noqa: BLE001 - gemmi missing, or a symbol it can't read
        return hall.strip()
    return sg.hm if sg else hall.strip()


def _frame(expt: dict, doc: dict) -> int | None:
    """The 1-based frame of a still experiment, as ssx_results._frame_of finds it:
    its scan's first image, else its imageset's only index."""
    scan = expt.get("scan")
    if scan is not None:
        return int(doc["scan"][scan]["image_range"][0])
    imageset = expt.get("imageset")
    if imageset is not None:
        indices = doc["imageset"][imageset].get("single_file_indices") or []
        if len(indices) == 1:
            return int(indices[0]) + 1
    return None


def read_indexed(path: Path) -> dict[int, list[Lattice]]:
    """Frame → lattices in a dials indexed.expt, read as JSON (no dxtbx)."""
    try:
        doc = json.loads(path.read_text())
        out: dict[int, list[Lattice]] = {}
        for expt in doc["experiment"]:
            frame = _frame(expt, doc)
            if frame is None or expt.get("crystal") is None:
                continue
            crystal = doc["crystal"][expt["crystal"]]
            out.setdefault(frame, []).append(
                Lattice(
                    _cell(
                        crystal["real_space_a"],
                        crystal["real_space_b"],
                        crystal["real_space_c"],
                    ),
                    _space_group(crystal.get("space_group_hall_symbol")),
                )
            )
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise ImageError(f"Can't read {path}: {e}", 409) from e
    return out


@lru_cache(maxsize=64)
def _indexed_in(workdir: str) -> list[IndexedFrame]:
    """A finished job's workdir doesn't change, so this is cached by path."""
    frames: dict[int, list[Lattice]] = {}
    for expt in sorted(Path(workdir).glob("batch_*/indexed.expt")):
        for frame, lattices in read_indexed(expt).items():
            frames.setdefault(frame, []).extend(lattices)
    return [IndexedFrame(f, frames[f]) for f in sorted(frames)]


def indexed_frames(db: Database, run: int) -> tuple[dict | None, list[IndexedFrame]]:
    """The run's newest finished integrate job and the frames it indexed."""
    jobs = db.jobs(stage="integrate", target=run_target(run), states=("done",), limit=1)
    if not jobs:
        return None, []
    return jobs[0], _indexed_in(jobs[0]["workdir"])
