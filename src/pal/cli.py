"""Command line interface: `pal --help`."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Literal, cast

import click

from . import auto_annotate
from .config import BackendKind, load_config
from .db import Database
from .version import version

DEFAULT_CONFIG = "pal.yaml"


# Vite's default dev server port, for `pal serve --dev`
DEFAULT_VITE_URL = "http://127.0.0.1:5173"


def _config_option(f):
    return click.option(
        "-c",
        "--config",
        "config_path",
        envvar="PAL_CONFIG",
        default=DEFAULT_CONFIG,
        show_default=True,
        type=click.Path(path_type=Path),
        help="Config file (or set PAL_CONFIG).",
    )(f)


def _central_option(f):
    return click.option(
        "--visits",
        "visits_path",
        envvar="PAL_VISITS",
        default=None,
        type=click.Path(path_type=Path, dir_okay=False),
        help="The server's visits file (or set PAL_VISITS), for its central "
        "backend and frontend settings.",
    )(f)


def _load(config_path: Path, visits_path: Path | None = None):
    """The config and its database. With `visits_path`, the server file's
    backend/frontend settings replace the config's, if it lists the config."""
    try:
        config = load_config(config_path)
    except FileNotFoundError:
        raise click.ClickException(f"No config file at {config_path}") from None
    except Exception as e:  # noqa: BLE001
        raise click.ClickException(f"Invalid config {config_path}:\n{e}") from e
    if visits_path:
        from .visits import apply_central

        spec = _load_visits(visits_path)
        if Path(config_path).resolve() in spec.visits:
            for warning in apply_central(config, spec):
                click.echo(f"{config.visit.name}: {warning}", err=True)
        else:
            click.echo(
                f"{config_path} isn't one of {visits_path}'s visits: "
                "its own backend settings apply",
                err=True,
            )
    return config, Database(config.db_path())


def _unlocked(config) -> None:
    if config.server.runs_locked:
        raise click.ClickException(
            "The runs are locked (server.runs_locked): their metadata can't change"
        )


def _runs(text: str) -> list[int]:
    from .ranges import expand_closed

    try:
        return expand_closed(text)
    except ValueError as e:
        raise click.BadParameter(str(e)) from e


