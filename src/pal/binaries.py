"""Private copies of programs that live in a build tree.

A program configured under a build directory (`.../target/<profile>/quicken`,
cargo's layout) is replaced by every rebuild, including under jobs running
it, and may be half-written mid-build. Jobs then run a copy instead: one per
distinct build, named by its content hash, made once the file has stopped
changing and checked to run (`--version`). Running jobs keep the copy they
started with, so development can carry on.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

# A build output must have been left alone this long before it is copied
SETTLE_SECONDS = 5.0


class NotReady(Exception):
    """The program is still changing (being built); try again later."""


class CopyFailed(Exception):
    """The copy doesn't run."""


def build_dir(path: Path) -> str | None:
    """The `target/<something>` directory `path` is in, as text, or None if
    it isn't under a directory named `target`."""
    parts = path.parts[:-1]
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1] == "target":
            return "/".join(parts[i - 1 : i + 1])
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


class Pinner:
    """Makes and reuses the copies, in `cache_dir`."""

    def __init__(self, cache_dir: Path, clock: Callable[[], float] = time.time) -> None:
        self.cache_dir = cache_dir
        self.clock = clock
        # (path, size, mtime_ns) -> content hash, so a build is hashed once
        self._hashes: dict[tuple[str, int, int], str] = {}

    def program(self, command: str) -> tuple[str, dict | None]:
        """What a job should run for `command`: a copy if it is under a
        build directory, with a record of it; else `command` itself and
        None. Raises NotReady or CopyFailed."""
        if "/" not in command:
            return command, None  # on PATH
        path = Path(command)
        where = build_dir(path)
        if where is None:
            return command, None
        copy, digest = self._pin(path, where)
        return str(copy), {"source": command, "copy": str(copy), "sha256": digest}

    def _pin(self, path: Path, where: str) -> tuple[Path, str]:
        try:
            st = path.stat()
        except FileNotFoundError as e:
            raise CopyFailed(f"{path} doesn't exist") from e
        if self.clock() - st.st_mtime < SETTLE_SECONDS:
            raise NotReady(f"{path} changed in the last {SETTLE_SECONDS:g} s")
        key = (str(path), st.st_size, st.st_mtime_ns)
        digest = self._hashes.get(key)
        if digest is None:
            digest = _sha256(path)
            after = path.stat()
            if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
                raise NotReady(f"{path} changed while being read")
            self._hashes[key] = digest
        copy = self.cache_dir / f"{path.name}-{digest[:16]}"
        if copy.is_file():
            logger.debug("Using %s, the copy of %s", copy, path)
            return copy, digest
        logger.info(
            "Copying %s to %s for jobs to run: it is under a build directory "
            "(%s), which a rebuild replaces, even under running jobs",
            path,
            copy,
            where,
        )
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = copy.with_name(f".{copy.name}.{os.getpid()}.tmp")
        try:
            shutil.copyfile(path, tmp)
            tmp.chmod(0o755)
            if _sha256(tmp) != digest:
                raise NotReady(f"{path} changed while being copied")
            result = subprocess.run(
                [str(tmp), "--version"], capture_output=True, text=True, timeout=60
            )
            if result.returncode != 0:
                raise CopyFailed(
                    f"the copy of {path} doesn't run (--version exit "
                    f"{result.returncode}): {result.stderr.strip()[-300:]}"
                )
            os.replace(tmp, copy)
        finally:
            tmp.unlink(missing_ok=True)
        return copy, digest
