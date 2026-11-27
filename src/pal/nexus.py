"""Making runs' .nxs files on the server, on demand.

pal makes each run's .nxs itself (see `pipeline.NexusTarget` for what goes in
it): for the image viewer, `pal nexus`, and before submitting a job that reads
it. A job script still makes its .nxs if it is missing, as a fallback, but
normally finds it already made. Making one takes a second or two, so the
scheduler asks for it in the background (`status`) and submits the job once
it exists, without holding up the server meanwhile.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from .pipeline import NexusTarget, write_nexus

logger = logging.getLogger(__name__)


class NexusError(Exception):
    pass


_locks: dict[Path, threading.Lock] = {}
_guard = threading.Lock()
# .nxs files that couldn't be made, keyed by the h5's mtime, so a failure
# isn't retried for every frame or tick
_failures: dict[tuple[Path, float], str] = {}
_pending: set[Path] = set()
_executor: ThreadPoolExecutor | None = None


def _failure_key(target: NexusTarget) -> tuple[Path, float]:
    try:
        return (target.nxs, target.raw.stat().st_mtime)
    except OSError as e:
        raise NexusError(f"Can't read {target.raw}: {e}") from e


def ensure(target: NexusTarget) -> Path:
    """The run's .nxs, made now if it is missing or older than the h5.
    Raises NexusError if it can't be made."""
    with _guard:
        lock = _locks.setdefault(target.nxs, threading.Lock())
    with lock:
        if target.current():
            return target.nxs
        key = _failure_key(target)
        if key in _failures:
            raise NexusError(_failures[key])
        logger.info(
            "Making %s (%s%s)",
            target.nxs,
            target.source,
            f": {' '.join(target.args())}" if target.args() else "",
        )
        try:
            write_nexus(target)
        except RuntimeError as e:
            _failures[key] = message = f"Can't make {target.nxs.name}: {e}"
            logger.warning(message)
            raise NexusError(message) from e
        return target.nxs


def _make(target: NexusTarget) -> None:
    try:
        ensure(target)
    except NexusError:
        pass  # recorded in _failures
    except Exception:  # noqa: BLE001
        logger.exception("Making %s", target.nxs)
    finally:
        with _guard:
            _pending.discard(target.nxs)


def status(
    target: NexusTarget, background: bool = True
) -> tuple[Literal["ready", "making", "failed"], str]:
    """Whether the run's .nxs is ready, starting to make it if not: in a
    worker thread if `background`, else here. The message says why it failed."""
    if target.current():
        return "ready", ""
    try:
        key = _failure_key(target)
    except NexusError as e:
        return "failed", str(e)
    if key in _failures:
        return "failed", _failures[key]
    if not background:
        try:
            ensure(target)
            return "ready", ""
        except NexusError as e:
            return "failed", str(e)
    global _executor
    with _guard:
        if target.nxs not in _pending:
            _pending.add(target.nxs)
            if _executor is None:
                _executor = ThreadPoolExecutor(2, thread_name_prefix="nexus")
            _executor.submit(_make, target)
    return "making", ""
