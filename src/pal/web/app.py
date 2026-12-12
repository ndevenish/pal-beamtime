"""The web server: the background loop, the JSON API, the built frontend, and
the optional DCServer-compatible API."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from .. import auto_annotate, dcserver
from ..config import BackendKind, Config, load_config
from ..config_edit import ConfigEditor
from ..db import Database
from ..jobs import Backend, make_backend
from ..pipeline import all_targets, memoized, target_state
from ..publish import Publisher
from ..scheduler import Scheduler, SharedLimit
from ..version import version as pal_version
from ..visits import (
    NAME,
    PAGES,
    RESERVED,
    Central,
    VisitsFile,
    apply_central,
    load_visits,
    name_problem,
)
from ..watcher import Watcher
from . import api
from . import auth as web_auth
from .devproxy import ViteProxy

logger = logging.getLogger(__name__)
HERE = Path(__file__).parent
# Built by `npm run build` in frontend/
FRONTEND_DIST = HERE / "dist"
# Moorhen's Coot worker shares memory with its WebAssembly threads. The
# top-level page, the preview iframe and the worker all need isolation.
FRONTEND_ISOLATION_HEADERS = {
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
}
# Paths that are never the frontend's client-side routes
SERVER_PREFIXES = ("api/", "dcserver/", "expeye/", "auth/", "docs", "openapi.json")

# Set by `pal serve --reload` for app_from_env
RELOAD_ENV = "PAL_SERVE_OPTIONS"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# Serving several visits, each background loop's thread is named for its visit
VISITS_LOG_FORMAT = "%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s"

# Written into index.html by the Vite build (frontend/vite.config.ts)
BUILD_META = re.compile(rb'<meta name="pal-build" content="([^"]+)"')
VERSION_META = re.compile(rb'<meta name="pal-version" content="([^"]+)"')
# Polled every few seconds by each open page: not worth an access log line each
QUIET_PATHS = ("/api/version", "/api/stale", "/api/visits")


class QuietPolling(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn.access args: (client, method, path, http version, status)
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path = args[2].split("?", 1)[0]
            # Also a visit's own: /<visit>/api/version
            under_visit = "/" + path.lstrip("/").partition("/")[2]
            return path not in QUIET_PATHS and under_visit not in QUIET_PATHS
        return True


_access = logging.getLogger("uvicorn.access")
if not any(isinstance(f, QuietPolling) for f in _access.filters):
    _access.addFilter(QuietPolling())

NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>pal</title>
<body style="font: 15px system-ui, sans-serif; max-width: 46em; margin: 3em auto">
<h1>The web interface hasn't been built</h1>
<p>pal is running, but there is no built frontend in <code>{dist}</code>. Build it with</p>
<pre>cd frontend &amp;&amp; npm ci &amp;&amp; npm run build</pre>
<p>and reload this page; no restart is needed. The CLI and the
<a href="/api/status">JSON API</a> work without it.</p>
"""