@click.group()
@click.version_option(version(), prog_name="pal")
@click.option("-v", "--verbose", is_flag=True)
def main(verbose: bool) -> None:
    """Track, process and reduce PAL-XFEL serial crystallography runs."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@main.command()
@_config_option
@_central_option
def check(
    config_path: Path,
    visits_path: Path | None,
) -> None:
    """Validate the config file and report missing files."""
    config, _ = _load(config_path, visits_path)
    warnings = config.file_warnings()
    for w in warnings:
        click.secho(f"warning: {w}", fg="yellow")
    click.secho(
        f"{config_path}: valid ({len(config.samples)} samples, {len(config.datasets)} datasets, "
        f"{len(warnings)} warnings)",
        fg="green",
    )


# Seconds a stopping server waits for open connections. Some never close by
# themselves (the dev proxy's hot-reload WebSocket, a followed job log), and
# while uvicorn waits it accepts nothing: a reload would hang the server.
SHUTDOWN_GRACE = 3


def _visits_option(f):
    return click.option(
        "--visits",
        "visits_path",
        envvar="PAL_VISITS",
        default=None,
        type=click.Path(path_type=Path, dir_okay=False),
        help="A visits file listing several visits' configs to serve together "
        "(or set PAL_VISITS); instead of --config.",
    )(f)


def _load_visits(visits_path: Path):
    from .visits import load_visits

    try:
        return load_visits(visits_path)
    except FileNotFoundError:
        raise click.ClickException(f"No visits file at {visits_path}") from None
    except Exception as e:  # noqa: BLE001
        raise click.ClickException(f"Invalid visits file {visits_path}:\n{e}") from e


def _default_config(spec):
    configs = []
    for path in spec.visits:
        try:
            configs.append(load_config(path))
        except Exception:  # noqa: BLE001
            if len(spec.visits) == 1:
                _load(path)  # says what is wrong
    if not configs:
        raise click.ClickException("No visit's config could be loaded")
    return next((c for c in configs if c.visit.name == spec.default), configs[0])


@main.command()
@_config_option
@_visits_option
@click.option("--host", default=None)
@click.option("--port", type=int, default=None)
@click.option(
    "--backend",
    type=click.Choice(["condor", "slurm", "local", "dry-run"]),
    default=None,
    help="Override the configured backend.",
)
@click.option(
    "--reload/--no-reload",
    default=None,
    help="Restart when pal's Python code changes (development; local jobs are "
    "marked failed on each restart). On by default with --dev.",
)
@click.option(
    "--dev",
    is_flag=True,
    help="Pass the web interface through from the Vite dev server (`npm run dev` "
    "in frontend/) instead of serving the build, hot reload included. Implies "
    "--reload unless --no-reload is given.",
)
@click.option(
    "--vite-url",
    envvar="PAL_VITE_URL",
    default=DEFAULT_VITE_URL,
    show_default=True,
    help="Where the Vite dev server is, for --dev.",
)
def serve(
    config_path: Path,
    visits_path: Path | None,
    host: str | None,
    port: int | None,
    backend: str | None,
    reload: bool | None,
    dev: bool,
    vite_url: str,
) -> None:
    """Run the web UI with the watcher and scheduler in the background.

    Serves one visit's config, or with --visits each visit the visits file
    lists, at /<visit name>/."""
    import uvicorn

    from .visits import VisitsFile
    from .web.app import LOG_FORMAT, RELOAD_ENV, VISITS_LOG_FORMAT, create_app

    vite = vite_url if dev else None
    if reload is None:
        reload = dev

    if visits_path:
        spec = _load_visits(visits_path)
        host = host or spec.host
        port = port or spec.port
    else:
        spec = VisitsFile(visits=[Path(config_path)])
    # Else the default visit's (or the first that loads)
    config = _default_config(spec)
    host = host or config.server.host
    port = port or config.server.port
    log_format = VISITS_LOG_FORMAT if len(spec.visits) > 1 else LOG_FORMAT
    if len(spec.visits) > 1:
        for handler in logging.getLogger().handlers:
            handler.setFormatter(logging.Formatter(log_format))
    if reload:
        # uvicorn can only reload an app it imports itself: pass the options on
        os.environ[RELOAD_ENV] = json.dumps(
            {
                "config": str(Path(config_path).resolve()),
                "visits": str(Path(visits_path).resolve()) if visits_path else None,
                "backend": backend,
                "log_level": logging.getLogger().level,
                "log_format": log_format,
                "vite_url": vite,
            }
        )
        uvicorn.run(
            "pal.web.app:app_from_env",
            factory=True,
            reload=True,
            reload_dirs=[str(Path(__file__).parent)],
            host=host,
            port=port,
            timeout_graceful_shutdown=SHUTDOWN_GRACE,
        )
        return
    try:
        app = create_app(
            spec,
            backend_kind=cast(BackendKind | None, backend),
            vite_url=vite,
            visits_path=Path(visits_path) if visits_path else None,
        )
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    uvicorn.run(app, host=host, port=port, timeout_graceful_shutdown=SHUTDOWN_GRACE)


@main.command()
@_config_option
def scan(config_path: Path) -> None:
    """Run one watcher pass."""
    from .watcher import Watcher

    config, db = _load(config_path)
    result = Watcher(config, db).scan()
    click.echo(
        f"{result['files']} files, {result['newly_ready_runs']} runs newly ready"
    )


@main.command()
@_config_option
@_visits_option
@click.option(
    "--backend", type=click.Choice(["condor", "slurm", "dry-run"]), default=None
)
def tick(config_path: Path, visits_path: Path | None, backend: str | None) -> None:
    """Run one watcher pass and one scheduler pass (for cron, without `serve`).

    With --visits, one of each for every visit the visits file lists, under
    its shared max_in_flight. The watcher pass is skipped when the config's
    `server.watch` is off.

    The local backend is not available here: it needs a long-running process."""
    from .publish import Publisher
    from .scheduler import Scheduler, SharedLimit
    from .visits import apply_central
    from .watcher import Watcher

    paths = [config_path]
    spec = None
    shared = shared_frontend = None
    if visits_path:
        spec = _load_visits(visits_path)
        paths = spec.visits
        limit = spec.backend_limit
        shared = SharedLimit(limit) if limit else None
        if spec.frontend:
            shared_frontend = SharedLimit(spec.frontend.max_in_flight)
    visits = []
    for path in paths:
        try:
            visits.append(_load(path))
        except click.ClickException as e:
            if not visits_path:
                raise
            # Like serve: one broken visit doesn't stop the others
            click.echo(f"Unavailable: {e.message}", err=True)
    if not visits:
        raise click.ClickException("No visit's config could be loaded")
    for config, _ in visits:
        for warning in apply_central(config, spec):
            click.echo(f"{config.visit.name}: {warning}", err=True)
        if backend:
            config.backend.kind = backend  # type: ignore[assignment]
        if config.backend.kind == "local":
            raise click.ClickException(
                "tick cannot use the local backend; use `pal serve`"
            )
    # Every visit counts towards the shared limit before any submits
    schedulers = []
    for config, db in visits:
        publisher = Publisher(config, db)
        schedulers.append(
            (
                Scheduler(
                    config,
                    db,
                    listeners=[publisher],
                    shared=shared,
                    shared_frontend=shared_frontend,
                ),
                publisher,
            )
        )
    out = {}
    for (config, db), (scheduler, publisher) in zip(visits, schedulers, strict=True):
        before = {r["run"] for r in db.runs() if r["ready_at"]}
        if config.server.watch:
            Watcher(config, db).scan()
        auto_annotate.step(db, time.time(), config.server.runs_locked)
        for row in db.runs():
            if row["ready_at"] and row["run"] not in before:
                publisher.run_ready(row["run"])
        out[config.visit.name] = scheduler.tick()
    click.echo(json.dumps(out if visits_path else out[visits[0][0].visit.name]))


@main.command()
@_config_option
@click.option(
    "--all", "show_all", is_flag=True, help="Show every run, not just the last 40."
)
def status(config_path: Path, show_all: bool) -> None:
    """Summarise runs and their integrate state."""
    config, db = _load(config_path)
    latest = db.latest_jobs("integrate")
    rows = db.runs()
    if not show_all:
        rows = rows[-40:]
    click.echo(
        f"{'run':>7}  {'data':8} {'sample':10} {'chip':10} {'confirmed':9} integrate"
    )
    for r in rows:
        job = latest.get(f"run:{r['run']}")
        data = (
            (r["mark"] or "bad")
            if r["bad"]
            else ("ready" if r["ready_at"] else "arriving")
        )
        click.echo(
            f"{r['run']:>7}  {data:8} {(r['sample'] or ''):10} {(r['chip'] or ''):10} "
            f"{'yes' if r['confirmed_at'] else '':9} {job['state'] + ' ' + job['approach'] if job else ''}"
        )


@main.command()
@_config_option
@click.argument("run", type=int)
def resolve(config_path: Path, run: int) -> None:
    """Show the resolved integrate parameters for RUN, or why it cannot run."""
    from .pipeline import Unresolvable, plan_integrate

    config, db = _load(config_path)
    try:
        plan = plan_integrate(config, db, run)
    except Unresolvable as e:
        for p in e.problems:
            click.secho(f"missing: {p}", fg="red", err=True)
        sys.exit(1)
    click.echo(
        json.dumps(
            {"input_hash": plan.input_hash, **plan.context}, indent=2, default=str
        )
    )


@main.command()
@_config_option
@click.argument("runs")
@click.option("--force", is_flag=True, help="Remake files that already exist.")
@click.option("-n", "--dry-run", is_flag=True, help="Only say what would be made.")
def nexus(config_path: Path, runs: str, force: bool, dry_run: bool) -> None:
    """Make the .nxs files for RUNS (e.g. 2362-2387,2400) from their Rayonix h5.

    Each file goes where jobs read it, made as the server would: with the
    refined geometry's distance and beam centre, else nexus.distance, else the
    h5's own values. A file older than its h5 is remade; --force remakes it
    with the geometry known now. Needs only the run's files, not a sample or
    confirmation.
    """
    from .pipeline import Unresolvable, nexus_target, write_nexus

    config, db = _load(config_path)
    failed = 0
    for run in _runs(runs):
        try:
            target = nexus_target(config, db, run)
        except Unresolvable as e:
            click.secho(f"run {run}: {e}", fg="red", err=True)
            failed += 1
            continue
        if target.current() and not force:
            click.echo(f"run {run}: {target.nxs} exists")
            continue
        click.echo(f"run {run}: {target.raw} -> {target.nxs} ({target.source})")
        if dry_run:
            continue
        try:
            write_nexus(target)
        except RuntimeError as e:
            click.secho(f"run {run}: failed: {e}", fg="red", err=True)
            failed += 1
    if failed:
        sys.exit(1)


@main.command()
@_config_option
@click.argument("run", type=int)
@click.argument("frames")
@click.option(
    "-o",
    "--output",
    type=click.Path(path_type=Path),
    help="File or directory to write. Default: RUN_FRAMES.nxs here.",
)
def extract(config_path: Path, run: int, frames: str, output: Path | None) -> None:
    """Copy FRAMES of RUN (from 1, e.g. 17, 10-20 or 1,5,10-12) into a
    standalone .nxs, which doesn't need the h5, made with the geometry the
    server would use (see `pal nexus`)."""
    from . import rayonix2nxs as converter
    from .pipeline import Unresolvable, nexus_target

    config, db = _load(config_path)
    try:
        target = nexus_target(config, db, run)
    except Unresolvable as e:
        raise click.ClickException(f"run {run}: {e}") from e
    name = f"{target.raw.stem}_{frames.replace(',', '_')}.nxs"
    if output is None:
        output = Path(name)
    elif output.is_dir():
        output = output / name
    click.echo(f"run {run}: frames {frames} -> {output} ({target.source})")
    converter.main(
        [str(target.raw), "-o", str(output), f"--frames={frames}", *target.args()]
    )


@main.command(
    context_settings={"ignore_unknown_options": True, "help_option_names": []},
    add_help_option=False,
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def rayonix2nxs(args: tuple[str, ...]) -> None:
    """Convert any Rayonix h5 file to NeXus (`pal rayonix2nxs --help`)."""
    from . import rayonix2nxs as converter

    converter.main(list(args))


@main.command()
@_config_option
@_central_option
@click.argument(
    "stage",
    type=click.Choice(
        [
            "characterise",
            "integrate",
            "reduce",
            "downstream",
            "xes",
            "xes_reduce",
            "xes_calibrate",
        ]
    ),
)
@click.argument("target")
def render(
    config_path: Path, visits_path: Path | None, stage: str, target: str
) -> None:
    """Print the job script for a target, e.g. `render integrate run:2362`."""
    from .jobs import render_script
    from .pipeline import Unresolvable, plan_for_target

    config, db = _load(config_path, visits_path)
    try:
        plan = plan_for_target(config, db, stage, target)
    except Unresolvable as e:
        raise click.ClickException(str(e)) from e
    click.echo(render_script(config, plan))


@main.command()
@_config_option
@click.argument("runs")
@click.option("--sample")
@click.option("--chip")
@click.option("--tags", help="Comma-separated; replaces existing tags.")
@click.option("--notes")
@click.option(
    "--clear",
    multiple=True,
    type=click.Choice(["sample", "chip", "tags", "notes"]),
)
@click.option("--who", default=None)
def annotate(config_path, runs, sample, chip, tags, notes, clear, who) -> None:
    """Set sample, chip, tags or notes on RUNS (e.g. 2362-2387,2400)."""
    config, db = _load(config_path)
    _unlocked(config)
    changes: dict = {}
    for field, value in (
        ("sample", sample),
        ("chip", chip),
        ("notes", notes),
    ):
        if value is not None:
            changes[field] = value
    if tags is not None:
        changes["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
    for field in clear:
        changes[field] = [] if field == "tags" else None
    if changes.get("sample") and changes["sample"] not in config.samples:
        raise click.ClickException(f"Unknown sample {changes['sample']!r}")
    run_list = _runs(runs)
    db.annotate(run_list, changes, who=who or "cli")
    click.echo(f"Annotated {len(run_list)} runs")


@main.command()
@_config_option
@click.argument("runs")
@click.option("--who", default="cli")
def confirm(config_path: Path, runs: str, who: str) -> None:
    """Confirm RUNS for processing. Runs with missing metadata are refused."""
    from .pipeline import Unresolvable, plan_integrate

    config, db = _load(config_path)
    _unlocked(config)
    ok, refused = [], {}
    for run in _runs(runs):
        try:
            plan_integrate(config, db, run)
            ok.append(run)
        except Unresolvable as e:
            refused[run] = str(e)
    db.confirm(ok, who)
    click.echo(f"Confirmed {len(ok)} runs")
    for run, why in refused.items():
        click.secho(f"  refused {run}: {why}", fg="red")


@main.command()
@_config_option
@_central_option
@click.argument(
    "stage",
    type=click.Choice(["integrate", "reduce", "downstream", "xes", "xes_reduce"]),
)
@click.option(
    "--yes", is_flag=True, help="Queue the jobs. Without this, only report the cost."
)
@click.option("--who", default="cli")
def reprocess(
    config_path: Path, visits_path: Path | None, stage: str, yes: bool, who: str
) -> None:
    """Show, then optionally queue, every stale target of STAGE."""
    from .pipeline import all_targets, target_state
    from .scheduler import Scheduler

    config, db = _load(config_path, visits_path)
    stale = [
        s
        for s in (
            target_state(config, db, stage, t) for t in all_targets(config, db)[stage]
        )
        if s.status == "stale"
    ]
    for s in stale:
        click.echo(f"  {s.target}: {s.detail}")
    click.echo(f"{len(stale)} stale {stage} targets")
    if yes and stale:
        outcome = Scheduler(config, db).request(stage, [s.target for s in stale], who)
        for target, result in outcome.items():
            click.echo(f"  {target}: {result}")


@main.command("export")
@_config_option
@click.argument("output", type=click.Path(path_type=Path, dir_okay=False))
def export_cmd(config_path: Path, output: Path) -> None:
    """Bundle the config, its database and the files it refers to into OUTPUT
    (.tar.gz), to carry the visit elsewhere with `pal import`.

    Geometry, masks, XES calibrations and the samples' pdb/mtz go in under
    refs/, with the config pointing at them. Raw data and processing output
    stay behind. Safe while the server runs."""
    from .bundle import BundleError, export_bundle

    config, _ = _load(config_path)
    try:
        result = export_bundle(config, output)
    except BundleError as e:
        raise click.ClickException(str(e)) from None
    counts = result.manifest["counts"]
    click.echo(
        f"Wrote {output}: {counts['runs']} runs, {len(result.refs)} referenced "
        f"files, {sum(counts['jobs'].values())} jobs"
    )
    for ref in result.missing:
        click.secho(
            f"warning: {ref.kind} {ref.key}: not found, left as {ref.original}",
            fg="yellow",
        )


def _detector_dirs(values: tuple[str, ...]) -> tuple[Path | None, dict[str, Path]]:
    """--raw-data DIR or DETECTOR=DIR, repeatable."""
    shared: Path | None = None
    per: dict[str, Path] = {}
    for value in values:
        name, sep, path = value.partition("=")
        if sep and "/" not in name:
            per[name] = Path(path)
        elif shared is None:
            shared = Path(value)
        else:
            raise click.BadParameter("give one --raw-data without a detector name")
    return shared, per


@main.command("import")
@click.argument("bundle", type=click.Path(path_type=Path, exists=True, dir_okay=False))
@click.argument("directory", type=click.Path(path_type=Path, file_okay=False))
@click.option(
    "--data-root",
    type=click.Path(path_type=Path, file_okay=False),
    help="Where the old visit root's data directories are now, in the same "
    "layout (e.g. raw_data/, raw_data_jf/ beneath it).",
)
@click.option(
    "--raw-data",
    "raw_data",
    multiple=True,
    metavar="[DETECTOR=]DIR",
    help="A data directory: for one detector, or for those that used "
    "visit.raw_data. Repeatable.",
)
@click.option(
    "--proc",
    type=click.Path(path_type=Path, file_okay=False),
    help="Where processing output goes [default: proc in DIRECTORY].",
)
@click.option(
    "--keep-jobs",
    is_flag=True,
    help="Keep the old jobs as history. Their outputs didn't come along, so "
    "their targets show as stale. By default they are dropped, and "
    "everything confirmed is processed afresh.",
)
@click.option(
    "--unfreeze",
    is_flag=True,
    help="Unmark the frozen runs, so they are processed too. By default they "
    "stay frozen, and out of their datasets until they have an integrate.",
)
def import_cmd(
    bundle: Path,
    directory: Path,
    data_root: Path | None,
    raw_data: tuple[str, ...],
    proc: Path | None,
    keep_jobs: bool,
    unfreeze: bool,
) -> None:
    """Unpack a `pal export` BUNDLE into DIRECTORY (new or empty) as a visit:
    its config and database, pointed at the data's new place.

    Data directories not given stay where the bundle says they were."""
    from .bundle import BundleError, import_bundle

    shared, per = _detector_dirs(raw_data)
    try:
        result = import_bundle(
            bundle,
            directory,
            data_root=data_root,
            raw_data=shared,
            detector_data=per,
            proc=proc,
            keep_jobs=keep_jobs,
            unfreeze=unfreeze,
        )
    except BundleError as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"Imported {result.manifest['visit']} into {result.directory}")
    for det, (old, new) in result.data.items():
        moved = "" if old != new else " (unchanged)"
        click.echo(f"  {det}: {new}{moved}")
    click.echo(f"  {result.files_moved} file paths moved")
    if keep_jobs:
        click.echo("  old jobs kept")
    else:
        click.echo(f"  {result.jobs_dropped} old jobs dropped")
    if result.unfrozen:
        click.echo(f"  {result.unfrozen} frozen runs unfrozen")
    if result.checklist:
        click.secho("Check before serving:", bold=True)
        for item in result.checklist:
            click.secho(f"  - {item}", fg="yellow")
    click.echo(f"Then: pal serve -c {result.config}")


@main.command()
@click.argument("directory", type=click.Path(path_type=Path))
@click.option("--runs", default="1-6", show_default=True)
def demo(directory: Path, runs: str) -> None:
    """Create a synthetic visit and config in DIRECTORY to try pal out.

    The data is noise, so processing fails: use `--backend dry-run` to explore,
    or point the config at real data."""
    from .synthetic import make_demo_visit

    run_list = _runs(runs)
    visit = directory / "visit"
    make_demo_visit(visit, run_list)
    config_text = (Path(__file__).parent / "example_config.yaml").read_text()
    config_text = config_text.replace(
        "/pal/data/orville/ue_EXAMPLE_SFX/00:00:00", str(visit.resolve())
    )
    (directory / "pal.yaml").write_text(config_text)
    click.echo(f"Wrote {len(run_list)} synthetic runs to {visit}")
    click.echo(f"Try: pal -v serve -c {directory / 'pal.yaml'} --backend dry-run")


@main.command("example-config")
def example_config() -> None:
    """Print a commented example config."""
    click.echo((Path(__file__).parent / "example_config.yaml").read_text())


@main.command()
@_config_option
@click.argument("out", type=click.Path(path_type=Path))
def fixtures(config_path: Path, out: Path) -> None:
    """Write DCServer-compatible JSON responses, for ssx-live's contract test."""
    from . import dcserver

    config, db = _load(config_path)
    out.mkdir(parents=True, exist_ok=True)
    rows = db.runs()
    if not rows:
        raise click.ClickException("No runs in the database to build fixtures from")
    documents = {
        "visit_current.json": [dcserver.session_json(config, db)],
        "visit.json": dcserver.session_json(config, db),
        "visit_dc.json": [dcserver.collection_json(config, db, r) for r in rows],
        "visit_proteins.json": [
            dcserver.protein_json(config, k, with_crystals=True)
            for k in sorted(config.samples)
        ],
        "dc.json": dcserver.collection_json(config, db, rows[-1]),
    }

    # RabbitMQ messages, from real results when there are any
    from .publish import Publisher

    publisher = Publisher(config, db)
    messages = []
    for job in db.jobs(stage="integrate", states=("done",)):
        hitfind = job["inputs"].get("context", {}).get("hitfind_dir")
        if hitfind and (Path(hitfind) / "pia.json").is_file():
            run = int(job["target"].split(":", 1)[1])
            messages = publisher.messages_for_results(run, Path(hitfind))
            break
    if not messages:
        click.secho("No processed results: writing no message fixtures", fg="yellow")
    else:
        documents["messages.json"] = [
            {"routing_key": k, "body": b} for k, b in messages
        ]

    for name, doc in documents.items():
        (out / name).write_text(json.dumps(doc, indent=2))
    click.echo(f"Wrote {len(documents)} fixtures to {out}")


