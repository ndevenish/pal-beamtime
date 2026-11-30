"""Space group and unit cell sanity checks (gemmi, so the server needs no cctbx)."""

from __future__ import annotations

import re
from collections.abc import Sequence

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


def space_group_name(name: str) -> str:
    """The short name (P212121, C2, H3) for a space group given in any form
    find_space_group takes; unknown ones are returned as given."""
    sg = find_space_group(name)
    return sg.short_name() if sg is not None else str(name).strip()


_SUBSCRIPTS = str.maketrans("12345", "₁₂₃₄₅")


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