class Engine:
    """Owns the config, database and background loop."""

    def __init__(
        self,
        config_path: Path,
        backend: Backend | None = None,
        background: bool = True,
        shared: SharedLimit | None = None,
        backend_kind: BackendKind | None = None,
        central: Central | None = None,
    ):
        """`backend_kind` overrides the config's backend (`pal serve
        --backend`). `shared` caps backend jobs together with other visits'
        engines (else `central`'s, if any). `central`: the server file, whose
        backend/frontend sections replace the config's."""
        self.config_path = Path(config_path)
        self.central = central
        self.backend_kind = backend_kind
        self._central_generation = central.generation if central else 0
        self.central_warnings: list[str] = []
        self.config: Config = self._load()
        self.config_mtime = self.config_path.stat().st_mtime
        # Fixed for the server's life: it is in the visit's URLs
        self.name = self.config.visit.name
        if backend is None and backend_kind:
            backend = make_backend(self.config)
        self.config_error: str | None = None
        self.db = Database(self.config.db_path())
        self.editor = ConfigEditor(
            self.config_path, self.db, self.config.server.config_git_commit
        )
        self.publisher = Publisher(self.config, self.db)
        self.scheduler = Scheduler(
            self.config,
            self.db,
            backend,
            listeners=[self.publisher],
            # Without a background loop (tests), make them as each tick needs
            nexus="background" if background else "inline",
            shared=shared or (central.shared if central else None),
            shared_frontend=central.shared_frontend if central else None,
        )
        self.watcher = Watcher(self.config, self.db)
        self.background = background
        # Part of /api/version, so open pages refetch after a restart or reload
        self.started = time.time()
        self.last_scan: float | None = None
        self._last_scan_pass: float | None = None
        self.last_tick: float | None = None
        self.loop_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._stale_cache: tuple[float, dict[str, list]] | None = None
        self.frontend_dist: Path | None = None
        self._build_cache: (
            tuple[tuple[int, int], tuple[str | None, str | None]] | None
        ) = None

    def frontend_build(self) -> tuple[str | None, str | None]:
        """The build id and version in the served index.html, so open pages
        can reload themselves when the frontend is rebuilt under them."""
        if self.frontend_dist is None:
            return None, None
        index = self.frontend_dist / "index.html"
        try:
            st = index.stat()
        except OSError:
            return None, None
        key = (st.st_mtime_ns, st.st_size)
        if self._build_cache is None or self._build_cache[0] != key:
            text = index.read_bytes()
            found = [
                m[1].decode() if (m := r.search(text)) else None
                for r in (BUILD_META, VERSION_META)
            ]
            self._build_cache = (key, (found[0], found[1]))
        return self._build_cache[1]

    def _load(self) -> Config:
        """The config file with the server file's settings applied."""
        config = load_config(self.config_path)
        self.central_warnings = apply_central(
            config, self.central.spec if self.central else None
        )
        if self.backend_kind:
            config.backend.kind = self.backend_kind
        return config

    def central_sections(self) -> set[str]:
        """The config sections the server file sets for this visit."""
        spec = self.central.spec if self.central else None
        return {name for name in ("backend", "frontend") if getattr(spec, name, None)}

    def banners(self) -> list[str]:
        """Warnings for the page header: the server file's, and this
        config's sections that it overrides."""
        return [
            *(self.central.banners() if self.central else []),
            *self.central_warnings,
        ]

    # Config reloading: a broken edit keeps the old config and shows an error

    def maybe_reload(self, force: bool = False) -> None:
        if self.central is not None:
            self.central.maybe_reload()
            if self.central.generation != self._central_generation:
                self._central_generation = self.central.generation
                force = True
        try:
            mtime = self.config_path.stat().st_mtime
        except FileNotFoundError:
            self.config_error = f"Config file {self.config_path} is missing"
            return
        if mtime == self.config_mtime and not force:
            return
        self.config_mtime = mtime
        try:
            config = self._load()
        except Exception as e:  # noqa: BLE001
            self.config_error = f"Config not reloaded: {e}"
            logger.error(self.config_error)
            return
        with self._lock:
            self.config = config
            self.config_error = None
            self.scheduler.config = config
            # The backend keeps its own settings (condor memory, avoid_hosts):
            # a change of backend kind still needs a restart
            if reconfigure := getattr(self.scheduler.backend, "reconfigure", None):
                reconfigure(config)
            self.watcher = Watcher(config, self.db)
            self.publisher.config = config
            self.editor.git_commit = config.server.config_git_commit
            self._stale_cache = None
        logger.info("Reloaded config")

    # Background loop

    def step(self) -> None:
        with self._lock:
            self.maybe_reload()
            now = time.time()
            if (
                self._last_scan_pass is None
                or now - self._last_scan_pass >= self.config.server.scan_interval
            ):
                self._last_scan_pass = now
                if self.config.server.watch:
                    before = {r["run"] for r in self.db.runs() if r["ready_at"]}
                    self.watcher.scan()
                    self.last_scan = now
                    auto_annotate.step(
                        self.db, time.time(), self.config.server.runs_locked
                    )
                    for row in self.db.runs():
                        if row["ready_at"] and row["run"] not in before:
                            self.publisher.run_ready(row["run"])
                else:
                    # Unwatched (the visit is over) nothing new arrives, and
                    # a still-active auto-annotation runs out
                    auto_annotate.step(
                        self.db, time.time(), self.config.server.runs_locked
                    )
            if (
                self.last_tick is None
                or now - self.last_tick >= self.config.server.schedule_interval
            ):
                self.scheduler.tick()
                self.last_tick = now

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
                self.loop_error = None
            except Exception as e:  # noqa: BLE001
                logger.exception("Background loop")
                self.loop_error = f"{type(e).__name__}: {e}"
            self._stop.wait(1.0)

    def start(self) -> None:
        if self.background and self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name=f"pal-loop:{self.name}", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    def stale(self, max_age: float = 30) -> dict[str, list]:
        now = time.time()
        if self._stale_cache and now - self._stale_cache[0] < max_age:
            return self._stale_cache[1]
        out: dict[str, list] = {}
        with memoized():
            for stage, targets in all_targets(self.config, self.db).items():
                out[stage] = [
                    s
                    for s in (
                        target_state(self.config, self.db, stage, t) for t in targets
                    )
                    if s.status == "stale"
                ]
        self._stale_cache = (now, out)
        return out

    def invalidate(self) -> None:
        self._stale_cache = None

    @property
    def lock(self) -> threading.RLock:
        """Held by the background loop for each pass: hold it to change the
        config and the database together, unseen in between."""
        return self._lock


