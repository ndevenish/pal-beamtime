# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

pal-beamtime tracks and processes serial crystallography runs at PAL-XFEL: it watches the raw data directory, decides when a run has fully arrived, waits for a person to confirm its metadata, then runs integrate → reduce → downstream jobs (HTCondor in production). README.md describes the behaviour in user terms; docs/plan.md holds the design rationale and docs/deploy.md the on-site procedure.

## Commands

```sh
git submodule update --init               # frontend/lib/diffrant (image viewer)
uv sync                                   # add --extra rabbitmq for live ssx-live updates
(cd frontend && npm ci && npm run build)  # web UI into src/pal/web/dist/ (gitignored)
uv run pytest                             # all tests (DIALS e2e test skips without env vars)
uv run pytest tests/test_scheduler.py::test_name   # single test
uv run ruff check src tests && uv run ruff format src tests
uv run mypy src tests
uv run ty check --error-on-warning src tests
pre-commit run --all-files                # ruff, mypy, ty, uv lock check, file hygiene

# Frontend (in frontend/)
npm run dev          # Vite on :5173; open `pal serve --dev` on :8000, which passes it through
npm run gen:api      # regenerate src/api/schema.d.ts after changing web/api.py
npm run lint && npm run typecheck && npm run format:check

# Try it locally with synthetic data and no job submission
uv run pal demo /tmp/paldemo
uv run pal -v serve -c /tmp/paldemo/pal.yaml --backend dry-run   # http://127.0.0.1:8000; --reload to restart on code changes, --dev to use `npm run dev` (implies --reload)

# End-to-end with real DIALS (~30 s)
PAL_TEST_DIALS_BIN=/path/to/dials/bin PAL_TEST_CUNIR=/path/to/dials_data/cunir_serial uv run pytest tests/test_dials_e2e.py
```

`ty` is pinned in `uv.lock` (pre-1.0, rules change between releases); upgrade it deliberately. TypeScript is held at 5.9 because openapi-typescript and typescript-eslint don't support newer yet. The frontend pre-commit hooks need `npm ci` in `frontend/` first.

## Architecture

Python code is in `src/pal/`, the web UI in `frontend/`. One process (`pal serve`, in `web/app.py`) runs FastAPI plus a background thread whose `step()` reloads the config if its mtime changed, runs `Watcher.scan()` and `Scheduler.tick()`, all under a shared `RLock`. `pal tick` does one such pass for cron use instead.

**State split.** SQLite (`db.py`) holds runs, annotations (sample/chip/tags), and jobs. The YAML config (`config.py`, pydantic models) holds only what people decide: samples, datasets, geometry/mask tables keyed by run ranges (`ranges.py`: `N`, `N-M`, `N-`), approaches, backend settings. A config that fails to load is ignored and the old one kept, with an error banner.

**Run lifecycle** (`watcher.py`): files matched by detector globs/regexes, each relative to the detector's own directory (`Config.detector_path`: its `raw_data`, else `visit.raw_data`; runs are joined across directories by number) → ready (size/mtime stable, plus h5 last-frame check for Rayonix; `role: track` files never block) → pending → confirmed by a person (`pal confirm` or the Pending page). Nothing runs with unresolved metadata. Annotating an open range (`156-`) also sets an auto-annotation (`auto_annotate.py`, table `auto_annotations`, one active; another open range is layered onto it by `combine`): `step()`, after each scan, applies it to runs first seen since, from that run on, and ends it once nothing has arrived for the latest + median gap between bursts of arrivals. Elsewhere an open range in a Runs field means the runs seen from there on (`ranges.expand`). A run can be marked not for processing with a reason (`runs.mark`, one of the config's `run_marks`, e.g. bad, non-diffracting; logged in `annotation_log`): `set_mark` keeps `runs.bad` set whenever there is a mark, and `bad` is what processing checks. The built-in mark `frozen` (`config.FROZEN`, always in `Config.marks`) is the exception for datasets: a frozen run with a done integrate stays a member, with its newest done integrate (`pipeline.frozen_integrate`) whatever its hash, so old chips go into reduces without being reprocessed.

