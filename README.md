# pal-beamtime

Run tracking and processing for serial crystallography at PAL-XFEL. One
process (`pal serve`) watches the raw data directory, decides when each run has
fully arrived, waits for a person to confirm its metadata, then integrates,
reduces and runs downstream tools on HTCondor. Its web UI shows the state of
every run; optionally it also feeds [ssx-live](../ssx-live).

## Quick start

```sh
git submodule update --init               # diffrant, the image viewer (frontend/lib/diffrant)
uv sync                                   # add --extra rabbitmq for ssx-live live updates
(cd frontend && npm ci && npm run build)  # the web UI; needs Node 20+
uv run pal demo /tmp/paldemo              # synthetic visit + config
uv run pal -v serve -c /tmp/paldemo/pal.yaml --backend dry-run
# open http://127.0.0.1:8000
```

The web UI is a React app in `frontend/`, built into `src/pal/web/dist/` and
served by `pal serve`. Without a build, `pal serve` still runs (and the CLI and
`/api` work) but the page says how to build it.

To work on the UI, run both halves with reloading:

```sh
uv run pal -v serve --dev -c /tmp/paldemo/pal.yaml --backend dry-run            # http://127.0.0.1:8000
cd frontend && npm run dev                                                       # Vite on :5173, behind pal
```

With `--dev`, `pal serve` passes the pages through from Vite instead of serving
the build, so you use the same address as in production, and Vite updates the
page as you edit `frontend/src/` (its hot-reload WebSocket is relayed too). When the Python side restarts, open pages refetch their data. After
changing `src/pal/web/api.py`, run `npm run gen:api` to update the TypeScript
types.

For a real beamtime, start from `uv run pal example-config > pal.yaml`, edit
it, and check it with `uv run pal check -c pal.yaml`. See
[docs/deploy.md](docs/deploy.md).

## How it works

```
raw_data (rsync) ─► watcher ─► run ready ─► pending (needs a person) ─► confirmed
                                                                          │
               integrate (per run) ◄──────────────────────────────────────┘
                    │  every member run current
                    ▼
               reduce (per dataset) ─► products (all, odd, even, ...) ─► downstream (dimple)
```

- **Detectors.** Each detector has a glob and a `run_regex` relative to its
  data directory: `visit.raw_data` unless it sets its own `raw_data` (at PAL,
  Rayonix in `raw_data` and JUNGFRAU in `raw_data_jf`). Files with the same run
  number belong to the same run, whichever directory they are in.
- **Readiness.** A file is ready once its size and mtime have been unchanged
  for `stable_seconds`. Rayonix h5 files must then have an HDF5 superblock
  saying the writer closed them, with an end-of-file address equal to the
  file's size (this catches a copy rsync took mid-run), and their last frame
  must read back (opened without HDF5 file locking); if `expected_frames_path`
  is set, the frame count must match. Jungfrau h5 files (`kind: jungfrau`)
  get the same superblock and last-frame check, and must have their run's
  Rayonix frame count give or take `jungfrau_frame_tolerance` (2); with no
  Rayonix file, or one not ready after `lone_stable_seconds`, their own check
  is enough. Other files, or any with `content_check: false`, also need a
  later run to exist or to have been quiet for `lone_stable_seconds`. A run is ready when all its `role: process` files
  are; `role: track` files (e.g. JUNGFRAU) are recorded but never block.
- **Confirmation.** Nothing runs with missing metadata. Ready runs appear on
  the Pending page with their resolved parameters; a run whose sample,
  geometry or mask can't be resolved cannot be confirmed.
