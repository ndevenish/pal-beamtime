# Plan: React frontend

2026-11-25 · Status: done 2026-11-26 (see "Outcome" at the end)

## Why

The web UI is currently Jinja templates plus htmx; the only custom JS is the
"who" name helper in `base.html`. Planned interactive features (live board,
sortable/filterable run tables, plots, richer editing) are easier in React,
and React is what the maintainer uses on other projects. The aim is to move
to React + MUI gradually, without changing how processing works and without
making deployment harder.

## Constraints

- The server stays the source of truth. Watcher, scheduler, config editing
  (preview diff, stale effects, refuse-if-changed) remain in Python; the
  frontend displays and submits.
- Deployment is currently `git clone` + `uv sync` on the analysis network
  (see `deploy.md`). Whatever we choose must keep a working route when Node
  is not available on that machine.
- The capture network has no egress; the analysis network can reach the
  internet. `pal` runs on the analysis side.
- Nothing in jobs changes: `ssx_results.py` and `rayonix2nxs` are untouched.

## Step 0: confirm Node on the remote machines

Check on the machine that runs `pal serve` (and any machine we'd build on):

```sh
node --version     # want >= 20 LTS
npm --version
uname -m; cat /etc/os-release | head -3; ldd --version | head -1
```

If Node is missing, in order of preference:

1. **Official binary tarball in user space** (no root): download
   `node-v22.x-linux-x64.tar.xz` from nodejs.org, unpack under
   `/pal/data/orville/SOFTWARE/`, add `bin/` to `PATH`. Needs glibc >= 2.28
   (RHEL/Rocky 8+); older systems need the "unofficial-builds" glibc-217
   tarball.
2. **conda**: `conda install -c conda-forge nodejs` into an existing env
   (the DIALS env works).
3. **No Node on site at all**: build on a laptop/CI and ship only the built
   files (see "Shipping the build"). The site then needs nothing new.

Also check whether the npm registry is reachable from the analysis network
(`npm view react version`). If Node is present but npm can't reach the
registry, option 3 still applies.

The outcome of step 0 picks the shipping option below; the rest of the plan
doesn't depend on it.

## Shipping the build

The frontend builds to static files (`frontend/dist/`) that FastAPI serves.
Python never needs Node at runtime.

| Option | How | Needs Node on site |
|---|---|---|
| A. Build on site | `cd frontend && npm ci && npm run build` after `git pull` | Yes |
| B. Built files in a release | CI builds `dist/` and attaches it to a tagged release / tarball; deploy unpacks it into `src/pal/web/dist/` | No |
| C. Built wheel | hatch build hook runs the frontend build; deploy installs the wheel | No |

Recommendation: **A** if step 0 finds Node and npm access, otherwise **B**.
In both cases `pal serve` should start without a build and show a clear
message (and keep serving the Jinja UI) when `dist/` is missing.

## Architecture

- `frontend/`: Vite + React + TypeScript + MUI. TanStack Query for data
  fetching (polling, cache invalidation after writes), React Router for pages,
  MUI DataGrid for run/job tables.
- `/api/...`: JSON endpoints in FastAPI, alongside the existing HTML routes,
  returning pydantic models. Same `RLock` and DB/scheduler calls as the HTML
  routes; the HTML handlers' logic moves into shared functions both use.
- Types: generate TypeScript from FastAPI's OpenAPI schema with
  `openapi-typescript`, checked in, with a check in pre-commit/CI that it is
  up to date.
- Serving: built app mounted at `/app/` with a fallback to `index.html` for
  client-side routes. Jinja pages stay at their current URLs until ported.
- Dev: `npm run dev` (Vite) proxies `/api` to `pal serve` on `:8000`.
  Use `pal demo` + `--backend dry-run` as the dev data source.
- Live updates: polling (`refetchInterval`, a few seconds) first; SSE later if
  needed. Fine for a handful of users.
- The "who" name: keep in localStorage, sent with every write as now.

## Steps

1. **Step 0** above; record results in `deploy.md`.
2. **API layer**: `/api/runs`, `/api/runs/{n}`, `/api/jobs`, `/api/pending`,
   `/api/stale`, `/api/datasets`, plus write endpoints (confirm, annotate,
   reprocess). Tests with FastAPI's `TestClient` alongside the existing ones.
3. **Scaffold** `frontend/`: Vite, MUI theme, router, query client, generated
   API types, eslint/prettier/tsc in pre-commit (and `frontend/` excluded from
   Python hooks). FastAPI serves `dist/` at `/app/`.
4. **First page end to end**: board/runs with live polling and DataGrid.
   Review the pattern before porting the rest.
5. **Port** pending (inline confirm), run detail, jobs, stale, datasets.
6. **Port config editor** last: samples, datasets, geometry/mask ranges,
   approaches, raw YAML, history. The server keeps building the preview
   (diff, stale effects, blocked runs) and the save token; React shows it and
   posts the confirmation.
7. **Switch over**: `/` serves the React app; remove Jinja templates, htmx and
   the HTML routes; update README, CLAUDE.md and `deploy.md`.

Each step is shippable on its own; the Jinja UI keeps working until step 7.

## Open questions

- Step 0 results: Node version/availability, npm registry access, glibc.
- Is CI available for option B (GitHub Actions on this repo)?
- Is the `dcserver.py` API affected? No: it stays as is for ssx-live; the new
  `/api` is separate.

## Outcome (2026-11-26)

- Step 0: Node and npm registry access are available on the analysis
  machine, so the build happens on site (option A). Recorded in `deploy.md`.
- Steps 2-7 were done together on one branch: the Jinja templates, htmx,
  `config_pages.py` and the HTML routes are gone, and `/` serves the React app.
  With no build present, `pal serve` shows a page saying how to build it
  instead of falling back to Jinja.
- The build goes to `src/pal/web/dist/` (gitignored) rather than
  `frontend/dist/`, so a wheel could include it later (option C).
- Plain MUI tables for the short lists (pending, stale, config). Runs and jobs
  began on DataGrid, but the MIT DataGrid caps pages at 100 rows, so they now
  use our own sortable `DataTable` (runs unpaginated, jobs 300 a page).
- Config edits open the server's preview (impact + diff) in a dialog; the
  form keeps what was typed when the server refuses it.
- `openapi-fetch` gives typed requests from the generated `paths` type.
  TypeScript is held at 5.9 for openapi-typescript and typescript-eslint.
- Live updates: pages poll `/api/version` every 2 s (a database change
  counter plus the config file's mtime) and refetch only when it moves, so
  an idle page makes one tiny request per poll. SSE wasn't needed.
- Not done: frontend tests, code splitting (one
  ~1.2 MB / 350 kB gzipped bundle, fine on the local network).