class Visits:
    """The visits one server serves, by name, in the order listed; and those
    whose config couldn't be loaded at startup (a restart retries them)."""

    def __init__(
        self,
        engines: list[Engine],
        default: str | None = None,
        unavailable: list[tuple[Path, str]] | None = None,
        shared: SharedLimit | None = None,
        central: Central | None = None,
    ):
        self.engines = {e.name: e for e in engines}
        if len(self.engines) != len(engines):
            names = [e.name for e in engines]
            twice = sorted({n for n in names if names.count(n) > 1})
            raise ValueError(f"two visits have the same name: {', '.join(twice)}")
        if default is not None and default not in self.engines:
            raise ValueError(f"default visit {default!r} isn't one of the visits")
        self.default = default or engines[0].name
        self.unavailable = unavailable or []
        self.central = central
        self.shared = shared or (central.shared if central else None)

    def __iter__(self):
        return iter(self.engines.values())

    def __len__(self) -> int:
        return len(self.engines)

    @property
    def default_engine(self) -> Engine:
        return self.engines[self.default]


def load_engines(
    config_paths: list[Path],
    backend: Backend | None = None,
    background: bool = True,
    default: str | None = None,
    backend_kind: BackendKind | None = None,
    taken: set[str] | frozenset[str] = frozenset(),
    central: Central | None = None,
) -> Visits:
    """An engine per visit. A visit whose config won't load is left out (and
    listed as unavailable), unless none loads. `taken`: names that are files
    of the frontend build, which can't be visits either. `central`: the
    server file's settings and shared limits."""
    engines: list[Engine] = []
    unavailable: list[tuple[Path, str]] = []
    for path in config_paths:
        try:
            engine = Engine(
                path, backend, background, backend_kind=backend_kind, central=central
            )
        except Exception as e:  # noqa: BLE001
            if len(config_paths) == 1:
                raise
            logger.exception("Visit config %s not loaded", path)
            unavailable.append((Path(path), f"{type(e).__name__}: {e}"))
            continue
        if problem := name_problem(engine.name, taken):
            raise ValueError(f"{path}: {problem}")
        engines.append(engine)
    if not engines:
        raise ValueError(
            "no visit's config could be loaded: "
            + "; ".join(f"{p}: {e}" for p, e in unavailable)
        )
    return Visits(engines, default, unavailable, central=central)


def _quietly(call: Callable[[], object]) -> None:
    try:
        call()
    except Exception:  # noqa: BLE001
        pass


def _config_of(engine: Engine) -> Callable[[], Config]:
    """The engine's current config, whenever it is asked for."""
    return lambda: engine.config


def app_from_env() -> FastAPI:
    """The app for `pal serve --reload`, which re-imports it on each change."""
    options = json.loads(os.environ[RELOAD_ENV])
    # A fresh process: set up logging as `pal [-v] serve` did
    logging.basicConfig(
        level=options["log_level"],
        format=options.get("log_format") or LOG_FORMAT,
    )
    visits_path = options.get("visits")
    if visits_path:
        spec = load_visits(visits_path)
    else:
        spec = VisitsFile(visits=[Path(options["config"])])
    return create_app(
        spec,
        backend_kind=options["backend"],
        vite_url=options.get("vite_url"),
        visits_path=Path(visits_path) if visits_path else None,
    )