- **Characterise (optional).** With `characterise.enabled`, each ready run
  is characterised once. The built-in approach `quicken-v1` runs
  `quicken screen` (`software.quicken`, from ../quickening; one under a
  `target/<something>` build directory is copied once per build and jobs run
  the copy, so it can be rebuilt meanwhile) on every frame:
  its hits (frames passing the approach's `select`, by default
  `n_spots >= 30`) give the run's hit rate, and its per-frame table stays in
  the job's directory. A run that has no sample when its job is made also
  gets a cell decision between the candidate samples
  (`characterise.samples`; unset means no cell decision, as quicken decides
  between a few cells only). A sample assigned while the job waits doesn't
  change it; its cell result is just not shown while the run has a sample.
  The Pending page then suggests the sample quicken found decisive, or says
  it wasn't decisive (with the top two), or that none fit. The older DIALS
  approach `default-v1` (a subset of `max_images` images indexed against each
  candidate and without a cell; possibly mixed when two candidates both index
  well) can still be chosen as `approaches.characterise.current`.
  A suggestion only fills in the sample (one click, or "use the suggested
  sample" for all); a person still confirms. Characterise results are advice,
  so they are never stale and never block anything. At most
  `characterise.max_in_flight` (default no limit) run at once in all, and at most
  `characterise.max_per_group` (default 2) from one group of runs, a folded
  block on the Runs page (`null` for no limit); the rest wait queued. Groups
  follow annotations, so runs given a chip after their jobs started can leave
  one group over its limit until those finish. These two limits are for the
  backend only.
  With `characterise.cluster: frontend`, characterise jobs run on the
  server's own machine instead of the backend: oldest first (a rerun waits
  behind every run's first characterisation, so it never holds up new
  data), at most
  `frontend.max_in_flight` (default 1) at once, each with `frontend.nproc`
  threads (default 8), and not counted in `backend.max_in_flight`. pal starts
  them as detached processes and records `host:pid:start` as the job's
  backend id, so they keep running through a server restart, `pal tick` can
  start them too, and any pal process on that host follows them.
