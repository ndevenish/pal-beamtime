"""Find data files and decide when each run is completely transferred.

Only `stat` is used until a file has stopped changing; HDF5 files are opened
only after that, and never with file locking.

At PAL a periodic rsync can copy a run while the detector is still writing it,
leaving a snapshot at the real name that is stable for many minutes before the
complete file replaces it. HDF5's superblock tells the two apart: a snapshot
still has the "open for writing" flag set and an end-of-file address that
isn't its size.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Config, DetectorConfig
from .db import Database

logger = logging.getLogger(__name__)


@dataclass
class ContentCheck:
    n_frames: int | None
    expected_frames: int | None
    error: str | None = None
    # How far n_frames may be from expected_frames
    tolerance: int = 0

    @property
    def ok(self) -> bool:
        if self.error:
            return False
        if self.expected_frames is not None and (
            self.n_frames is None
            or abs(self.n_frames - self.expected_frames) > self.tolerance
        ):
            return False
        return True


HDF5_SIGNATURE = b"\x89HDF\r\n\x1a\n"


def hdf5_write_state(path: Path) -> str | None:
    """None if the HDF5 file was closed by its writer and is all present;
    otherwise why not. Reads only the superblock at the start of the file."""
    try:
        with path.open("rb") as f:
            head = f.read(96)
            size = f.seek(0, 2)
    except OSError as e:
        return f"{type(e).__name__}: {e}"
    if head[:8] != HDF5_SIGNATURE:
        return "no HDF5 signature"
    version = head[8]
    if version in (0, 1):
        size_of_offsets = head[13]
        eof_at = (24 if version == 0 else 28) + 2 * size_of_offsets
        flags = int.from_bytes(head[20:24], "little")
    elif version in (2, 3):
        size_of_offsets = head[9]
        eof_at = 12 + 2 * size_of_offsets
        flags = head[11]
    else:
        return f"unknown HDF5 superblock version {version}"
    raw = head[eof_at : eof_at + size_of_offsets]
    if len(raw) < size_of_offsets:
        return "HDF5 superblock incomplete"
    # Bit 0: open for writing. Set in v0 superblocks too by the PAL writer.
    if flags & 0x1:
        return "HDF5 file still open for writing (a copy taken mid-run)"
    eof = int.from_bytes(raw, "little")
    if eof != size:
        return f"HDF5 end of file at {eof} bytes but the file has {size}"
    return None


def check_rayonix_h5(
    path: Path, run: int, expected_frames_path: str | None
) -> ContentCheck:
    """Open a PAL Rayonix h5 and check its image stack is readable."""
    import h5py  # imported late so HDF5_USE_FILE_LOCKING is already set

    try:
        with h5py.File(path, "r") as handle:
            groups = [k for k in handle.keys() if k.startswith("R") and k[1:].isdigit()]
            if len(groups) != 1:
                return ContentCheck(
                    None, None, f"expected one R#### group, found {groups}"
                )
            data = handle[groups[0]]["scan_dat/raymx_data"]
            n_frames = int(data.shape[0])
            if n_frames == 0:
                return ContentCheck(0, None, "no frames")
            # Read the final frame: fails if the end of the file is missing
            data[n_frames - 1]
            expected = None
            if expected_frames_path:
                key = expected_frames_path.format(run=run)
                if key in handle:
                    expected = int(handle[key][()])
                else:
                    return ContentCheck(n_frames, None, f"missing {key}")
            return ContentCheck(n_frames, expected)
    except Exception as e:  # noqa: BLE001 - any read failure means not ready yet
        return ContentCheck(None, None, f"{type(e).__name__}: {e}")


def check_jungfrau_h5(path: Path) -> ContentCheck:
    """Open a PAL Jungfrau h5 (one module) and check its frames are readable."""
    import h5py  # imported late so HDF5_USE_FILE_LOCKING is already set

    try:
        with h5py.File(path, "r") as handle:
            groups = [k for k in handle.keys() if k.startswith("R") and k[1:].isdigit()]
            if len(groups) != 1:
                return ContentCheck(
                    None, None, f"expected one R#### group, found {groups}"
                )
            modules = list(handle[groups[0]]["scan_dat"].keys())
            if len(modules) != 1:
                return ContentCheck(None, None, f"expected one module, found {modules}")
            data = handle[groups[0]]["scan_dat"][modules[0]]["data"]
            n_frames = int(data.shape[0])
            if n_frames == 0:
                return ContentCheck(0, None, "no frames")
            data[n_frames - 1]
            return ContentCheck(n_frames, None)
    except Exception as e:  # noqa: BLE001 - any read failure means not ready yet
        return ContentCheck(None, None, f"{type(e).__name__}: {e}")


class Watcher:
    def __init__(self, config: Config, db: Database, clock=time.time):
        self.config = config
        self.db = db
        self.clock = clock
        self._regexes = {
            name: re.compile(det.run_regex) for name, det in config.detectors.items()
        }

    def discover(self) -> list[tuple[Path, int, str]]:
        """All matching files as (path, run, detector)."""
        found: list[tuple[Path, int, str]] = []
        # A file belongs to the first detector that matches it
        claimed: set[Path] = set()
        for name, det in self.config.detectors.items():
            root = self.config.detector_path(name)
            if not root.is_dir():
                continue
            for path in sorted(root.glob(det.glob)):
                if path in claimed or not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                match = self._regexes[name].search(rel)
                if not match:
                    continue
                claimed.add(path)
                found.append((path, int(match.group("run")), name))
        return found

    def scan(self) -> dict[str, int]:
        """One pass: record stats, update file and run readiness."""
        now = self.clock()
        files = self.discover()
        for path, run, detector in files:
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            self.db.upsert_file(str(path), run, detector, st.st_size, st.st_mtime, now)
        newly_ready = self._update_readiness(now)
        return {"files": len(files), "newly_ready_runs": newly_ready}

    def _check_jungfrau(
        self, row: dict, rows: list[dict], quiet_for: float
    ) -> ContentCheck:
        """A Jungfrau file is expected to have its run's Rayonix frame count,
        within `jungfrau_frame_tolerance`. With no Rayonix file, or one that
        hasn't become ready in lone_stable_seconds, its own check is enough."""
        cfg = self.config.readiness
        check = check_jungfrau_h5(Path(row["path"]))
        if not check.ok:
            return check
        rayonix = [
            r for r in rows if self.config.detectors[r["detector"]].kind == "rayonix"
        ]
        if len(rayonix) != 1:
            return check
        if rayonix[0]["ready_at"] is None or rayonix[0]["n_frames"] is None:
            if quiet_for < cfg.lone_stable_seconds:
                check.error = "waiting for the Rayonix file's frame count"
            return check
        check.expected_frames = rayonix[0]["n_frames"]
        check.tolerance = cfg.jungfrau_frame_tolerance
        if not check.ok:
            check.error = (
                f"{check.n_frames} frames, but the Rayonix file has "
                f"{check.expected_frames}"
            )
        return check

    def _update_readiness(self, now: float) -> int:
        cfg = self.config.readiness
        max_run = self.db.max_run() or 0
        by_run: dict[int, list[dict]] = {}
        for row in self.db.files():
            by_run.setdefault(row["run"], []).append(row)

        newly_ready = 0
        runs = {r["run"]: r for r in self.db.runs()}
        for run, rows in by_run.items():
            later_run_exists = run < max_run
            # Rayonix first: a Jungfrau file is checked against its frame count
            rows.sort(
                key=lambda r: self.config.detectors[r["detector"]].kind != "rayonix"
            )
            for row in rows:
                if row["ready_at"] is not None:
                    continue
                quiet_for = now - row["last_change"]
                if quiet_for < cfg.stable_seconds:
                    continue
                det: DetectorConfig = self.config.detectors[row["detector"]]
                if det.kind in ("rayonix", "jungfrau") and cfg.content_check:
                    # The superblock says directly whether the writer finished,
                    # so the newest run needn't wait lone_stable_seconds
                    error = hdf5_write_state(Path(row["path"]))
                    check = None
                    if error is None:
                        if det.kind == "rayonix":
                            check = check_rayonix_h5(
                                Path(row["path"]), run, cfg.expected_frames_path
                            )
                        else:
                            check = self._check_jungfrau(row, rows, quiet_for)
                        if not check.ok:
                            error = check.error or (
                                f"{check.n_frames} of {check.expected_frames} frames"
                            )
                    if error is not None:
                        if error != row["check_error"]:
                            logger.info("Not ready: %s: %s", row["path"], error)
                            self.db.mark_file(
                                row["path"],
                                ready_at=None,
                                n_frames=check.n_frames if check else None,
                                expected_frames=check.expected_frames
                                if check
                                else None,
                                check_error=error,
                            )
                        continue
                    assert check is not None
                    self.db.mark_file(
                        row["path"],
                        ready_at=now,
                        n_frames=check.n_frames,
                        expected_frames=check.expected_frames,
                    )
                    row["n_frames"] = check.n_frames
                else:
                    if not later_run_exists and quiet_for < cfg.lone_stable_seconds:
                        continue
                    self.db.mark_file(row["path"], ready_at=now)
                row["ready_at"] = now

            process_rows = [
                r
                for r in rows
                if self.config.detectors[r["detector"]].role == "process"
            ]
            all_ready = bool(process_rows) and all(r["ready_at"] for r in process_rows)
            run_row = runs.get(run)
            if all_ready and run_row and run_row["ready_at"] is None:
                frames = [r.get("n_frames") for r in process_rows]
                n_frames = (
                    sum(f for f in frames if f) if any(frames) else len(process_rows)
                )
                self.db.set_run_ready(run, now, n_frames)
                newly_ready += 1
                logger.info("Run %d ready (%s frames)", run, n_frames)
        return newly_ready