def create_app(
    config: Path | VisitsFile,
    backend: Backend | None = None,
    background: bool = True,
    frontend_dist: Path | None = None,
    vite_url: str | None = None,
    vite_transport: httpx.AsyncBaseTransport | None = None,
    backend_kind: BackendKind | None = None,
    visits_path: Path | None = None,
    oidc_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    """Serve one visit's config, or each visit of a visits file. With
    `vite_url` (`pal serve --dev`), the frontend comes from the Vite dev
    server instead of the build in `frontend_dist`. `backend` is used by
    every visit (tests); `backend_kind` overrides each visit's own.
    `visits_path`: where the visits file is, to re-read it when it changes.
    `oidc_transport`: how to reach the OIDC provider (tests)."""
    spec = config if isinstance(config, VisitsFile) else VisitsFile(visits=[config])
    central = Central(spec, visits_path)
    dist = (frontend_dist or FRONTEND_DIST).resolve()
    vite = ViteProxy(vite_url, vite_transport) if vite_url else None
    visits = load_engines(
        spec.visits,
        backend,
        background,
        default=spec.default,
        backend_kind=backend_kind,
        taken={p.name for p in dist.iterdir()} if dist.is_dir() else set(),
        central=central,
    )
    engine = visits.default_engine
    pal_version()  # now: the code that runs, not git's state at the first request
    auth = web_auth.AuthManager(central, visits, oidc_transport)
    if not vite:
        # Dev pages have no build id, so only report one for the build
        for e in visits:
            e.frontend_dist = dist

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        for e in visits:
            e.start()
        if auth.oidc is not None:
            # Else at the first login; a failure is a banner meanwhile
            oidc = auth.oidc
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, _quietly, oidc.discover)
        yield
        for e in visits:
            e.stop()
        if vite:
            await vite.aclose()

    app = FastAPI(title="pal", lifespan=lifespan)
    # The default visit's: what the unprefixed /api and /dcserver serve
    app.state.engine = engine
    app.state.visits = visits
    app.state.auth = auth
    if auth.mode != "none":
        app.add_middleware(web_auth.AuthMiddleware, manager=auth)

    app.include_router(web_auth.build_router(auth))
    app.include_router(api.build_visits_router(visits, auth))
    for e in visits:
        router = api.build_router(e)
        dc = (
            (
                dcserver.build_router(_config_of(e), e.db),
                dcserver.build_expeye_router(_config_of(e)),
            )
            if e.config.features.dcserver_api
            else None
        )
        if e is engine:
            # Unprefixed: as before visits, for scripts, ssx-live and tests
            app.include_router(router)
            if dc:
                app.include_router(dc[0], prefix="/dcserver")
                app.include_router(dc[1], prefix="/expeye")
        app.include_router(router, prefix=f"/{e.name}", include_in_schema=False)
        if dc:
            app.include_router(
                dc[0], prefix=f"/{e.name}/dcserver", include_in_schema=False
            )
            app.include_router(
                dc[1], prefix=f"/{e.name}/expeye", include_in_schema=False
            )

    def server_path(path: str) -> bool:
        """Whether `path` is the server's, not a page of the frontend's: also
        under a visit, or what would be one (so an unknown visit's API is a
        404, not the frontend's page)."""
        first, _, rest = path.partition("/")
        could_be_visit = NAME.fullmatch(first) is not None and first not in RESERVED
        return path.startswith(SERVER_PREFIXES) or (
            could_be_visit and rest.startswith(SERVER_PREFIXES)
        )

    def old_link(path: str, request: Request) -> RedirectResponse | None:
        """Pages had no visit in their URLs before: send them to the default
        visit's. / is the list of visits, even of one."""
        first = path.partition("/")[0]
        if first in PAGES:
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"/{visits.default}/{path}{query}")
        return None

    if vite:
        proxy = vite

        @app.api_route(
            "/{path:path}",
            methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            include_in_schema=False,
        )
        async def frontend_dev(path: str, request: Request):
            if server_path(path):
                raise HTTPException(404)
            if request.method in ("GET", "HEAD") and (
                redirect := old_link(path, request)
            ):
                return redirect
            return await proxy.http(request, path)

        # Vite's hot-reload channel
        @app.websocket("/{path:path}")
        async def frontend_dev_ws(websocket: WebSocket, path: str):
            await proxy.websocket(websocket, path)

        return app

    # The frontend: built files, and index.html for every client-side route.
    # Looked up per request, so a build while the server runs is picked up.
    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str, request: Request):
        if server_path(path):
            raise HTTPException(404)
        if redirect := old_link(path, request):
            return redirect
        index = dist / "index.html"
        if not index.is_file():
            return HTMLResponse(NOT_BUILT.format(dist=dist), status_code=503)
        if path:
            file = (dist / path).resolve()
            if file.is_relative_to(dist) and file.is_file():
                # Vite puts a content hash in asset names
                cache = (
                    "public, max-age=31536000, immutable"
                    if path.startswith("assets/")
                    else "no-cache"
                )
                return FileResponse(
                    file, headers={**FRONTEND_ISOLATION_HEADERS, "Cache-Control": cache}
                )
        return FileResponse(
            index, headers={**FRONTEND_ISOLATION_HEADERS, "Cache-Control": "no-cache"}
        )

    return app