- **XES (Jungfrau).** With `xes.enabled`, the files of detectors of
  `kind: jungfrau` go through xes, the von Hamos spectra tool (README in its
  own repository). Stage `xes` runs `xes process` on each run's Jungfrau file
  as soon as that file is stable, without waiting for confirmation (it needs
  no annotation), unless the run is marked: a run marked non-diffracting
  (`xes.process_marks`) still gets spectra and counts in its datasets' XES
  reduces, confirmed or not; xes also saves the run's
  detector sum (`spectra/run_<label>_sum.h5`, a few MB). Stage `xes_reduce`
  runs `xes process --combine` on those sums for each dataset's confirmed
  runs that have Jungfrau data, once all of them have current spectra, and
  again as runs join: the same result as rereading the raw frames, without
  the tens of GB. A run whose spectra were made by an xes from before it
  saved sums holds the dataset back until xes is rerun for it (Rerun XES on
  the run page, or Rerun → XES on the Runs page for a range). The calibrated `xes.toml` comes from `xes.calibration`, a run-range
  table like `geometry`; a calibration file that changes makes its runs'
  spectra stale. For a dataset spanning several calibrations, XES reduce
  automatically runs `xes process --combine` within each calibration, then
  adds the spectra for each emission line on a common energy grid. It sums
  photons using the coarsest input bin width and shows each calibration group's
  contribution on the dataset card and in the results plot. Set
  `xes.merge_calibrations: false` to require separate datasets. Mixed
  calibration reductions use the built-in XES script (including approaches
  extending it with custom parameters). The worker uses pal's own Python
  for the final merge unless `software.pal_python` specifies a different
  Python (3.11 or later). `xes.program` is the binary; one under a cargo `target/` directory is
  copied once per build, like quicken. Its version number (`xes --version`,
  e.g. `0.1.1` of `xes 0.1.1 (c109080 2026-11-28)`) is part of every XES
  result's inputs: bump it in xes's `Cargo.toml` when outputs or results
  change, and older results show as stale ("xes version changed") for the
  Stale page to reprocess; rebuilding without a bump changes nothing. The run page, the dataset card and the
  job page plot the spectra (Kα and Kβ, energy below and wavelength above,
  reference lines marked; drag to zoom, double-click to reset, "Each crystal"
  overlays each analyser crystal, scaled). A reduce made with
  `xes process --align-runs` (each run's image moved to a common y offset
  before adding, for a sample that wanders between runs; give it with the
  xes_reduce approach's `extra_args`) also shows *Per-run alignment*: each
  run's own y offset and its signal per 1000 frames, against when the run was
  taken, with the combined offset dashed. Jobs from an xes that keeps a
  per-frame record also show *Intensity per frame*: each frame's energy in the
  crystal areas (log scale, runs in order; long records binned, with each bin's
  median and brightest frame). A frame where the beam hit something iron-rich
  stands far above the rest. The frames brightest against their run's median are
  listed under it, and clicking one zooms the chart to it. Frames excluded by
  `xes process --reject-frames` are ringed in red.

  **Calibrating.** A run tagged `Foil` has *Generate XES calibration* on its
  run page (the XES calibration page can start one from any run too). It
  queues an `xes_calibrate` job: `xes calibrate` refits the crystals of the
  previous calibration (the one covering the run, else the nearest before
  it), or, with *Find the crystals again*, of `xes find-rois --element`.
  Either way the previous calibration's crystals are drawn on the run's sum,
  to show drift. The XES calibration page shows the plots and each crystal's
  fit and movement since the previous calibration; *Use it* from a run on
  (onwards, or to a run) previews the change to `xes.calibration` and which
  XES results it makes stale before saving. The calibration is copied to
  `proc/calibration/xes_<run>_job<id>.toml`, which the table points at.
  Nothing is calibrated or applied automatically.

  ```yaml
  detectors:
    jungfrau: {raw_data: raw_data_jf, glob: "*/*_JF*.h5",
               run_regex: '^(?P<run>\d+)/(?P=run)_JF[^/]*\.h5$',
               kind: jungfrau, role: track}
  xes:
    enabled: true
    program: ../scratch/nickd/xeswork/xes/target/release/xes
    calibration:
      157-: /pal/data/dls/ue_261126_SFX/proc/xes/xes156.toml
  ```
- **Rerunning.** The run page, the Runs page (Rerun, for the selected runs)
  and the dataset card can queue a stage again even when its result is
  current, e.g. after a new build of a program, which the input hash doesn't
  see. The old job's directory is kept beside the new one, with an
  `.attempt-<time>` suffix, and the old job points there.
- **Approaches.** Each stage runs a named approach: a Jinja template for a bash
  script, plus parameters. Every job records an input hash (approach
  fingerprint, resolved parameters, input file identities, upstream job ids).
  A result is *current* if a done job has the current hash, otherwise *stale*.
  Outputs go to `proc/<stage>/<approach>/<target>-<hash>/` and are never
  overwritten.
- **Dataset approaches.** A dataset's `approaches` picks the approach of each
  of its stages: `integrate` and `reduce` (Rayonix), `xes` and `xes_reduce`
  (Jungfrau). A stage left out follows its current approach; new datasets
  made on the Config page get the current ones written in, so changing a
  current approach later leaves them alone. A run is processed (integrate,
  xes) with the approach of every dataset it belongs to, so two datasets over
  the same runs can compare approaches side by side. A run already processed
  that a dataset now needs with another approach shows as stale for it
  (`run:N@APPROACH` on the Stale page) and waits for a person; the dataset
  card says how many it waits for, with a button to reprocess them. The Runs
  page shows each approach a run needs on its own line, with the hits,
  indexed and integrated counts of that approach's newest finished job. Frozen runs are never processed again: a dataset uses
  their result with its approach if they have one, else their newest. The
  older keys `approach` (reduce) and `integrate_approach` are still read.

  A dataset can have a `note` for people, shown on its card above its
  buttons (edit it on the dataset's page; it changes nothing about
  processing). A dataset's `kind` says what it is reduced for: `both` (the default),
  `diffraction` (Rayonix only) or `xes` (Jungfrau only); "Reduced for" on
  the Config page. An XES-only dataset makes no Rayonix reduce or dimple, and
  doesn't add its own integrate approach to its runs, so it can group runs
  for XES without reprocessing their diffraction; a diffraction-only one
  likewise leaves XES alone. Its runs are confirmed as any others are.
  A dataset rule with `tags` matches runs with exactly that set of tags,
  in any order. Omit `tags` to match runs regardless of their tags.

  **Space group override** and **Unit cell override** in the dataset editor
  set `space_group` and `unit_cell` for diffraction. A changed indexing cell
  needs new integration. A space-group change can reuse a run's result
  when the requested group allows only reflections the original group could
  integrate in the existing indexing basis. The editor identifies the
  runs that need reintegration. Other datasets can keep using their existing
  integrations.

  ```yaml
  datasets:
    cld_a:    {sample: cld, tags: [A], approaches: {integrate: default-v1}}
    cld_a_v2: {sample: cld, tags: [A], runs: "2362-2370",
               approaches: {integrate: tuned-v2, reduce: split-odd-even-v1}}
    cld_xes:  {sample: cld, runs: "2362-", kind: xes,
               approaches: {xes_reduce: dilute-v1}}
  ```
- **Automatic vs manual.** Integrate runs automatically once, when a run is
  first confirmed. Reduce runs automatically when every confirmed run in a
  dataset has a current integrate result (and again when new runs complete).
  Downstream runs automatically on each product of the newest finished reduce, even an out-of-date one. Anything made stale
  by a changed approach or changed metadata waits for a person on the Stale
  page (or `pal reprocess STAGE --yes`), and is submitted at most
  `backend.max_in_flight` jobs at a time. Queued xes, XES reduce and reduce
  jobs go ahead of all others (integrate, downstream, characterise), so a
  dataset's results don't wait behind a backlog of new runs.
- **Viewing dimple results.** Once dimple has run on a dataset's `all`
  product, the Datasets page shows a snapshot of its best unmodelled blob
  (2mFo-DFc in blue, mFo-DFc in green/red) on the right of the dataset.
  Click it to open Moorhen with the refined model and both density maps.
  Use **Centre view** to move between blobs. Moorhen works over HTTPS or
  localhost (including the SSH tunnel). Other HTTP addresses open GemmiMol.
  The optional **Sequence** in Config → Samples accepts one protein sequence
  as letters or FASTA. Moorhen displays it as the target sequence. Downstream
  jobs keep a copy in `sample.fasta` in the work directory. The standard
  Dimple command takes its search model from the reference PDB.
- **Series repeats.** A reduce approach with `series_repeat: N` splits the data
  with `dials.split_still_data` and reduces each group as well as the whole;
  each group is a product with its own downstream jobs. Built in:
  `split-odd-even-v1`.
- **Detector corrections.** The Rayonix data are dark-subtracted with a +10
  pedestal, and their noise is smoothed by the distortion correction, so
  their counts aren't photons. The built-in integrate approach `pedestal-v1`
  is `default-v1` with `dials_import.phil` setting the panel's pedestal (10),
  gain (0.6) and trusted range (1–65534, which masks the zero padding round
  the edge); it applies on top of a reference geometry. Override the values
  with `extends: pedestal-v1` and `params`. It is an alternative to compare,
  not the default.
- **Spot-finding options.** An integrate or characterise approach's
  `spotfinding_phil` param is written to `spotfinding.phil` in the job and
  used for spot finding, e.g. to leave powder rings out of indexing:
  `spotfinder.filter.resolution_range = 3.49 3.65` (one line per ring).
  Its text is part of the approach, so changing it makes results stale.

State lives in SQLite (`server.db`); the YAML config holds only what people
decide. Edits to the config are picked up live; an invalid edit is ignored
with a banner until fixed.

## Viewing images

A run's page has **View images**, which opens the raw Rayonix h5 in the
browser ([diffrant](https://github.com/ndevenish/diffrant), the viewer
ssx-live uses): frame by frame, with exposure, colour maps, pixel values and
resolution rings. No NeXus file or X forwarding is needed; each frame is sent
gzipped (about 1.3 MB for 1440×1440), so it works over an ssh tunnel. A run can
be viewed while it is still arriving.

The rings use, in order: the run's refined reference geometry (the `geometry`
table), the measured distance (`nexus.distance`, for the distance only), and
the run's .nxs. pal makes each run's .nxs itself, once (and again only if the
h5 changes): `pal serve` starts on it as soon as the run is ready (unless it
is marked bad), and otherwise it is made when the viewer or `pal nexus` first
needs it, or before submitting the first job that reads it (the job waits,
queued, "waiting for its .nxs"; if it can't be made, the job fails with the
reason). It is made with the best geometry known at that moment: the
refined geometry's distance and beam centre, else the measured distance, else
the h5's own values. It isn't remade when those tables change later: jobs
apply the refined geometry or measured distance at import, so results never
depend on what the file was made with. Before a run
is ready (or with `nexus.enabled: false`) the h5's own values stand in: pixel
size from the MarCCD frame header, beam centre from the file's pyFAI
calibration, distance from the file header. The wavelength is each frame's.
The header line says where the distance and beam centre came from.

## Managing the job queue

Open the three-dot menu on a job in **Jobs**.

- **Promote to top of queue** gives a job waiting for submission the next
  available slot on its backend. The most recently promoted job goes first.
- **Boost HTCondor priority (+10)** raises a submitted job's priority each
  time you use it. HTCondor compares that priority within the same owner's
  jobs submitted from the same machine.
- **Move to PAL and promote** puts the job at the front of the queue to run
  on the PAL server. This also works for a submitted HTCondor job that is
  still idle and has never started. While a job is still queued in PAL, you
  can move it back to the default backend.

Promoted jobs still wait for their inputs to be ready and for a free slot.
Jobs running on PAL use the `frontend.max_in_flight` limit.

Hold a job with the pause button (queued, submitted, or held-by-condor jobs;
a running job can't be held): it won't be submitted while held, and a
submitted one is removed from HTCondor. Release it with the play button to
put it back in the queue, or retry it as usual. Held jobs count against
`max_in_flight` while held.

## Editing the config in the UI

The Config pages edit `pal.yaml` itself: samples, datasets, the geometry and
mask tables, approaches, and the raw file. Run annotations (sample, chip,
tags) are edited on the Runs page and live in the database.

Annotating an open range on the Runs page, such as `156-`, annotates every run
seen from 156 on and also each new run from 156 on as it appears. A banner
shows what new runs get, with a Stop button. It stops by itself when no new
run has appeared for the latest gap between arrivals plus the median gap
(over the last 10, so a long break doesn't count for much). Runs that arrive
together, within 2 minutes of each other, count as one arrival. It never waits
less than 10 minutes, and waits 30 until there are two arrivals to measure. A
new open range while one is active adds to it (from its own first run): a field
it sets, or a tag it adds or removes, overrides the earlier one, and the rest
carries on. To start afresh, Stop first.

Every config edit is checked before saving. The preview shows the diff and its
effect: which results would need redoing (and roughly how many job-hours),
which confirmed or pending runs it would block, and new file warnings. Saving:

- rewrites the file keeping comments and layout (ruamel round-trip);
- refuses if the file changed since the preview (another user, or a hand edit);
- keeps the previous file in `.pal-config-history/` next to it, and logs who
  made the change (History page);
- commits to git if `server.config_git_commit` is set;
- is picked up at once.

Renaming a dataset keeps its results: its reduce, XES reduce and dimple
jobs and products move to the new name, and stay current unless the same
edit changed what the dataset is made of. (Their directories keep the old
name.) Samples that are in use can't be renamed or deleted. Space groups and
unit cells are checked against each other (gemmi). New approaches can
`extend` an existing one and override its `params`, which are merged over
the inherited ones: a list such as `extra_args` adds to the inherited list
(so a child needs to give only its extra arguments), a table is merged key
by key, and any other value replaces the inherited one.

On the Approaches page, retire an approach to hide it from new selections.
Existing dataset assignments, defaults, inherited recipes and job results
continue to work. Restore it to make it selectable again. Before deleting
a custom approach, move any references to it. The deletion preview shows
its job usage and lets you opt into permanently deleting those jobs and
their output directories. By default, deletion keeps the jobs and files.

## Several visits

Each visit (e.g. `ue_261126_SFX`) is one `pal.yaml` with its own database,
`proc/` tree, samples, datasets, geometry, approaches and config history.
One server can serve several, for instance once their data is brought home,
from a visits file:

```yaml
# visits.yaml
visits:
  - /data/ue_261126_SFX/proc/pal.yaml
  - ../ue_250512_SFX/proc/pal.yaml   # relative to this file
default: ue_261126_SFX   # where the unprefixed /api, /dcserver and old links go
port: 8000               # host/port: else the default visit's server settings

# Optional: the cluster settings, for every visit (same keys as in pal.yaml)
backend:
  kind: condor
  max_in_flight: 200     # backend jobs of all the visits together
  condor:
    avoid_hosts: [pal-wn1005]
frontend:
  max_in_flight: 1       # frontend jobs of all the visits together
  nproc: 8
```

```sh
pal serve --visits visits.yaml       # or PAL_VISITS=visits.yaml
pal tick --visits visits.yaml        # one pass of each, for cron
```

Each visit's pages are under its name (`visit.name`): `/ue_261126_SFX/runs`,
with its API at `/ue_261126_SFX/api/...`. `/` lists the visits with what
needs attention, and the header's visit name switches between them.

`backend:` and `frontend:` in the visits file replace each visit's own: the
cluster and the server machine are shared, so their limits are too. A visit
whose `pal.yaml` still sets them shows a warning that its sections are
ignored. Without them a visit's own apply, as when it is served alone. An
older visits file's top-level `max_in_flight` still caps the backend jobs of
all the visits together (each visit's own `backend.max_in_flight` applying
within it); next to `backend:` it means `backend.max_in_flight`.

`backend.kind: slurm` submits jobs through slurmrestd, the Slurm REST API,
instead of HTCondor (see `backend.slurm` in the example config: `url`,
`user`, `token_file`, and optionally `partition`, `account`, `time_limit`),
set like the condor settings in a visit's `pal.yaml` or, for every visit,
in the visits file's `backend:` (a relative `token_file` is relative to the
file it is in). Jobs run as that user, who must be able to write `proc/`. pal uses the
newest REST API version the server offers unless `api_version` pins one.
A job Slurm has forgotten (it purges finished ones) without having written
its exit code counts as lost, as with HTCondor. Priority boosting and moving
a submitted job to the frontend are HTCondor-only.

The server re-reads the visits file when it changes: new limits and condor
or slurm settings apply at once. A change to the visits, `default`, `host` or `port`
needs a restart, which a banner says; a broken edit is ignored, with a
banner, and the old settings kept. A change of backend `kind`, or adding or
removing a shared limit, also needs a restart.

A visit whose config won't load at startup is listed but not served; a
restart tries again, and `pal tick --visits` skips it. The CLI's other
commands work on one visit's config with `-c`, as before; `check`, `render`
and `reprocess` also take `--visits FILE` (or `PAL_VISITS`) to use its
central settings. Served on its own (`pal serve -c pal.yaml`), a visit
is at `/<its name>/` too, and `/` lists just it. The logo in the header goes
to that list.

Once a visit is over, turn its file watching off (Settings, or
`server.watch: false`): its data directories aren't scanned any more, so
no new runs appear, but confirming, reprocessing and reducing go on.

## Moving a visit elsewhere

`pal export` bundles what people decided, so the analysis can carry on
somewhere else (e.g. at home after the beamtime) with the raw data copied
separately and the processing run again:

```sh
pal export -c proc/pal.yaml ue_261126_SFX.tar.gz      # safe while serving
# copy the raw data (rsync -a keeps mtimes, so runs stay ready), then:
pal import ue_261126_SFX.tar.gz ~/analysis/ue_261126_SFX --data-root /data/ue_261126_SFX
```

The bundle has the config, a consistent copy of the database, and the files
the config refers to (geometry, masks, the samples' pdb/mtz under `refs/`),
with the config rewritten to point at them relatively. Relative paths in a
config are relative to its own folder, so the analysis folder can move again
as a whole. XES calibrations come too: the `proc/calibration/` copies in use
and each finished calibration job's folder, so the XES calibration page still
shows them with their foil runs. Other processing output stays behind.

`pal import` makes the folder the visit's root, with processing under its
`proc/` (`--proc DIR` for elsewhere). `--data-root` says where the old visit
root's data directories now are, in the same layout; `--raw-data DIR` or
`--raw-data DETECTOR=DIR` sets one. The database's file paths move with them.
A data directory not given stays where it was. The old jobs are dropped
(except the XES calibrations), so every confirmed run is processed afresh;
`--keep-jobs` keeps them as history instead, all stale. Frozen runs stay
frozen, so they are out of their datasets until unmarked; `--unfreeze`
unmarks them all (logged). The import ends with a list of what belongs to
the old machine: `software.setup`, program paths, the backend, and
`nexus.location: beside_raw`, which writes into the raw data directories.

## Logging in

Without a login (the default), anyone who can reach the server can do
anything, and the name typed in the header is recorded with each change.
To require one, give the visits file an `auth` section; a single visit is
protected by serving it from a one-entry visits file (`pal serve -c` never
asks for a login).

```yaml
# visits.yaml
visits:
  - config: /data/ue_261126_SFX/proc/pal.yaml
    viewers: ["@sfx-team", xyz98765]   # usernames, or @group
    editors: [abc12345, def45678]      # editors can view too
  - ../ue_250512_SFX/proc/pal.yaml     # no lists: admins only (or default_access)
default_access: null   # view or edit: what anyone logged in gets on a visit with no lists
auth:
  mode: users          # none | password | users | oidc
  admins: [abc12345]   # every right on every visit
  session_hours: 12
  public_url: https://pal.example.org  # behind a proxy or tunnel; https makes cookies Secure
  # Relative to this file; all made by the commands below
  secret_file: auth/secret             # the cookie key, made if missing
  password_file: auth/password
  users_file: auth/users.yaml
  tokens_file: auth/tokens.yaml
  trusted_networks: []                 # CIDRs that skip the login: see below
  behind_proxy: false                  # true: believe X-Forwarded-For from a proxy on this host
  oidc:                                # mode oidc only
    issuer: https://keycloak.example.org/realms/pal
    client_id: pal
    client_secret_file: auth/oidc-secret
    display_name: Keycloak             # the button says "Log in with Keycloak"
    username_claim: fedid              # preferred_username for a stock Keycloak
    groups_claim: groups
    allow: listed                      # or any (optionally require_group: NAME)
```

The modes:

- `password`: one shared password (`pal auth set-password`). The login asks
  only for it, and names work as without a login: the header's field is
  recorded. Everyone gets `default_access` on every visit (`edit` unless
  set to `view`), so `admins` and the visits' lists can't be used.
- `users`: local users, with scrypt-hashed passwords: `pal user add NAME
  [--display "Full Name"] [--group G]`, `pal user passwd NAME`, `pal user
  remove NAME`, `pal user list`. The username is recorded with each change.
- `oidc`: single sign-on (Keycloak). The login page has one button, which
  goes to the identity provider; the username comes from `username_claim`
  (in the ID token or from the userinfo endpoint; with none the login is
  refused). With `allow: listed` only users named in `admins` or some
  visit's lists (directly or by group) may log in.

Everything then needs a login (the pages, the API, `/dcserver`, images,
logs) apart from the login page itself. A visit someone can view but not
edit shows "view only", without its controls; one they can't view isn't
listed, and its URLs are 404. Logged in as a user, the header shows the
name, with Log out in its menu. Changing someone's password, or removing
them, logs them out.

Scripts and ssx-live use API tokens, sent as `Authorization: Bearer TOKEN`:
`pal token create NAME [--visit V ...] [--role view|edit]` prints one, once
(only its hash is kept); `pal token list`, `pal token revoke NAME`. Changes
made with a token are recorded as `token:NAME`.

`trusted_networks` lets requests from those addresses in without a login,
as if auth were off. Never list 127.0.0.1 while people reach pal through
`ssh -L`: a tunnelled connection comes from 127.0.0.1, so it would skip the
login. The same goes for a reverse proxy on the same host. For ssx-live on
the same host, use a token instead.

The commands that write these files take `--visits FILE` (or `PAL_VISITS`),
and the server re-reads them when they change. A change of `auth.mode`,
`auth.oidc` or `secret_file` needs a restart (a banner says so); the lists
and `admins` apply at once.

## Optional parts

All can be switched off; processing never depends on them.

| Part | Config | What it does |
| --- | --- | --- |
| XES | `xes.enabled` | Spectra from the Jungfrau for each run and each dataset (xes) |
| Characterise | `characterise.enabled` | Screen every run with quicken (hit rate), and suggest the sample for runs with none from their cell |
| Results files | `visit.hitfind_results` | Each integrate job writes `pia.json` / `index.json` (ssx-live's format) |
| DCServer + Expeye API | `features.dcserver_api` | `/dcserver/...` and `/expeye/samples` so ssx-live reads runs, samples and results from pal, and its sample picker writes pal annotations |
| RabbitMQ | `features.rabbitmq.enabled` | Publishes collection, PIA and index messages for live ssx-live updates |

## Commands

| Command | Purpose |
| --- | --- |
| `pal serve` | Web UI + JSON API + watcher + scheduler (`--visits FILE` for several visits) |
| `pal check` | Validate config, list missing files |
| `pal status` | Runs and integrate state |
| `pal resolve RUN` | Resolved parameters for a run, or what's missing |
| `pal annotate RUNS --sample ... --chip ... --tags ...` | Set metadata |
| `pal confirm RUNS` | Approve runs for processing |
| `pal render STAGE TARGET` | Print the job script, e.g. `pal render integrate run:2362` |
| `pal nexus RUNS [--force]` | Make ready runs' .nxs files now, as the server would, with the best geometry known |
| `pal extract RUN FRAMES [-o OUT]` | Copy frames of a run (from 1: `17`, `10-20`, `1,5,10-12`) into a standalone .nxs that doesn't need the h5, with the same geometry |
| `pal rayonix2nxs FILE.h5 [-o OUT] [-d MM] ...` | Convert any Rayonix h5 to NeXus |
| `pal reprocess STAGE [--yes]` | Show (then queue) stale targets |
| `pal export OUT.tar.gz` / `pal import BUNDLE DIR [--data-root DIR]` | Carry a visit elsewhere (see "Moving a visit elsewhere") |
| `pal tick` | One watcher + scheduler pass, for cron instead of `serve` (`--visits FILE`: each visit's) |
| `pal fixtures OUT` | JSON fixtures for ssx-live's contract tests |
| `pal auth set-password` / `pal user add/passwd/remove/list` / `pal token create/list/revoke` | Logging in (`--visits FILE`; see "Logging in") |

## Development

```sh
uv run pytest                      # unit + integration tests
uv run ruff check src tests && uv run ruff format src tests
# End-to-end with real DIALS (about 30 s):
PAL_TEST_DIALS_BIN=/path/to/dials/bin PAL_TEST_CUNIR=/path/to/dials_data/cunir_serial uv run pytest tests/test_dials_e2e.py
```

Hand editing still works the same. Add `.pal-config-history/` to the config
repository's `.gitignore`.

Known gaps: `rayonix2nxs` and the h5 content check are written against
synthetic files that mimic the 2024 layout; check them on the first real data.
`ssx_results.py` maps NeXus stills to frame numbers via each experiment's scan;
this is verified on CBF data, not yet on a Rayonix `.nxs`.
