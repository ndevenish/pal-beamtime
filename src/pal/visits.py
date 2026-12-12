"""Several visits served together: the visits file.

Each visit is one ordinary pal.yaml with its own database, proc tree and
config history; nothing is shared between them. The visits file only lists
them, for `pal serve --visits` and `pal tick --visits`:

    visits:
      - /data/ue_261126_SFX/proc/pal.yaml
      - ../ue_250512_SFX/proc/pal.yaml   # relative to this file
    default: ue_261126_SFX   # what / and the old unprefixed URLs go to
    host: 0.0.0.0            # else the default visit's server.host/port
    port: 8000
    backend:                 # replaces every visit's own `backend:`
      kind: condor
      max_in_flight: 200     # backend jobs of all the visits together
    frontend:                # replaces every visit's own `frontend:`
      max_in_flight: 1       # frontend jobs of all the visits together
    auth:                    # logging in (auth.py): none, password, users, oidc
      mode: users
      admins: [abc12345]

A `visits` entry is a config's path, or a mapping with its `config` and the
lists of who may view and edit it:

      - config: /data/ue_261126_SFX/proc/pal.yaml
        viewers: ["@sfx-team", xyz98765]
        editors: [abc12345]

A visit is known by its `visit.name`, which is the first part of its pages'
URLs (`/ue_261126_SFX/runs`) and of its API (`/ue_261126_SFX/api/...`).

The top-level `max_in_flight` is the older way to cap the backend jobs of all
the visits: with `backend:` it is an alias for `backend.max_in_flight`;
without, it caps them together on top of each visit's own cap.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .auth import AuthConfig, Role, VisitAccess
from .config import BackendConfig, Config, FrontendConfig

logger = logging.getLogger(__name__)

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
    "auth",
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
    # Set here, these replace each visit's own sections (apply_central)
    backend: BackendConfig | None = None
    frontend: FrontendConfig | None = None
    auth: AuthConfig = Field(default_factory=AuthConfig)
    # What any logged-in user gets on a visit with no lists
    default_access: Role | None = None
    # The lists of the visits given as mappings, in the order listed: made
    # from `visits` (_entries), which keeps only their paths
    visit_access: list[VisitAccess] = Field(default_factory=list, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _entries(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not isinstance(data.get("visits"), list):
            return data
        paths, lists = [], list(data.get("visit_access") or [])
        for entry in data["visits"]:
            if isinstance(entry, dict):
                access = VisitAccess(**entry)
                paths.append(access.config)
                lists.append(access)
            else:
                paths.append(entry)
        return {**data, "visits": paths, "visit_access": lists}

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

    @model_validator(mode="after")
    def _alias(self) -> VisitsFile:
        if self.backend is not None and self.max_in_flight is not None:
            if "max_in_flight" in self.backend.model_fields_set:
                raise ValueError(
                    "max_in_flight is set twice: at the top level (the old "
                    "spelling) and in backend; keep backend.max_in_flight"
                )
            self.backend.max_in_flight = self.max_in_flight
            self.max_in_flight = None
        if self.backend is not None and self.backend.max_in_flight < 1:
            raise ValueError("backend.max_in_flight must be at least 1")
        return self

    @model_validator(mode="after")
    def _auth(self) -> VisitsFile:
        if self.auth.mode == "password" and (
            self.auth.admins or any(a.listed for a in self.visit_access)
        ):
            raise ValueError(
                "auth.mode password knows nobody's name, so admins and the "
                "visits' viewers/editors can't apply: use default_access, or "
                "mode users or oidc"
            )
        if self.auth.mode == "none" and (
            self.auth.admins
            or any(a.listed for a in self.visit_access)
            or self.default_access
        ):
            logger.warning(
                "The visits file lists who may use each visit, but auth.mode "
                "is none: everyone can use every visit"
            )
        return self

    def access_for(self, config_path: Path) -> VisitAccess | None:
        """The lists of the visit with this config, if given as a mapping."""
        path = Path(config_path).resolve()
        return next(
            (a for a in self.visit_access if Path(a.config).resolve() == path), None
        )

    @property
    def backend_limit(self) -> int | None:
        """The cap on backend jobs of all the visits together, if any."""
        return self.backend.max_in_flight if self.backend else self.max_in_flight

    def restart_fields(self) -> tuple:
        """What a running server can't change without a restart."""
        return (
            self.visits,
            self.default,
            self.host,
            self.port,
            self.auth.restart_fields(),
        )