# Logging in: the files the server file's `auth` section names


def _server_option(f):
    return click.option(
        "--visits",
        "visits_path",
        envvar="PAL_VISITS",
        required=True,
        type=click.Path(path_type=Path, dir_okay=False),
        help="The server's visits file (or set PAL_VISITS), whose auth "
        "section says where the file is.",
    )(f)


def _new_password(prompt: str = "Password") -> str:
    password = click.prompt(prompt, hide_input=True, confirmation_prompt=True)
    if len(password) < 8:
        raise click.ClickException("Use at least 8 characters")
    return password


@main.group("auth")
def auth_group() -> None:
    """The shared password (auth.mode: password)."""


@auth_group.command("set-password")
@_server_option
def set_password(visits_path: Path) -> None:
    """Set the shared password. Everyone logged in with the old one is logged
    out."""
    from .auth import hash_password, write_private

    spec = _load_visits(visits_path)
    write_private(spec.auth.password_file, hash_password(_new_password()) + "\n")
    click.echo(f"Wrote {spec.auth.password_file}")
    if spec.auth.mode != "password":
        click.secho(
            f"auth.mode is {spec.auth.mode}: the password is only used in "
            "mode password",
            fg="yellow",
        )


@main.group("user")
def user_group() -> None:
    """Local users (auth.mode: users)."""


