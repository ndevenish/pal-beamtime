"""Space group and unit cell sanity checks (gemmi, so the server needs no cctbx)."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from functools import lru_cache
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gemmi import GroupOps, Op

try:
    import gemmi
except ImportError:  # pragma: no cover - gemmi is a dependency, but stay usable
    gemmi = None  # type: ignore[assignment]

ANGLE_TOL = 0.5  # degrees
LENGTH_TOL = 0.005  # relative


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= LENGTH_TOL * max(abs(a), abs(b))


def _angle(value: float, target: float) -> bool:
    return abs(value - target) <= ANGLE_TOL


def find_space_group(name: str):
    """A space group from a name in any usual form (P212121, P 21 21 21, H3,
    R3:R), or its number."""
    if gemmi is None:
        return None
    text = str(name).strip()
    # gemmi takes 0 as P1
    if text.isdigit() and not 1 <= int(text) <= 230:
        return None
    return gemmi.find_spacegroup_by_name(text)


def reference_space_group(path: Path) -> str | None:
    """The space group recorded by a coordinate reference, if readable."""
    if gemmi is None:
        return None
    try:
        return gemmi.read_structure(str(path)).spacegroup_hm or None
    except (RuntimeError, ValueError, OSError):
        return None


def space_group_name(name: str) -> str:
    """The short name (P212121, C2, H3) for a space group given in any form
    find_space_group takes; unknown ones are returned as given."""
    sg = find_space_group(name)
    return sg.short_name() if sg is not None else str(name).strip()


_SUBSCRIPTS = str.maketrans("12345", "₁₂₃₄₅")


def override_space_group(name: str) -> str:
    """Compact Hermann–Mauguin name, keeping the choice of axes and origin."""
    group = find_space_group(name)
    if group is None:
        raise ValueError(f"unknown space group {name!r}")
    return group.xhm().replace(" ", "")


def cell_parameters(values: Sequence[float]) -> list[float]:
    """Expand the shorthand for a right-angled cell and check its dimensions."""
    cell = list(values)
    if len(cell) == 3:
        cell.extend((90.0, 90.0, 90.0))
    if len(cell) != 6:
        raise ValueError("unit cell needs 6 values (or 3 for right angles)")
    if not all(math.isfinite(v) and v > 0 for v in cell):
        raise ValueError("unit cell values must be finite and positive")
    angles = cell[3:]
    if max(angles) >= 180 or 2 * max(angles) >= sum(angles) or sum(angles) >= 360:
        raise ValueError("unit cell angles do not enclose a positive volume")
    return cell


def space_group_label(name: str) -> str:
    """Format the compact Hermann–Mauguin symbol using Gemmi's axis tokens."""
    sg = find_space_group(name)
    if sg is None:
        return name.strip()
    _, *axes = sg.hm.split()
    short = sg.short_name()
    if "".join(axes) != short[1:]:
        # The short monoclinic symbol omits the two identity directions.
        compact = [axis for axis in axes if axis != "1"]
        if "".join(compact) == short[1:]:
            axes = compact
    formatted = [
        re.sub(r"(?<=^[2346])[1-5]", lambda m: m[0].translate(_SUBSCRIPTS), axis)
        for axis in axes
    ]
    # Numeric extension identifies an origin choice. Gemmi's short lattice
    # symbol already distinguishes hexagonal and rhombohedral axes (H vs R).
    origin = f":{sg.ext}" if sg.ext in ("1", "2") else ""
    return short[0] + "".join(formatted) + origin


