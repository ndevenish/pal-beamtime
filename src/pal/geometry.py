"""Detector geometry from a refined DIALS .expt, read as JSON so the server
needs no dxtbx. Used by the image viewer, and for the values baked into a
run's .nxs when it is made."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class GeometryError(Exception):
    pass


@dataclass
class DetectorGeometry:
    pixel_size: tuple[float, float]  # fast, slow, mm
    beam_centre: tuple[float, float]  # fast, slow, pixels
    distance: float  # mm
    shape: tuple[int, int] | None = None  # slow, fast, if known
    tilt_deg: float = 0.0  # angle between the beam and the panel normal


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
        tilt_deg=float(
            np.degrees(np.arccos(np.clip(abs(along) / np.linalg.norm(normal), 0, 1)))
        ),
    )


_refined_cache: dict[tuple[Path, float], DetectorGeometry] = {}


def read_refined(path: Path) -> DetectorGeometry:
    """The refined geometry in `path`, cached by mtime. Raises GeometryError."""
    try:
        key = (path, path.stat().st_mtime)
        if key not in _refined_cache:
            _refined_cache[key] = _parse_refined(path)
        return _refined_cache[key]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise GeometryError(f"Can't read refined geometry {path}: {e}") from e
