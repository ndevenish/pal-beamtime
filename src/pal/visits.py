"""Several visits served together: the visits file.

Each visit is one ordinary pal.yaml with its own database, proc tree and
config history; nothing is shared between them. The visits file only lists
them, for `pal serve --visits` and `pal tick --visits`:

    visits:
      - /data/ue_261126_SFX/proc/pal.yaml
      - ../ue_250512_SFX/proc/pal.yaml   # relative to this file
    default: ue_261126_SFX   # what / and the old unprefixed URLs go to
    max_in_flight: 200       # backend jobs of all the visits together
    host: 0.0.0.0            # else the default visit's server.host/port
    port: 8000

A visit is known by its `visit.name`, which is the first part of its pages'
URLs (`/ue_261126_SFX/runs`) and of its API (`/ue_261126_SFX/api/...`).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")

# First path segments that are never a visit: the server's own, the dev
# server's, and the frontend's pages (old unprefixed links to these redirect
# to the default visit). Files at the top of the frontend build are checked
# when the app starts (web/app.py).
PAGES = frozenset(
    {"runs", "pending", "datasets", "stale", "jobs", "xes", "config", "visits"}
)
RESERVED = PAGES | {
    "api",
    "assets",
    "dcserver",
    "expeye",
    "docs",
    "redoc",
    # Vite's dev server serves sources and dependencies at these
    "src",
    "node_modules",
    "lib",
}


def name_problem(
    name: str, taken: set[str] | frozenset[str] = frozenset()
) -> str | None:
    """Why `name` can't be a visit's name in URLs, or None if it can."""
    if not NAME.fullmatch(name):
        return (
            f"visit name {name!r} must start with a letter and have only "
            "letters, digits, _ and -"
        )
    if name in RESERVED or name in taken:
        return f"visit name {name!r} is used by the server itself"
    return None


class VisitsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visits: list[Path]
    default: str | None = None
    max_in_flight: int | None = None
    host: str | None = None
    port: int | None = None

    @field_validator("visits")
    @classmethod
    def _some(cls, value: list[Path]) -> list[Path]:
        if not value:
            raise ValueError("list at least one visit's config")
        return value

    @field_validator("max_in_flight")
    @classmethod
    def _positive(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("max_in_flight must be at least 1")
        return value


def load_visits(path: Path | str) -> VisitsFile:
    """The visits file, its config paths made absolute (relative ones are
    relative to the file)."""
    path = Path(path)
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError("The visits file must be a mapping")
    visits = VisitsFile(**data)
    base = path.resolve().parent
    visits.visits = [
        p if p.is_absolute() else (base / p).resolve() for p in visits.visits
    ]
    return visits