def _users(visits_path: Path):
    from .auth import read_users

    spec = _load_visits(visits_path)
    path = spec.auth.users_file
    return path, read_users(path if path.exists() else None)


@user_group.command("add")
@_server_option
@click.argument("username")
@click.option("--display", help="Their name as shown in the header.")
@click.option("--group", "groups", multiple=True, help="A group, for @group lists.")
def user_add(
    visits_path: Path, username: str, display: str | None, groups: tuple[str, ...]
) -> None:
    """Add a user, asking for their password."""
    from .auth import User, hash_password, write_users

    path, users = _users(visits_path)
    if username in users:
        raise click.ClickException(
            f"{username} already exists: use `pal user passwd` to change the password"
        )
    if not username.strip() or username.startswith(("@", "token:")):
        raise click.ClickException(f"{username!r} can't be a username")
    users[username] = User(
        hash=hash_password(_new_password()), name=display, groups=list(groups)
    )
    write_users(path, users)
    click.echo(f"Added {username} to {path}")


@user_group.command("passwd")
@_server_option
@click.argument("username")
def user_passwd(visits_path: Path, username: str) -> None:
    """Change a user's password (which logs them out everywhere)."""
    from .auth import hash_password, write_users

    path, users = _users(visits_path)
    if username not in users:
        raise click.ClickException(f"No user {username} in {path}")
    users[username].hash = hash_password(_new_password())
    write_users(path, users)
    click.echo(f"Changed {username}'s password")


