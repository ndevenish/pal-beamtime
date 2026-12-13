"""Moving a visit's analysis to another place: `pal export` / `pal import`.

A bundle is a .tar.gz of what people decided, not what was computed: the
config, a copy of the database, and the files the config refers to
(geometry, masks, XES calibrations, the samples' pdb/mtz) under `refs/`, with
the config rewritten to point at them relatively. Raw data and processing
output stay behind: the raw data is copied separately, and processing is
rerun at the other end.

The export loses nothing (the database goes in as it is, with a manifest of
where things were). The import decides what to keep: it points the config at
the new data directories and rewrites the database's file paths to match,
and by default drops the old jobs, whose outputs didn't come along, so
everything confirmed runs again. The exception is XES calibrations
(KEPT_STAGES): their workdirs and the proc/calibration/ copies the config
uses travel in the bundle's proc/, and their jobs stay, so the XES
calibration page still links each to its foil run. Frozen runs stay frozen
unless asked.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .config import FROZEN, Config, config_from_text
from .config_edit import dump_doc, load_doc
from .db import ACTIVE_STATES, Database
from .version import version

FORMAT = 1
MANIFEST = "manifest.json"
CONFIG = "pal.yaml"
DATABASE = "pal.sqlite"
REFS = "refs"
PROC = "proc"

# Jobs whose workdirs go into the bundle and stay in the database: XES
# calibrations, which the config's xes.calibration points at (by the copies
# in proc/calibration/, named after the job), never go stale, and can't be
# remade the same way at the other end.
KEPT_STAGES = ("xes_calibrate",)


class BundleError(Exception):
    pass


# Export


@dataclass
class Ref:
    kind: str  # geometry, mask, xes_calibration, pdb, mtz
    key: str  # the run range, or the sample
    original: str
    bundled: str | None  # relative to the bundle's root; None if missing


@dataclass
class Exported:
    path: Path
    refs: list[Ref]
    manifest: dict[str, Any]

    @property
    def missing(self) -> list[Ref]:
        return [r for r in self.refs if r.bundled is None]


def _references(config: Config) -> list[tuple[str, str, Path]]:
    out: list[tuple[str, str, Path]] = []
    for kind, table in (
        ("geometry", config.geometry),
        ("mask", config.mask),
        ("xes_calibration", config.xes.calibration),
    ):
        out.extend((kind, key, path) for key, path in table.items())
    for key, sample in config.samples.items():
        for attr in ("pdb", "mtz"):
            path = getattr(sample, attr)
            if path is not None:
                out.append((attr, key, path))
    return out


def _set_entry(table: Any, key: str, value: str) -> None:
    """table[key] = value, for the key as the file spells it (a run range
    may be read as a number)."""
    for k in table:
        if str(k) == key:
            table[k] = value
            return
    raise BundleError(f"No {key!r} in the config file")  # pragma: no cover


def _bundled_name(kind: str, path: Path, taken: dict[str, Path], proc: Path) -> str:
    """refs/<kind>/<file name>, the name kept unless another file already has
    it; an XES calibration copied into proc/calibration/ (as the XES
    calibration page applies them, named after their job) stays there, as
    proc/calibration/<name>, so the page still knows it as that job's."""
    if kind == "xes_calibration" and path.parent == proc / "calibration":
        name = f"{PROC}/calibration/{path.name}"
        taken[name] = path
        return name
    folder = "samples" if kind in ("pdb", "mtz") else kind
    name = f"{REFS}/{folder}/{path.name}"
    n = 1
    while name in taken and taken[name] != path:
        n += 1
        name = f"{REFS}/{folder}/{path.stem}-{n}{path.suffix}"
    taken[name] = path
    return name


def _backup_database(source: Path, target: Path) -> None:
    """A consistent copy, even while a server is writing to it."""
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _counts(db_path: Path) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:

        def one(sql: str) -> int:
            return int(conn.execute(sql).fetchone()[0])

        return {
            "runs": one("SELECT COUNT(*) FROM runs"),
            "confirmed": one(
                "SELECT COUNT(*) FROM runs WHERE confirmed_at IS NOT NULL"
            ),
            "files": one("SELECT COUNT(*) FROM files"),
            "jobs": dict(
                conn.execute(
                    "SELECT stage, COUNT(*) FROM jobs GROUP BY stage"
                ).fetchall()
            ),
            "marks": dict(
                conn.execute(
                    "SELECT mark, COUNT(*) FROM runs WHERE mark IS NOT NULL GROUP BY mark"
                ).fetchall()
            ),
        }
    finally:
        conn.close()


