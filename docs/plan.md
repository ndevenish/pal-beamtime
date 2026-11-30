<!-- Snapshot of the planning doc "PAL-XFEL Beamtime Toolchain Plan" (https://claude.ai/artifact/H4iwNTpxjmj1NBW3JpViG6), copied 2026-11-25. The README describes what was built; where they differ, the README is current. -->

# PAL-XFEL Beamtime Toolchain Plan

2026-11-24 · NickDLS

## Context and goals

Replace the 2024 xfel-pal scripts with one Python service, `pal`, that tracks every run from arrival on disk to processed result, with ssx-live as the stretch-goal viewer.

The experiment is serial femtosecond crystallography at PAL-XFEL on a Rayonix detector, processed with DIALS / `xia2.ssx` on HTCondor. Data is captured on a no-egress network and rsynced to the analysis network, which can reach the internet.

A JUNGFRAU detector also collects X-ray emission spectroscopy (XES) alongside the Rayonix. How its data is saved and how it is analysed are not yet known, so for now `pal` only tracks its files.

Goals, in priority order:

1. Know reliably when a run's data file is complete and ready to process.
2. Process each ready run once its metadata is complete and confirmed, with failures visible in one place.
3. Resolve run metadata (sample, geometry, mask, cell) from one validated source that fails loudly.
4. Show results in ssx-live, as at Diamond.

Google Sheets integration with the scientists' run log is deferred until the above works.

## Lessons from 2024

The hand-edited YAML database and `render` CLI worked and stay; the RabbitMQ streams experiment and the manual job loop go.

| Area | What happened | Change |
|---|---|---|
| `experiment.db` YAML + range keys | Fast to edit mid-shift, git-diffable, ranges matched how geometry and masks change | Keep for slow-changing config only |
| `render` templates | Missing values rendered silently: no geometry match became the string `None` passed to `xia2.ssx` | One strict resolver that errors on any missing field |
| Validation | No schema; typos and missing `.expt` files found only when a cluster job ran | Pydantic models plus a `pal check` command |
| Range overlaps | Last match wins, so file order mattered; the overlap check was half-written | Overlaps are an error |
| RabbitMQ streams | Used as a database: every startup replayed the whole stream to rebuild state | SQLite holds state; RabbitMQ only as an event bus for ssx-live |
| Two writers | `update_db` rewrote the YAML while people edited it | Machine state lives in SQLite, never in the YAML |
| File readiness | No way to tell a run was fully transferred until later | Explicit readiness check (see below) |
| Job loop | Manual `condor_submit` ranges, then pruning logs with `clear_*.sh` | Automatic submission and a status board |

## Architecture

One long-running `pal serve` process owns all state in SQLite; condor jobs do the processing, and ssx-live reads `pal` as if it were Diamond's ISPyB.

```mermaid
flowchart TD
  capture["Capture network<br/>no egress"] -- rsync --> raw["Raw data<br/>analysis network"]
  sheet["Google Sheet<br/>(deferred)"] -.-> sqlite
  subgraph serve["pal serve: one process"]
    watcher["Watcher<br/>stat polling, readiness"] --> sqlite[("SQLite<br/>runs, jobs, annotations")]
    ops["Ops UI<br/>board, resubmit, annotate"]
    condor["Condor submit + poll<br/>job ids and states"]
    publisher["Publisher<br/>events to RabbitMQ"]
    api["DCServer-compatible API<br/>visits, collections, samples"]
  end
  raw --> watcher
  config["config.yaml<br/>samples, geometry"] --> sqlite
  condor -- submit --> job["HTCondor job<br/>pal process STAGE TARGET<br/>integrate, reduce, dimple"]
  job --> results["Results files<br/>pia.json, index.json"]
  publisher -- events --> rmq["RabbitMQ<br/>amq.topic, events only"]
  api -- HTTP --> ssx["ssx-live<br/>existing Rust viewer, config patches only"]
  results -- JSON lines --> ssx
  rmq --> ssx
```

*pal architecture: one process, one SQLite file. Every part of `pal serve` reads and writes the same SQLite file.*

RabbitMQ only carries change notifications to ssx-live. If it is down, nothing is lost: the state is in SQLite and the results files.

## Data model

People edit YAML for configuration; the service owns everything it discovers in SQLite; each run's metadata is resolved from both.

| Store | Contents | Written by | Changes |
|---|---|---|---|
| `config.yaml` (git) | Samples (name, space group, cell, reference pdb/mtz), geometry and mask by run range | People | A few times per experiment |
| SQLite (local disk, WAL mode) | Runs, files, size history, readiness; jobs with stage, approach, input hash and state; datasets and members; products and summary statistics | `pal` server only | Continuously |
| SQLite `annotations` + audit log | Per-run sample, chip, tags, notes, bad-run flag | Ops UI or CLI | Every few minutes |
| Google Sheet (deferred) | Scientists' run log, free text | Scientists | Read-only to `pal` |

- Range keys (`N`, `N-M`, `N-`) stay in the YAML. Overlapping ranges are a validation error, so file order never matters.
- Annotating a range of runs in the UI writes one row per run. Lookups are never ambiguous.
- `pal check` validates the YAML: the schema, that referenced files exist, overlaps, and unknown sample keys. The server reloads and re-checks the YAML when it changes and shows problems as a banner.
- `pal resolve RUN` returns the full resolved parameters as JSON, or fails with the missing field named.
- The SQLite file lives on local disk, not the shared data filesystem. Other processes only read it.

Files are tracked per detector, so one run can hold Rayonix and JUNGFRAU files, each with its own readiness state. Nothing assumes one file per run, and the h5 content check is specific to the Rayonix. XES processing is out of scope until its format and analysis are known. JUNGFRAU data normally needs pedestal and gain correction, so expect a calibration step when it is added.

When the Sheet is added: pull it every minute, parse leniently, keep the raw row beside the parsed fields, and map free text to sample keys through an alias table. Unrecognised text shows as a warning on the run. A manual annotation in `pal` overrides the Sheet. `pal` never writes to the Sheet.

## Detecting complete runs

A run is ready only when a positive check says so; until then it shows as "arriving" on the board.

In 2024 a file's size grew in occasional jumps and was only known complete when the next run started copying. Default `rsync` writes to a hidden temporary file and renames it at the end, so the likely cause is a periodic rsync copying a file the detector was still writing. `--inplace`/`--append` or a slow network-filesystem metadata cache are the other candidates.

Found on site (2026-11-26, `scripts/arrival_probe.py`): that is what happens. rsync writes a hidden temporary file and renames it, but can copy a run while the detector is still writing it. The snapshot at the real name then sits unchanged for many minutes (773 s for run 18) until the next sync replaces it. Its HDF5 superblock still has the "open for writing" flag set and an end-of-file address that isn't its size, so the watcher reads the superblock before opening the file, and a closed, complete superblock lets the newest run skip `lone_stable_seconds`. Runs stopped early are closed cleanly with fewer frames than `pulsescan N` asked for, so the expected frame count can't be required.

Checks, most to least reliable:

1. **A source-side signal.** Ask the facility on day one for a `.done` marker or checksum file per run, or an rsync that skips files modified in the last minute (`find -mmin +1 | rsync --files-from`). The 2024 `data.sha` has exactly the right format; find out where it came from.
2. **Content check.** If the h5 header (`R{run}/header/...`) records an expected frame count, the run is complete when `scan_dat/raymx_data` has that many frames and the last frame is non-empty.
3. **Heuristic fallback.** Size and mtime unchanged for N minutes and a later run has appeared. Record the size history in SQLite so N can be tuned from real arrivals.

Rules for the watcher:

- Poll with `stat` only. Open the h5 only once the file looks stable.
- Set `HDF5_USE_FILE_LOCKING=FALSE` for any probe. Locking on a file still being transferred is a plausible cause of the 2024 "watch.py corrupts files" suspicion (unconfirmed).
- Never generate the `.nxs` before the run is ready. `rayonix2nxs` writes fixed-shape virtual datasets, so an early `.nxs` has the wrong frame count.

## Processing: stages, datasets and approaches

Processing has three chained stages: integrate each run, reduce each dataset, then run downstream tools on each merged result. Every result records the approach and inputs that produced it, so `pal` can say exactly what is out of date when either changes.

```mermaid
flowchart LR
  r1["Run 2362<br/>integrate · default-v2"] --> ds
  r2["Run 2363<br/>integrate · default-v2"] --> ds
  r3["Run 2364<br/>integrate · default-v2"] --> ds
  ds["Dataset<br/>sample cld, 500mM_NaSCN<br/>reduce · split-odd-even-v1"] --> all["all<br/>merged MTZ"]
  ds --> odd["group_0 · odd<br/>merged MTZ"]
  ds --> even["group_1 · even<br/>merged MTZ"]
  all --> d1["dimple<br/>R-free"]
  odd --> d2["dimple<br/>R-free"]
  even --> d3["dimple<br/>R-free"]
```

*Processing stages: one dataset gathers many runs; a series repeat splits it into products. Staleness flows left to right: a changed geometry, annotation or approach invalidates everything after it.*

Reduce gathers many integrated runs, and one reduce job can emit several products; every downstream job hangs off one product.

### Stages

| Stage | Unit of work | Runs | Produces |
|---|---|---|---|
| Integrate | One run's Rayonix file | `.nxs` if missing, `xia2.ssx` (find_spots, index, integrate), results converter | Integrated `.expt`/`.refl`, per-image stats, `pia.json`/`index.json` |
| Reduce | One dataset (a set of integrated runs) | `xia2.ssx_reduce` with the sample's reference; optional series split | One or more merged products (MTZ + merge stats) |
| Downstream | One merged product | `dimple` against the sample's pdb; other tools later | R-work/R-free, difference maps |

- Every stage is a condor job started as `pal process STAGE TARGET --approach NAME`. The server submits it and tracks its state.
- `pal process` calls `pal resolve` first, so any missing parameter fails the job immediately with a clear message. Nothing is ever submitted with missing metadata: a ready run waits as pending, showing its resolved parameters, until a person confirms it. Conditions for automatic submission are decided later.
- Reduce runs only when every member of the dataset is complete: each run has a finished integrate result under the current approach, with none pending, running, failed or stale. A run joining the dataset makes it incomplete again until that run is integrated, then reduce runs again. This rule is a starting point and can change later.
- Summary statistics go into SQLite: hits, indexed and integrated counts for integrate; resolution, CC½, completeness and multiplicity for reduce; R-free for dimple.
- The state of `rayonix2nxs` is unknown until we have data access; it gets fixed in place then.

### Datasets

- A dataset is a named rule over run annotations, for example sample `cld` with tags `NaSCN`, `500mM` and `16ms` (a run must carry exactly those tags, in any order), or an explicit list of chips.
- Membership is recomputed when annotations change. Each reduce result records exactly which integrate results it used.
- Datasets may overlap: per chip and whole condition, as 2024's `do_split_chip.sh` did.
- In 2024 the condition was recorded as tags in `experiment.db` (`[NaSCN, 500mM, 16ms]`), but the reduce scripts never read them: the chips for each condition were listed by hand in `.htc` files, and the condition name only labelled the output. Now the dataset rule selects runs by those tags.

### Series repeats

- In 2024 this was done outside xia2: `dials.split_still_data … series_repeat=2`, a reduce for each group (odd and even), and a reduce of the whole chip. Each MTZ was then copied to a common folder.
- `pal` does not need to understand series repeats natively. `series_repeat` is a parameter of the reduce approach, and a reduce job declares its products, for example `all`, `group_0` and `group_1`. Downstream jobs run once per product.
- The only native part is labelling: the approach names its groups ("odd"/"even", or dose points) so the board and ssx-live show them meaningfully.
- If `xia2.ssx`'s own series option is used instead of a separate split step, the same product model applies.

### Approaches

- An approach is a named, versioned recipe for one stage. It holds the command and parameters, the software environment (DIALS version), and how inputs are chosen (geometry, mask, reference model). Approaches live in git-tracked YAML, for example `integrate: default-v2` and `reduce: split-odd-even-v1`.
- Each stage has one current approach. Others can run alongside for comparison.
- Every job stores an input hash: the approach version, the resolved parameters, and the identity of every input (geometry and mask files, raw file size and mtime, upstream result ids).
- A result is stale when its approach is not current or its input hash no longer matches, for example after editing a geometry range or re-annotating a run. Staleness propagates: a stale integrate makes every reduce and dimple built on it stale.
- The board shows the cost before anything runs, for example "integrate v3 makes 1,240 runs, 18 datasets and 36 dimple results stale". Reprocessing is a throttled bulk submit that a person starts. A changed approach never triggers it automatically.
- Results are never overwritten. Output paths include the stage and approach (`proc/<stage>/<approach>/…`), so old results stay usable until the new ones finish.

## ssx-live integration

`pal` acts as a small ISPyB: it serves the DCServer endpoints ssx-live reads and writes results where ssx-live looks, so ssx-live needs only configuration patches.

What ssx-live depends on:

| Dependency | How ssx-live uses it | Provided at PAL by |
|---|---|---|
| RabbitMQ | Required at startup (`Zocalo::connect` unwraps). Binds `amq.topic` to `beamlines.<bl>.#`; reads `RecipeWrapper` JSON on `beamlines.<bl>`, `.pia`, `.index` | A local RabbitMQ (existing `infrastructure/` config). `pal` publishes; no zocalo dispatcher or services |
| DCServer | `visit/current`, `visit/serial`, `visit/{v}`, `visit/{v}/dc`, `visit/{v}/proteins`, `dc/{id}` | `pal` server, from SQLite and the YAML |
| Results files | `<visit>/processed/hitfind_results/<dcid>/{pia,index}.json` | The results converter in each job |
| Expeye, OIDC, LDAP | Sample-assignment writes, login | Not used; run with `--anonymous` |

How concepts map:

- session = PAL visit (`ue_…_SFX`)
- dcid = run number
- data collection group = chip or condition (a set of tags)
- `numberOfImages` = from the h5 header
- experiment type = a serial type, so `is_serial_experiment_type` passes
- proteins = YAML samples

Patches needed in ssx-live:

- Make the beamline binding key configurable (`beamlines.i24.#` is hard-coded).
- Make the visit-path rule configurable (`split_visit_path` assumes the first 6 components of a `/dls/...` path).
- Make Expeye optional.
- Check the image viewer against a Rayonix `.nxs`.

A contract test guards the DCServer shim: `pal` writes fixture responses, and a test in ssx-live deserialises them into the `dcserver.rs` types.

Results arrive per run, not per image. At PAL the transfer is the latency floor anyway, so per-image live processing would add machinery without reducing delay.

## Technology choices

`pal` is Python; ssx-live stays Rust.

- **Code in DIALS jobs is Python by necessity.** The converter, `rayonix2nxs` and `pal process` read `.refl`/`.expt` through the `dials`/`dxtbx` API.
- **The server is Python for this week.** It can be fixed on site with an edit and a restart, while Sheet parsing and readiness thresholds will change hourly. `gspread`, the `htcondor` bindings and `h5py` are mature, and the existing watcher, `rayonix2nxs`, the `render` logic and the pydantic models carry over.
- **What Rust would give:** sharing serde structs with ssx-live, which makes DCServer compatibility automatic. The contract test covers that instead.

Stack:

| Concern | Choice |
|---|---|
| Web | FastAPI JSON API + React/MUI frontend (see `frontend-plan.md`; originally Jinja + htmx) |
| Storage | SQLite (standard library `sqlite3` or SQLModel), WAL mode |
| HTCondor | `htcondor` Python bindings; fall back to `condor_submit` / `condor_q -json` |
| Messaging | `aio-pika`, publish only, to `amq.topic` |
| Packaging | `uv` with a lock file, Python 3.12+ |
| Quality | Existing ruff, mypy and pre-commit setup |
| Running | One `pal serve` process under supervisord or tmux, bound to localhost, reached by `ssh -L` |

Removed: the RabbitMQ streams, `update_db`, the zocalo Dispatcher entry, and probably the Prometheus/Grafana and `htcondor_exporter` monitoring.

## Plan for the week

Phase 1 alone beats 2024. Each later phase is optional and builds on the one before it. Approaches and input hashing are in Phase 1 because adding them after results exist is painful.

### Phase 1 — Track and integrate runs (days 1–3)

- Day 1: confirm with the facility how files arrive (rsync mode, any completion marker, origin of `data.sha`)
- Day 1: check whether ssx-live can run at PAL (container runtime, or `cargo` against the DIALS conda hdf5)
- `pal serve` skeleton: FastAPI, SQLite, and the watcher writing runs, files and size history
- Readiness check, starting with the heuristic, then the content check once a real h5 is in hand
- Pydantic config models, `pal check` and `pal resolve`
- Fix `rayonix2nxs` in place against this beamtime's files
- `pal process ``integrate ``RUN`, a pending page for ready runs (resolved metadata summary + confirm button), submission to condor on confirmation, and job-state polling
- Ops board: run, arrived, ready, pending/confirm, `.nxs`, job state, log link, resubmit
- Annotations (sample, chip, tags) by CLI and in the UI
- Day 1: find out how JUNGFRAU XES data is saved, how it maps to run numbers, and who analyses it
- Approaches in YAML, and an input hash stored on every job from the first one

### Phase 2 — Reduce and downstream (days 3–4)

- Dataset rules over annotations, with recorded membership
- Reduce stage with declared products, including the series-repeat split
- Reduce a dataset once all its member runs are complete; merge statistics on the board
- `dimple` downstream stage per product
- Staleness view with reprocessing cost, and a throttled bulk resubmit

### Phase 3 — ssx-live with history (days 4–5)

- Results converter in the integrate approach: `pia.json` and `index.json`
- DCServer-compatible endpoints and the contract test
- ssx-live patches: beamline key, visit-path rule, Expeye optional
- Local RabbitMQ running, no messages yet

### Phase 4 — Live updates (stretch)

- Publish collection, PIA and index messages when runs become ready and finish

### Phase 5 — Google Sheet (deferred)

- Read-only pull, lenient parsing, alias table, warnings on the board
- Move the OAuth client config out of the code

## Risks and open questions

The largest risk is getting ssx-live itself running at PAL; Phase 1 does not depend on it.

| Risk or question | Impact | Fallback |
|---|---|---|
| ssx-live links a dynamic libhdf5 plus bitshuffle/lz4 plugins from conda | No ssx-live without a container runtime or a build on site | Build against the DIALS conda hdf5; else run every phase except 3 and 4 |
| How files arrive (rsync mode, completion marker) is unknown | Readiness may need tuning on site | Heuristic with recorded size history |
| Does the h5 header record an expected frame count? | Decides whether a content check is possible | Heuristic |
| State of `rayonix2nxs` for this beamtime's files | Blocks processing | Fix in place on first data |
| Can a persistent process run on the analysis host, reachable by `ssh -L`? | Decides the deployment model | Cron-driven `pal` CLI commands writing to SQLite, with a static status page |
| HTCondor Python bindings available? | Minor | `condor_submit` / `condor_q -json` |
| Frame numbering in Diamond's `pia.json` (0- or 1-based) | Plots off by one | Check against a Diamond file while writing the converter |
| Does zocalo-rs need more than the RabbitMQ section of the zocalo config? | ssx-live startup | Copy a working Diamond config and strip it |
| JUNGFRAU XES data: file layout, link to run numbers and analysis all unknown | Watcher may misfile or ignore its files; no XES feedback during the beamtime | Track its files per run with stat-based readiness only; add processing once the format is known |