**Pipeline** (`pipeline.py`): stages are the optional `characterise` (target `run:N`, advisory: screens every run with `quicken screen` by default, and suggests a sample for unassigned runs, never stale; a `software.quicken` under `target/<something>` is copied to `proc/.pal-bin/` once per build by `binaries.Pinner` at submission and the job runs the copy; `jobs.screen_stats` reads quicken's `hits.txt`/`screen.json`/`cells.json`, checking the cells schema version), `integrate` (target `run:N`), `reduce` (per dataset) and `downstream` (per reduce product). `plan_*` functions build a `Plan` (approach, resolved params, rendered context) and raise `Unresolvable` when metadata is missing. Each plan's input hash covers the approach fingerprint, resolved params, input file identities and upstream job ids. A target is *current* if a done job has the current hash, otherwise *stale*. Outputs go to `proc/<stage>/<approach>/<target>-<hash>/` and are never overwritten.

**Approaches** (`approaches.py` + config): a named Jinja template for a bash script plus params. Config approaches `extend` a built-in one and override `params`. Any change to an approach changes its fingerprint, which makes its results stale.

**Scheduler** (`scheduler.py`): `tick()` = `poll()` finished jobs (exit code file in the workdir first, then backend poll) → `prepare_nexus()` (server only) → `auto_create()` → `submit_queued()` (limited by `backend.max_in_flight`; jobs of a stage whose cluster is `frontend`, so far only characterise via `characterise.cluster`, go to `Scheduler.frontend` instead, limited by `frontend.max_in_flight`, and are routed later by the job's recorded `backend` name). Characterise (if enabled) runs once on each ready run; whether it makes a cell decision (only with `characterise.samples`) is fixed when the job is made (`inputs.cells`, from whether the run had a sample), and `submit_queued` re-plans with it, so a sample assigned meanwhile changes nothing (the cell result is ignored while a run has a sample). Integrate runs automatically once on confirmation; reduce runs automatically when every confirmed member run has a current integrate; downstream runs on each current product. Anything made stale by a change waits for a person (Stale page or `pal reprocess STAGE --yes`).

**Jobs** (`jobs.py`): renders scripts (the approach and software setup go in `job.sh`; `run.sh`, which every backend runs, is a wrapper that writes `.started`, pipes `job.sh` through awk to prefix every output line with `LINE_TIME_FORMAT` (the log page uses these times), and writes `job.sh`'s exit code to `.exit_code` once all output is in), prepares workdirs, and has `DryRunBackend` / `LocalBackend` / `CondorBackend` behind a `Backend` protocol, plus `DetachedBackend` (name `frontend`), which runs frontend jobs here in their own session with backend id `host:pid:start` (checked against `/proc`), so they survive restarts and `pal tick`; `collect_results` parses outputs (merge stats, dimple logs). Condor and frontend jobs survive server restarts; local ones are marked failed.

**Code that runs inside jobs, not in pal's environment:**
- `jobtools/*.py` (`ssx_results.py`, `characterise.py`) are copied into every job workdir and run with `dials.python`. Only the standard library and `dials`/`dxtbx`/`cctbx` may be imported.
- `rayonix2nxs.py` converts Rayonix h5 to NeXus. The server makes each run's .nxs (`nexus.py`: under `pal serve`, in a background thread as soon as the run is ready (`Scheduler.prepare_nexus`), and before the scheduler submits a job that reads it, which waits queued meanwhile; inline for the viewer, `pal nexus` and `pal tick`), once, with the best geometry known then (`pipeline.NexusTarget`: refined `geometry` distance + beam centre via `geometry.py`, else `nexus.distance`, else the h5's). Job scripts never make it: a job whose .nxs can't be made fails before submission. Jobs apply refined geometry/distance at import regardless, so results don't depend on what the .nxs was made with.

**Config editing from the UI** (`config_edit.py`, `web/api.py`): the YAML file stays the source of truth. Each edit is a function on the ruamel round-trip document (comments preserved), previewed with a diff and its effect (what goes stale, which runs it blocks), and refused on save if the file changed since the preview. Over the API each edit is a `.../preview` endpoint returning the new text, diff, impact and base hash, then a shared `/api/config/commit` (409 if the file changed). Saves are atomic, back up to `.pal-config-history/`, and optionally git-commit. Samples/approaches in use can't be renamed or deleted; space group/unit cell consistency is checked with gemmi (`crystal.py`).

**Image viewer**: `images.py` reads single frames from a run's raw Rayonix h5; geometry comes from the refined `geometry` .expt (parsed as JSON, single panel), else `nexus.distance` for the distance and the run's .nxs (made with `nexus.ensure` if missing), else the h5's values (`PALRayonixRun.pixel_size`/`stored_beam_centre`); `/api/runs/{run}/images[/{frame}[/metadata]]` serves them in diffrant's format (raw LE u16, gzip level 1; frames from 1). Pixels the run's assigned `mask` excludes are served as 65535 (`images.MASKED`, above `TRUSTED_MAX`), so diffrant shows them as masked; the .mask pickle is read without cctbx by an unpickler that allows only `flex.bool`/`flex.grid` stand-ins. `/api/runs/{run}/images/indexed` lists the frames the run's newest done integrate indexed, read from its `batch_*/indexed.expt` as JSON (the experiment's scan image range, else its imageset's single index, as `ssx_results.py` maps them); the viewer passes them to `SeriesViewer`'s `markedFrames` for previous/next-indexed buttons. The frontend's `ImageViewer` page wraps diffrant's `SeriesViewer`, outside the Layout so it fills the window. diffrant is the git submodule `frontend/lib/diffrant`, a `file:` dependency in `package.json` (so npm installs its dependencies); Vite (alias) and tsc (`paths`) resolve `diffrant` to its `src/diffrant/index.ts`, as ssx-live does, so its `dist/` is never used and its components import their own CSS. eslint and prettier skip `lib/`. To pick up or make diffrant changes, commit in the submodule and commit the new gitlink here.

**Optional ssx-live integration**, which processing never depends on: `dcserver.py` is a DCServer/Expeye-compatible API whose field names must match the DCServer wire format exactly (ssx-live has contract tests against `pal fixtures` output); `publish.py` sends RabbitMQ notifications in zocalo format; integrate jobs can write `pia.json`/`index.json` results files.

**Web UI**: `web/api.py` is the JSON API under `/api`; every response is a pydantic model so the OpenAPI schema is complete (`json_schema_serialization_defaults_required` makes defaulted response fields required). `python -m pal.web.openapi` prints it; `frontend/src/api/schema.d.ts` is generated from it with openapi-typescript and checked in (a pre-commit hook regenerates it). The frontend (`frontend/`: Vite, React, TypeScript, MUI, TanStack Query, React Router, openapi-fetch; the runs and jobs tables are `components/DataTable.tsx`, since the free MUI DataGrid caps pages at 100 rows) builds into `src/pal/web/dist/`; `app.py` serves those files and `index.html` for any other non-API path, or a "not built" page if the build is missing. Live updates: the layout polls `/api/version` every 2 s and invalidates the page's queries when it changes (Stale keeps its own 15 s interval; editors opt out with `meta: { live: false }`). The version combines the server start time, `db.version()`, which `db.bump()` increments on every write that changes a row (no-op writes must not bump it: use `Database._set`), the config file mtime and the error banners. `/api/version` also returns `build`, the id the Vite build stamps into `index.html` (`<meta name="pal-build">`); a page loaded from a different build shows a Reload banner. Polling endpoints are filtered out of uvicorn's access log (`QuietPolling` in `app.py`). `pal serve --dev` (`web/devproxy.py`) forwards every non-server path to the Vite dev server (`--vite-url`, default :5173) and relays its hot-reload WebSocket, so pal is the one address in development too. Handlers record `who` from the request body (the name field in the header, kept in localStorage).

## Tests

`tests/conftest.py` has a `ConfigFactory` that writes a base config to a tmp dir and creates synthetic Rayonix h5 runs (`synthetic.py`). Web tests go through `/api` with FastAPI's `TestClient` (`tests/test_api.py`); there are no frontend tests yet. Most tests use the `dry-run` backend and fake job completion by writing the exit-code file (`jobs.EXIT_FILE`). The `dials` marker marks tests that need a real DIALS install.

## Known gaps

`rayonix2nxs` and the h5 content check were written against synthetic files that mimic the 2024 layout and haven't been checked on real data. `ssx_results.py`'s still→frame mapping is verified on CBF, not yet on Rayonix `.nxs`.