def check_symmetry(space_group: str, cell: Sequence[float]) -> list[str]:
    """Problems with a space group name, and with a cell that doesn't fit it."""
    if gemmi is None:
        return []
    sg = find_space_group(space_group)
    if sg is None:
        return [f"unknown space group {space_group!r}"]
    if len(cell) != 6:
        return ["unit cell needs 6 values"]
    a, b, c, al, be, ga = cell
    if min(a, b, c) <= 0 or min(al, be, ga) <= 0:
        return ["unit cell values must be positive"]
    system = sg.crystal_system_str()
    rhombohedral_axes = sg.hm.startswith("R") and sg.ext == "R"
    problems = []

    def need(ok: bool, what: str) -> None:
        if not ok:
            problems.append(f"{system} space group {sg.hm} needs {what}")

    if system == "monoclinic":
        need(_angle(al, 90) and _angle(ga, 90), "alpha = gamma = 90")
    elif system == "orthorhombic":
        need(all(_angle(x, 90) for x in (al, be, ga)), "all angles 90")
    elif system == "tetragonal":
        need(_same(a, b), "a = b")
        need(all(_angle(x, 90) for x in (al, be, ga)), "all angles 90")
    elif system in ("trigonal", "hexagonal") and not rhombohedral_axes:
        need(_same(a, b), "a = b")
        need(
            _angle(al, 90) and _angle(be, 90) and _angle(ga, 120),
            "alpha = beta = 90, gamma = 120",
        )
    elif rhombohedral_axes:
        need(_same(a, b) and _same(b, c), "a = b = c")
        need(_angle(al, be) and _angle(be, ga), "alpha = beta = gamma")
    elif system == "cubic":
        need(_same(a, b) and _same(b, c), "a = b = c")
        need(all(_angle(x, 90) for x in (al, be, ga)), "all angles 90")
    return problems


type Vector = tuple[int, int, int]


def _dot(a: Vector, b: Sequence[int]) -> int:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _primitive(v: Vector) -> Vector:
    divisor = math.gcd(*v)
    return (v[0] // divisor, v[1] // divisor, v[2] // divisor) if divisor else v


def _cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _fixed_hkl(op: Op) -> list[Vector]:
    """Rows of Rᵀ−I, whose integer null space contains the HKLs fixed by R."""
    r = op.rot
    return [
        _primitive(
            (
                r[0][i] - (op.DEN if i == 0 else 0),
                r[1][i] - (op.DEN if i == 1 else 0),
                r[2][i] - (op.DEN if i == 2 else 0),
            )
        )
        for i in range(3)
    ]


def _negated_rotations(group: GroupOps) -> set[tuple[int, ...]]:
    return {
        tuple(sign * value for row in op.rot for value in row)
        for op in group.sym_ops
        for sign in (1, -1)
    }


def _absence_lost(old: GroupOps, new: GroupOps) -> bool:
    """Whether a reflection excluded by the old group is allowed by the new.

    On the subspace fixed by a source operation, its absence condition is
    periodic modulo Gemmi's translation denominator. Only target operations
    that fix the whole subspace can forbid every index in a residue class:
    a finite union of lower-dimensional subspaces cannot cover that class.
    """
    den = type(old.sym_ops[0]).DEN
    target = [(op.tran, _fixed_hkl(op)) for op in new]
    for op in old.sym_ops:
        if not any(t % den for t in op.tran):
            continue
        fixed = _fixed_hkl(op)
        normal = next((v for v in fixed if any(v)), None)
        if normal is None:
            # Identity centring translations already agree.
            continue
        axis = next((_cross(normal, v) for v in fixed if any(_cross(normal, v))), None)
        residues: Iterable[Vector]
        if axis is not None:
            axis = _primitive(axis)
            if any(_dot(v, axis) for v in fixed):
                continue  # only the origin is fixed
            a, b, c = axis
            residues = ((a * n, b * n, c * n) for n in range(den))
            relevant = [
                t for t, rows in target if all(_dot(v, axis) == 0 for v in rows)
            ]
        else:
            # A primitive normal means that every solution modulo den lifts
            # to an integer HKL in the plane.
            residues = (
                v
                for v in product(range(den), range(den), range(den))
                if _dot(v, normal) % den == 0
            )
            relevant = [
                t for t, rows in target if all(not any(_cross(v, normal)) for v in rows)
            ]
        old_translation = tuple(op.tran)
        for hkl in residues:
            if _dot(hkl, old_translation) % den and not any(
                _dot(hkl, tuple(t)) % den for t in relevant
            ):
                return True
    return False


@lru_cache(maxsize=256)
def symmetry_reintegration_reason(before: str, after: str) -> str | None:
    """Why a space group needs new integration, in the existing HKL basis."""
    source, requested = find_space_group(before), find_space_group(after)
    if source is None or requested is None:
        return "the original indexing symmetry cannot be verified"
    if source.hall == requested.hall:
        return None
    old, new = source.operations(), requested.operations()
    if not old.has_same_centring(new) or _negated_rotations(old) != _negated_rotations(
        new
    ):
        return "the indexing symmetry constraints change"
    if _absence_lost(old, new):
        return "the new space group allows reflections excluded by the original integration"
    return None