def export_bundle(config: Config, output: Path) -> Exported:
    """Write `config`'s visit as a bundle at `output`."""
    if config.source is None:
        raise BundleError("The config has no file to export")
    db_path = config.db_path()
    if not db_path.is_file():
        raise BundleError(f"No database at {db_path}")
    doc = load_doc(config.source.read_text())
    name = config.visit.name

    refs: list[Ref] = []
    taken: dict[str, Path] = {}
    with tempfile.TemporaryDirectory(prefix="pal-export-") as tmp:
        root = Path(tmp) / name
        root.mkdir()
        for kind, key, path in _references(config):
            if not path.is_file():
                refs.append(Ref(kind, key, str(path), None))
                continue
            bundled = _bundled_name(kind, path, taken, config.visit.proc_path())
            target = root / bundled
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
            refs.append(Ref(kind, key, str(path), bundled))
            if kind in ("pdb", "mtz"):
                _set_entry(doc["samples"][key], kind, bundled)
            elif kind == "xes_calibration":
                _set_entry(doc["xes"]["calibration"], key, bundled)
            else:
                _set_entry(doc[kind], key, bundled)
        doc.setdefault("server", {})["db"] = DATABASE
        (root / CONFIG).write_text(dump_doc(doc))
        _backup_database(db_path, root / DATABASE)
        kept = _copy_kept_jobs(root / DATABASE, config.visit.proc_path(), root / PROC)

        manifest: dict[str, Any] = {
            "format": FORMAT,
            "pal_version": version(),
            "created": time.time(),
            "visit": name,
            "config": str(config.source),
            "database": str(db_path),
            "root": str(config.visit.root),
            "proc": str(config.visit.proc_path()),
            # Each detector's data directory, which the database's file paths
            # are under, and where it was relative to visit.root (None: set
            # absolute, outside it)
            "detectors": {
                det: {
                    "path": str(config.detector_path(det)),
                    "relative": _relative_to(
                        config.detector_path(det), config.visit.root
                    ),
                }
                for det in config.detectors
            },
            "refs": [r.__dict__ for r in refs],
            # Job id: its workdir under proc/, in the bundle and at the other end
            "kept_jobs": kept,
            "counts": _counts(root / DATABASE),
        }
        (root / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")

        output.parent.mkdir(parents=True, exist_ok=True)
        partial = output.with_name(output.name + ".partial")
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(root, arcname=name)
        partial.replace(output)
    return Exported(output, refs, manifest)


def _copy_kept_jobs(db_path: Path, proc: Path, target: Path) -> dict[str, str]:
    """Copy the finished KEPT_STAGES jobs' workdirs that are under `proc` to
    the same place under `target`."""
    marks = ",".join("?" * len(KEPT_STAGES))
    states = ",".join("?" * len(ACTIVE_STATES))
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            f"SELECT id, workdir FROM jobs WHERE stage IN ({marks}) "
            f"AND state NOT IN ({states})",
            (*KEPT_STAGES, *ACTIVE_STATES),
        ).fetchall()
    finally:
        conn.close()
    kept: dict[str, str] = {}
    for job_id, workdir in rows:
        rel = _relative_to(Path(workdir), proc)
        if rel is None or not Path(workdir).is_dir():
            continue
        shutil.copytree(workdir, target / rel, symlinks=True, dirs_exist_ok=True)
        kept[str(job_id)] = rel
    return kept


def _relative_to(path: Path, base: Path) -> str | None:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return None


# Import


@dataclass
class Imported:
    directory: Path
    config: Path
    data: dict[str, tuple[str, str]]  # detector: (old, new directory)
    files_moved: int
    jobs_dropped: int
    frozen: int
    unfrozen: int
    manifest: dict[str, Any]
    checklist: list[str] = field(default_factory=list)


def read_manifest(bundle: Path) -> dict[str, Any]:
    with tarfile.open(bundle, "r:gz") as tar:
        for member in tar.getmembers():
            parts = PurePosixPath(member.name).parts
            if len(parts) == 2 and parts[1] == MANIFEST:
                f = tar.extractfile(member)
                if f is not None:
                    return json.load(f)
    raise BundleError(f"{bundle} is not a pal bundle (no {MANIFEST})")


