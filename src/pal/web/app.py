"""The ops web UI, the background loop, and the optional DCServer-compatible API."""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import dcserver
from ..config import Config, load_config
from ..config_edit import ConfigEditor
from ..db import ACTIVE_STATES, Database
from ..jobs import Backend, log_tail
from ..pipeline import (
    Unresolvable,
    all_targets,
    dataset_status,
    dataset_target,
    plan_characterise,
    plan_integrate,
    plan_reduce,
    product_target,
    suggest_sample,
    target_state,
)
from ..publish import Publisher
from ..ranges import expand_closed
from ..scheduler import Scheduler
from ..watcher import Watcher
from . import config_pages

logger = logging.getLogger(__name__)
HERE = Path(__file__).parent


def _fmt_time(value: float | None) -> str:
    if not value:
        return ""
    return time.strftime("%m-%d %H:%M:%S", time.localtime(value))


def _ago(value: float | None) -> str:
    if not value:
        return ""
    seconds = int(time.time() - value)
    if seconds < 90:
        return f"{seconds}s ago"
    if seconds < 5400:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


class Engine:
    """Owns the config, database and background loop."""

    def __init__(
        self, config_path: Path, backend: Backend | None = None, background: bool = True
    ):
        self.config_path = Path(config_path)
        self.config: Config = load_config(self.config_path)
        self.config_mtime = self.config_path.stat().st_mtime
        self.config_error: str | None = None
        self.db = Database(self.config.db_path())
        self.editor = ConfigEditor(
            self.config_path, self.db, self.config.server.config_git_commit
        )
        self.publisher = Publisher(self.config, self.db)
        self.scheduler = Scheduler(
            self.config, self.db, backend, listeners=[self.publisher]
        )
        self.watcher = Watcher(self.config, self.db)
        self.background = background
        self.last_scan: float | None = None
        self.last_tick: float | None = None
        self.loop_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._stale_cache: tuple[float, dict[str, list]] | None = None

    # Config reloading: a broken edit keeps the old config and shows an error

    def maybe_reload(self, force: bool = False) -> None:
        try:
            mtime = self.config_path.stat().st_mtime
        except FileNotFoundError:
            self.config_error = f"Config file {self.config_path} is missing"
            return
        if mtime == self.config_mtime and not force:
            return
        self.config_mtime = mtime
        try:
            config = load_config(self.config_path)
        except Exception as e:  # noqa: BLE001
            self.config_error = f"Config not reloaded: {e}"
            logger.error(self.config_error)
            return
        with self._lock:
            self.config = config
            self.config_error = None
            self.scheduler.config = config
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
                self.last_scan is None
                or now - self.last_scan >= self.config.server.scan_interval
            ):
                before = {r["run"] for r in self.db.runs() if r["ready_at"]}
                self.watcher.scan()
                self.last_scan = now
                for row in self.db.runs():
                    if row["ready_at"] and row["run"] not in before:
                        self.publisher.run_ready(row["run"])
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
                target=self._loop, name="pal-loop", daemon=True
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
        for stage, targets in all_targets(self.config, self.db).items():
            out[stage] = [
                s
                for s in (target_state(self.config, self.db, stage, t) for t in targets)
                if s.status == "stale"
            ]
        self._stale_cache = (now, out)
        return out

    def invalidate(self) -> None:
        self._stale_cache = None