@user_group.command("remove")
@_server_option
@click.argument("username")
def user_remove(visits_path: Path, username: str) -> None:
    """Remove a user (which logs them out everywhere)."""
    from .auth import write_users

    path, users = _users(visits_path)
    if users.pop(username, None) is None:
        raise click.ClickException(f"No user {username} in {path}")
    write_users(path, users)
    click.echo(f"Removed {username}")


@user_group.command("list")
@_server_option
def user_list(visits_path: Path) -> None:
    """List the users."""
    _, users = _users(visits_path)
    for name, user in sorted(users.items()):
        extra = f" ({user.name})" if user.name else ""
        groups = f" [{', '.join(user.groups)}]" if user.groups else ""
        click.echo(f"{name}{extra}{groups}")


@main.group("token")
def token_group() -> None:
    """API tokens, for ssx-live and scripts (Authorization: Bearer ...)."""


def _tokens(visits_path: Path):
    from .auth import read_tokens

    spec = _load_visits(visits_path)
    path = spec.auth.tokens_file
    return path, read_tokens(path if path.exists() else None)


@token_group.command("create")
@_server_option
@click.argument("name")
@click.option(
    "--visit",
    "visit_names",
    multiple=True,
    help="A visit it may use (repeat for more); every visit if not given.",
)
@click.option("--role", type=click.Choice(["view", "edit"]), default="view")
def token_create(
    visits_path: Path, name: str, visit_names: tuple[str, ...], role: str
) -> None:
    """Make a token and print it, once: only its hash is kept."""
    from .auth import Token, new_token, token_hash, write_tokens

    path, tokens = _tokens(visits_path)
    if name in tokens:
        raise click.ClickException(f"There is already a token {name}: revoke it first")
    token = new_token()
    tokens[name] = Token(
        sha256=token_hash(token),
        visits=list(visit_names) or None,
        role=cast("Literal['view', 'edit']", role),
        created=time.time(),
    )
    write_tokens(path, tokens)
    click.echo(token)
    click.echo(
        f"Token {name} ({role} on {', '.join(visit_names) or 'every visit'}); "
        "it won't be shown again",
        err=True,
    )


@token_group.command("list")
@_server_option
def token_list(visits_path: Path) -> None:
    """List the tokens (not their values, which aren't kept)."""
    _, tokens = _tokens(visits_path)
    for name, token in sorted(tokens.items()):
        made = time.strftime("%Y-%m-%d %H:%M", time.localtime(token.created))
        visits = ", ".join(token.visits) if token.visits else "every visit"
        click.echo(f"{name}: {token.role} on {visits}, made {made}")


@token_group.command("revoke")
@_server_option
@click.argument("name")
def token_revoke(visits_path: Path, name: str) -> None:
    """Revoke a token."""
    from .auth import write_tokens

    path, tokens = _tokens(visits_path)
    if tokens.pop(name, None) is None:
        raise click.ClickException(f"No token {name} in {path}")
    write_tokens(path, tokens)
    click.echo(f"Revoked {name}")


if __name__ == "__main__":
    main()