def apply_central(config: Config, spec: VisitsFile | None) -> list[str]:
    """Replace the visit's `backend`/`frontend` with the server file's, where
    it sets them. Returns a warning for each section the visit's config also
    sets, which is ignored."""
    warnings: list[str] = []
    if spec is None:
        return warnings
    for section in ("backend", "frontend"):
        central = getattr(spec, section)
        if central is None:
            continue
        if section in config.model_fields_set:
            warnings.append(
                f"{section}: set centrally in the server's visits file; "
                "this config's is ignored"
            )
        setattr(config, section, central.model_copy(deep=True))
    return warnings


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
    for access in visits.visit_access:
        if not access.config.is_absolute():
            access.config = (base / access.config).resolve()
    visits.auth.resolve(base)
    if visits.backend is not None:
        visits.backend.resolve(base)
    return visits


class Central:
    """The server file as a running server sees it: re-read when it changes
    (`maybe_reload`, from every visit's background loop), its scheduler
    settings applied live through `generation` and the shared limits. What
    needs a restart (the visits list, default, host, port) is only reported."""

    def __init__(self, spec: VisitsFile, path: Path | None = None):
        from .scheduler import SharedLimit

        self.path = Path(path) if path else None
        self.spec = spec
        self.started = spec.restart_fields()
        self.mtime = self.path.stat().st_mtime if self.path else None
        # Bumped on each reload that is applied: engines re-apply their config
        self.generation = 0
        self.error: str | None = None
        self.restart: str | None = None
        limit = spec.backend_limit
        self.shared = SharedLimit(limit) if limit else None
        self.shared_frontend = (
            SharedLimit(spec.frontend.max_in_flight) if spec.frontend else None
        )
        self._lock = threading.Lock()
        # More warnings for every visit's header (the auth manager's)
        self.banner_sources: list[Callable[[], list[str]]] = []

    def banners(self) -> list[str]:
        return [
            *(m for m in (self.error, self.restart) if m),
            *(m for source in self.banner_sources for m in source()),
        ]

    def maybe_reload(self) -> bool:
        """Re-read the file if it changed; whether new settings were applied."""
        if self.path is None:
            return False
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except FileNotFoundError:
                self.error = f"Visits file {self.path} is missing"
                return False
            if mtime == self.mtime:
                return False
            self.mtime = mtime
            try:
                spec = load_visits(self.path)
                self._check_limits(spec)
            except Exception as e:  # noqa: BLE001
                self.error = f"Visits file not reloaded: {e}"
                logger.error(self.error)
                return False
            self.error = None
            self.restart = (
                None
                if spec.restart_fields() == self.started
                else "The visits file's visits, default, host, port, auth mode "
                "or oidc settings changed: restart the server to use them"
            )
            self.spec = spec
            if self.shared and spec.backend_limit:
                self.shared.limit = spec.backend_limit
            if self.shared_frontend and spec.frontend:
                self.shared_frontend.limit = spec.frontend.max_in_flight
            self.generation += 1
            logger.info("Reloaded visits file")
            return True

    def _check_limits(self, spec: VisitsFile) -> None:
        """A shared limit can change, but not appear or go, while running."""
        if (self.shared is None) != (spec.backend_limit is None) or (
            self.shared_frontend is None
        ) != (spec.frontend is None):
            raise ValueError(
                "adding or removing a shared max_in_flight, or the frontend "
                "section, needs a restart"
            )