def _extract(bundle: Path, directory: Path) -> None:
    """The bundle's one top folder's contents into `directory`."""
    with tempfile.TemporaryDirectory(prefix="pal-import-", dir=directory.parent) as tmp:
        with tarfile.open(bundle, "r:gz") as tar:
            tar.extractall(tmp, filter="data")
        tops = list(Path(tmp).iterdir())
        if len(tops) != 1 or not (tops[0] / MANIFEST).is_file():
            raise BundleError(f"{bundle} is not a pal bundle")
        directory.mkdir(exist_ok=True)
        for item in tops[0].iterdir():
            item.rename(directory / item.name)


def import_bundle(
    bundle: Path,
    directory: Path,
    *,
    data_root: Path | None = None,
    raw_data: Path | None = None,
    detector_data: dict[str, Path] | None = None,
    proc: Path | None = None,
    keep_jobs: bool = False,
    unfreeze: bool = False,
) -> Imported:
    """Unpack `bundle` into `directory` (new, or empty) as a working visit.

    The analysis folder becomes visit.root, with processing under `proc`
    (default `proc` in it). Data directories: `detector_data` for a detector,
    else `raw_data` for those that used visit.raw_data, else, with
    `data_root`, the same place relative to it as they were to the old
    visit.root; otherwise they stay where they were, as absolute paths."""
    manifest = read_manifest(bundle)
    if manifest.get("format") != FORMAT:
        raise BundleError(f"Bundle format {manifest.get('format')} isn't {FORMAT}")
    directory = directory.expanduser().absolute()
    if directory.exists() and any(directory.iterdir()):
        raise BundleError(f"{directory} isn't empty")
    detector_data = detector_data or {}
    unknown = set(detector_data) - set(manifest["detectors"])
    if unknown:
        raise BundleError(f"No detector {', '.join(sorted(unknown))} in the bundle")
    directory.parent.mkdir(parents=True, exist_ok=True)
    _extract(bundle, directory)

    config_path = directory / CONFIG
    doc = load_doc(config_path.read_text())
    visit = doc["visit"]
    detectors = doc.get("detectors") or {}

    def new_dir(det: str) -> Path:
        info = manifest["detectors"][det]
        if det in detector_data:
            return detector_data[det].expanduser().absolute()
        own = (detectors.get(det) or {}).get("raw_data") is not None
        if raw_data is not None and not own:
            return raw_data.expanduser().absolute()
        if data_root is not None and info["relative"] is not None:
            return data_root.expanduser().absolute() / info["relative"]
        return Path(info["path"])

    data = {
        det: (manifest["detectors"][det]["path"], str(new_dir(det)))
        for det in detectors
    }
    # visit.root is the analysis folder; the data directories are absolute
    visit["root"] = "."
    shared = [
        new
        for det, (_, new) in data.items()
        if not (detectors[det] or {}).get("raw_data")
    ]
    if shared:
        visit["raw_data"] = shared[0]
    elif raw_data is not None:
        visit["raw_data"] = str(raw_data.expanduser().absolute())
    for det, (_, new) in data.items():
        entry = detectors[det]
        if entry.get("raw_data") is not None or (shared and new != shared[0]):
            entry["raw_data"] = new
    visit["proc"] = str(proc.expanduser().absolute()) if proc else PROC
    if proc is not None:
        new_proc = proc.expanduser().absolute()
        _merge_proc(directory / PROC, new_proc)
        table = (doc.get("xes") or {}).get("calibration") or {}
        for key, value in table.items():
            if str(value).startswith(f"{PROC}/"):
                table[key] = str(new_proc / str(value)[len(PROC) + 1 :])
    config_path.write_text(dump_doc(doc))
    config = config_from_text(config_path.read_text(), config_path)

    db = Database(config.db_path())
    moved = _move_files(db, data)
    kept = {int(i): rel for i, rel in manifest.get("kept_jobs", {}).items()}
    dropped = 0 if keep_jobs else _drop_jobs(db, set(kept))
    _repoint_jobs(db, kept, config.visit.proc_path())
    frozen = [r["run"] for r in db.runs() if r["mark"] == FROZEN]
    unfrozen = db.set_mark(frozen, None, who="pal import") if unfreeze else 0

    return Imported(
        directory=directory,
        config=config_path,
        data=data,
        files_moved=moved,
        jobs_dropped=dropped,
        frozen=len(frozen),
        unfrozen=unfrozen,
        manifest=manifest,
        checklist=checklist(config, keep_jobs=keep_jobs, frozen=len(frozen) - unfrozen),
    )