def create_app(
    config_path: Path, backend: Backend | None = None, background: bool = True
) -> FastAPI:
    engine = Engine(config_path, backend, background)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.start()
        yield
        engine.stop()

    app = FastAPI(title="pal", lifespan=lifespan)
    app.state.engine = engine
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["t"] = _fmt_time
    templates.env.filters["ago"] = _ago

    if engine.config.features.dcserver_api:
        app.include_router(
            dcserver.build_router(lambda: engine.config, engine.db), prefix="/dcserver"
        )
        app.include_router(
            dcserver.build_expeye_router(lambda: engine.config), prefix="/expeye"
        )

    def render(request: Request, name: str, **context: Any) -> HTMLResponse:
        cfg = engine.config
        return templates.TemplateResponse(
            request,
            name,
            {
                "cfg": cfg,
                "engine": engine,
                "banner": [m for m in (engine.config_error, engine.loop_error) if m],
                **context,
            },
        )

    def who(request: Request, form_who: str | None = None) -> str:
        return form_who or request.headers.get("x-user") or "ui"

    def back(request: Request, default: str = "/") -> RedirectResponse:
        return RedirectResponse(
            request.headers.get("referer") or default, status_code=303
        )

    # Board

    def run_rows() -> list[dict]:
        latest = engine.db.latest_jobs("integrate")
        file_counts: dict[int, dict[str, int]] = {}
        for f in engine.db.files():
            file_counts.setdefault(f["run"], {}).setdefault(f["detector"], 0)
            file_counts[f["run"]][f["detector"]] += 1
        rows = []
        for row in reversed(engine.db.runs()):
            job = latest.get(f"run:{row['run']}")
            rows.append(
                {**row, "job": job, "detectors": file_counts.get(row["run"], {})}
            )
        return rows

    @app.get("/", response_class=HTMLResponse)
    def board(request: Request):
        return render(request, "board.html", rows=run_rows())

    @app.get("/partials/runs", response_class=HTMLResponse)
    def runs_partial(request: Request):
        return render(request, "_runs.html", rows=run_rows())

    @app.post("/annotate")
    def annotate(
        request: Request,
        runs: str = Form(...),
        sample: str = Form(""),
        chip: str = Form(""),
        condition: str = Form(""),
        tags: str = Form(""),
        notes: str = Form(""),
        clear: str = Form(""),
        who_: str = Form("", alias="who"),
    ):
        try:
            run_list = expand_closed(runs)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        changes: dict[str, Any] = {}
        for field, value in (
            ("sample", sample),
            ("chip", chip),
            ("condition", condition),
            ("notes", notes),
        ):
            if value.strip():
                changes[field] = value.strip()
        if tags.strip():
            changes["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
        for field in clear.split(","):
            if field.strip():
                changes[field.strip()] = [] if field.strip() == "tags" else None
        if changes.get("sample") and changes["sample"] not in engine.config.samples:
            raise HTTPException(400, f"Unknown sample {changes['sample']!r}")
        engine.db.annotate(run_list, changes, who=who(request, who_))
        engine.invalidate()
        return back(request)

    # Pending confirmation

    def pending_items() -> list[dict]:
        characterised = engine.db.latest_jobs("characterise")
        items = []
        for row in engine.db.runs():
            if row["ready_at"] is None or row["confirmed_at"] is not None or row["bad"]:
                continue
            char_job = characterised.get(f"run:{row['run']}")
            item: dict[str, Any] = {
                "row": row,
                "char_job": char_job,
                "suggestion": (
                    suggest_sample(engine.config, char_job["stats"])
                    if char_job and char_job["state"] == "done"
                    else None
                ),
            }
            try:
                plan = plan_integrate(engine.config, engine.db, row["run"])
                items.append({**item, "plan": plan, "problems": []})
            except Unresolvable as e:
                items.append({**item, "plan": None, "problems": e.problems})
        return items

    @app.get("/pending", response_class=HTMLResponse)
    def pending(request: Request):
        items = pending_items()
        arriving = [r for r in engine.db.runs() if r["ready_at"] is None]
        return render(
            request,
            "pending.html",
            items=items,
            arriving=arriving,
            n_suggested=sum(
                1
                for i in items
                if not i["row"].get("sample")
                and i["suggestion"]
                and i["suggestion"].sample
            ),
        )

    @app.post("/pending/apply-suggestions")
    def apply_suggestions(request: Request, who_: str = Form("", alias="who")):
        """Set the suggested sample on every pending run that has none yet."""
        by_sample: dict[str, list[int]] = {}
        for item in pending_items():
            suggestion = item["suggestion"]
            if not item["row"].get("sample") and suggestion and suggestion.sample:
                by_sample.setdefault(suggestion.sample, []).append(item["row"]["run"])
        for sample, runs in by_sample.items():
            engine.db.annotate(runs, {"sample": sample}, who=who(request, who_))
        engine.invalidate()
        return back(request, "/pending")

    @app.post("/confirm")
    async def confirm(request: Request):
        form = await request.form()
        runs = [int(str(r)) for r in form.getlist("run")]
        if form.get("range"):
            runs.extend(expand_closed(str(form["range"])))
        ok = []
        for run in runs:
            try:
                plan_integrate(engine.config, engine.db, run)
                ok.append(run)
            except Unresolvable:
                continue  # never confirm a run with missing metadata
        engine.db.confirm(ok, who(request, str(form.get("who") or "")))
        return back(request, "/pending")

    @app.post("/unconfirm")
    def unconfirm(request: Request, runs: str = Form(...)):
        engine.db.unconfirm(expand_closed(runs))
        return back(request)

    @app.post("/bad")
    def mark_bad(request: Request, runs: str = Form(...), bad: str = Form("1")):
        engine.db.set_bad(expand_closed(runs), bad == "1")
        engine.invalidate()
        return back(request)

    # Run detail

    @app.get("/runs/{run}", response_class=HTMLResponse)
    def run_detail(request: Request, run: int):
        row = engine.db.run(run)
        if row is None:
            raise HTTPException(404, f"Run {run} not seen")
        state = target_state(engine.config, engine.db, "integrate", f"run:{run}")
        try:
            plan = plan_integrate(engine.config, engine.db, run)
            problems: list[str] = []
        except Unresolvable as e:
            plan, problems = None, e.problems
        char_jobs = engine.db.jobs(stage="characterise", target=f"run:{run}")
        latest_char = char_jobs[0] if char_jobs else None
        try:
            plan_characterise(engine.config, engine.db, run)
            can_characterise = True
        except Unresolvable:
            can_characterise = False
        return render(
            request,
            "run.html",
            row=row,
            files=engine.db.files(run),
            jobs=engine.db.jobs(stage="integrate", target=f"run:{run}"),
            char_jobs=char_jobs,
            suggestion=(
                suggest_sample(engine.config, latest_char["stats"])
                if latest_char and latest_char["state"] == "done"
                else None
            ),
            can_characterise=can_characterise,
            log=engine.db.annotation_log(run),
            plan=plan,
            problems=problems,
            state=state,
        )

    # Datasets

    @app.get("/datasets", response_class=HTMLResponse)
    def datasets(request: Request):
        out = []
        for name in engine.config.datasets:
            status = dataset_status(engine.config, engine.db, name)
            reduce_state = target_state(
                engine.config, engine.db, "reduce", dataset_target(name)
            )
            products = []
            reduce_jobs = engine.db.jobs(stage="reduce", target=dataset_target(name))
            done = next((j for j in reduce_jobs if j["state"] == "done"), None)
            if done:
                for p in engine.db.products(done["id"]):
                    ds = target_state(
                        engine.config,
                        engine.db,
                        "downstream",
                        product_target(name, p["label"]),
                    )
                    products.append({"product": p, "downstream": ds})
            out.append(
                {
                    "name": name,
                    "status": status,
                    "reduce": reduce_state,
                    "reduce_jobs": reduce_jobs[:5],
                    "latest_done": done,
                    "products": products,
                }
            )
        return render(request, "datasets.html", datasets=out)

    @app.post("/datasets/{name}/reduce")
    def reduce_now(request: Request, name: str, who_: str = Form("", alias="who")):
        try:
            plan_reduce(engine.config, engine.db, name)
        except Unresolvable as e:
            raise HTTPException(400, f"Cannot reduce {name}: {e}") from e
        engine.scheduler.reduce_now(name, who(request, who_))
        return back(request, "/datasets")

    # Staleness and reprocessing

    @app.get("/stale", response_class=HTMLResponse)
    def stale(request: Request):
        return render(request, "stale.html", stale=engine.stale(max_age=0))

    @app.post("/reprocess")
    async def reprocess(request: Request):
        form = await request.form()
        stage = str(form["stage"])
        targets = [str(t) for t in form.getlist("target")] or None
        outcome = engine.scheduler.reprocess_stale(
            stage, who(request, str(form.get("who") or "")), targets
        )
        engine.invalidate()
        return render(request, "outcome.html", outcome=outcome, stage=stage)

    @app.post("/resubmit")
    async def resubmit(request: Request):
        form = await request.form()
        stage = str(form["stage"])
        targets = [str(t) for t in form.getlist("target")]
        outcome = engine.scheduler.request(
            stage, targets, who(request, str(form.get("who") or ""))
        )
        return render(request, "outcome.html", outcome=outcome, stage=stage)

    # Jobs

    @app.get("/jobs", response_class=HTMLResponse)
    def jobs(request: Request, state: str | None = None, stage: str | None = None):
        states = tuple(state.split(",")) if state else None
        return render(
            request,
            "jobs.html",
            jobs=engine.db.jobs(states=states, stage=stage, limit=500),
            active=ACTIVE_STATES,
            filter_state=state,
            filter_stage=stage,
        )

    @app.get("/jobs/{job_id}/log", response_class=PlainTextResponse)
    def job_log(job_id: int, lines: int = 400):
        job = engine.db.job(job_id)
        if job is None:
            raise HTTPException(404)
        return log_tail(job, lines)

    @app.post("/jobs/{job_id}/cancel")
    def cancel(request: Request, job_id: int):
        engine.scheduler.cancel(job_id)
        return back(request, "/jobs")

    # Config: overview here, editing in config_pages

    @app.get("/config", response_class=HTMLResponse)
    def config_page(request: Request):
        return render(
            request,
            "config.html",
            warnings=engine.config.file_warnings(),
            edits=engine.db.config_edits(limit=10),
        )

    config_pages.register(app, engine, render, who)

    @app.get("/api/status")
    def api_status() -> dict:
        runs = engine.db.runs()
        return {
            "visit": engine.config.visit.name,
            "runs": len(runs),
            "ready": sum(1 for r in runs if r["ready_at"]),
            "confirmed": sum(1 for r in runs if r["confirmed_at"]),
            "active_jobs": engine.db.count_active(),
            "last_scan": engine.last_scan,
            "last_tick": engine.last_tick,
            "config_error": engine.config_error,
            "loop_error": engine.loop_error,
        }

    return app