def _move_files(db: Database, data: dict[str, tuple[str, str]]) -> int:
    """Repoint the files' paths from each detector's old directory to its
    new one."""
    moved = 0
    with db.connect() as conn:
        for det, (old, new) in data.items():
            if old == new:
                continue
            prefix = old.rstrip("/") + "/"
            rows = conn.execute(
                "SELECT path FROM files WHERE detector=? AND substr(path, 1, ?)=?",
                (det, len(prefix), prefix),
            ).fetchall()
            for (path,) in rows:
                moved_to = str(Path(new) / path[len(prefix) :])
                conn.execute("UPDATE files SET path=? WHERE path=?", (moved_to, path))
                conn.execute(
                    "UPDATE size_history SET path=? WHERE path=?", (moved_to, path)
                )
                moved += 1
        if moved:
            db.bump(conn)
    return moved


def _merge_proc(source: Path, target: Path) -> None:
    """Move the bundle's proc/ (XES calibrations) into `target`."""
    if not source.is_dir():
        return
    for path in sorted(source.rglob("*")):
        if path.is_dir():
            continue
        dest = target / path.relative_to(source)
        if dest.exists():
            raise BundleError(f"{dest} is in the way")
    for path in sorted(source.rglob("*")):
        if not path.is_dir():
            dest = target / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(path, dest)
    shutil.rmtree(source)


def _drop_jobs(db: Database, keep: set[int]) -> int:
    """Forget the old results, but the jobs in `keep`. Job ids carry on from
    where they were (the tables are AUTOINCREMENT), so names that hold one
    (XES calibrations') never meet a new job of the same id."""
    with db.connect() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM jobs").fetchall()]
        drop = [i for i in ids if i not in keep]
        conn.executemany("DELETE FROM jobs WHERE id=?", [(i,) for i in drop])
        conn.executemany("DELETE FROM products WHERE job_id=?", [(i,) for i in drop])
        for table in ("published", "notifications"):
            conn.execute(f"DELETE FROM {table}")
        db.bump(conn)
    return len(drop)


def _repoint_jobs(db: Database, kept: dict[int, str], proc: Path) -> None:
    with db.connect() as conn:
        conn.executemany(
            "UPDATE jobs SET workdir=? WHERE id=?",
            [(str(proc / rel), job_id) for job_id, rel in kept.items()],
        )
        if kept:
            db.bump(conn)


def checklist(config: Config, *, keep_jobs: bool, frozen: int) -> list[str]:
    """What an import can't decide: settings that belong to the machine."""
    out: list[str] = []
    if config.software.setup.strip():
        out.append(
            f"software.setup sources this machine's software: {config.software.setup.strip()!r}"
        )
    for name, value in (
        ("software.quicken", config.software.quicken),
        ("xes.program", config.xes.program),
        ("software.dials_python", config.software.dials_python),
        ("software.pal_python", config.software.pal_python),
    ):
        if value and "/" in value:
            out.append(f"{name} is a path here: {value}")
    out.append(
        f"backend.kind is {config.backend.kind}: check its settings for this machine"
    )
    if config.nexus.location == "beside_raw":
        out.append(
            "nexus.location is beside_raw, which writes .nxs files into the raw "
            "data directories: use proc if they are read-only"
        )
    if config.features.rabbitmq.enabled:
        out.append(
            "features.rabbitmq is enabled: it publishes to this machine's broker"
        )
    if frozen:
        if keep_jobs:
            out.append(
                f"{frozen} frozen runs keep their old integrates, whose files "
                "weren't moved: their datasets' reduces will fail until they are there"
            )
        else:
            out.append(
                f"{frozen} frozen runs stay frozen with no integrate, so they are "
                "out of their datasets: unmark them on the Runs page to process "
                "them (or import with --unfreeze)"
            )
    if keep_jobs:
        out.append(
            "The old jobs were kept; their workdirs weren't moved, so they are "
            "stale: reprocess from the Stale page or `pal reprocess STAGE --yes`"
        )
    out.extend(config.file_warnings())
    return out
