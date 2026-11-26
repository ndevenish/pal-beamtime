#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["h5py>=3.10", "numpy>=1.26"]
# [tool.uv]
# no-build = true  # older wheels rather than source builds on old-glibc hosts
# ///
"""Watch for new data files and compare ways of telling when they're complete.

pal currently calls a file complete when its size and mtime haven't changed for
60 s (600 s for the newest run), then opens it and reads the last frame. This
script runs a set of cheaper or earlier signals every poll, logs every result
to JSONL, and summarises, per file and per probe, when the probe first said
"complete", whether it ever said so too early, and how that compares with
pal's rule.

Probes (each reports complete = true / false / null for "can't tell"):

  stat        size, mtime, allocated blocks, first hole (SEEK_HOLE). Never
              decides on its own; the summary derives pal's stability rule.
  superblock  reads the first bytes only: the EOF address HDF5 stored in the
              superblock equals the file size. Catches a sequential copy in
              progress without opening the file. v2/v3 superblocks also carry
              a "writer has it open" flag, reported as `write_open`.
  tail        reads the last 64 KiB: all zero means preallocated, not filled.
  h5open      h5py can open the file (HDF5 refuses truncated files).
  frames      opens it, finds the image dataset, reads the last frame, and
              compares the frame count with the expected count from
              `R####/header/scan_cmd` ("pulsescan N"). This is pal's content
              check plus an expected-frame count.
  partial     opens a possibly incomplete file anyway, through a file object
              that zero-pads it to the EOF in the superblock, and counts the
              frames whose chunks lie entirely within the bytes that have
              arrived (and before any hole). HDF5 writes the image chunk
              index near the end, so for a copied file this only finds
              frames late (~90% arrived).
  template    the same, but with frame byte offsets learned from a complete
              file (--template, or learned by `watch` from existing and newly
              completed files). The PAL Rayonix writer puts each frame at the
              same offset in every run, so frames can be read by offset as
              soon as their bytes arrive. Each newly completed file is checked
              against the layout and a mismatch is reported.

Commands:

  watch DIR...        poll for new or changing files and probe them
  probe FILE...       run every probe once and print the results
  summarise LOG       per-file report from a watch log
  simulate SRC DEST   write DEST from an existing SRC the way a transfer might
                      (copy, preallocated copy, write-then-rename, or HDF5
                      writer appending frames) to test the probes. h5write
                      uses h5py, so its layout differs from the real writer.

Needs only the standard library, numpy and h5py, declared inline (PEP 723),
so it runs standalone with:

  uv run scripts/arrival_probe.py watch /pal/data/dls/ue_261126_SFX/raw_data \\
      --log arrival.jsonl
  uv run scripts/arrival_probe.py summarise arrival.jsonl

`no-build` makes uv choose wheels only, so on an old-glibc host (the PAL
machine, CentOS 7) it picks older numpy/h5py releases instead of trying to
compile. That host's `env` is too old for the `-S` shebang, so use
`uv run scripts/arrival_probe.py` rather than running the file directly.

Files are opened read-only, without HDF5 file locking.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")

import h5py  # noqa: E402  (after the locking environment variable)
import numpy as np  # noqa: E402

HDF5_SIGNATURE = b"\x89HDF\r\n\x1a\n"
TAIL_BYTES = 64 * 1024
SCAN_CMD_RE = re.compile(r"(\d+)\s*$")

# pal's defaults (config.ReadinessConfig), for the comparison in the summary
PAL_STABLE_SECONDS = 60.0
PAL_LONE_STABLE_SECONDS = 600.0

PROBES = ["superblock", "tail", "h5open", "frames", "partial", "template"]


# --- probes -----------------------------------------------------------------


def probe_stat(path: Path) -> dict[str, Any]:
    st = path.stat()
    out: dict[str, Any] = {
        "size": st.st_size,
        "mtime": st.st_mtime,
        "ctime": st.st_ctime,
        "allocated": st.st_blocks * 512,
    }
    # The first hole: where a preallocated (sparse) file stops having data.
    # Lustre and NFS may not support SEEK_HOLE; then it reports the size.
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            out["first_hole"] = os.lseek(fd, 0, os.SEEK_HOLE)
        finally:
            os.close(fd)
    except OSError as e:
        out["first_hole"] = None
        out["hole_error"] = str(e)
    return out


def read_superblock(path: Path) -> dict[str, Any]:
    """Parse the stored EOF address (and status flags) from the superblock.

    Only a superblock at offset 0 is handled (no user block).
    """
    with path.open("rb") as f:
        head = f.read(96)
    if len(head) < 8 or head[:8] != HDF5_SIGNATURE:
        return {"error": "no HDF5 signature at offset 0"}
    version = head[8]
    if version in (0, 1):
        size_of_offsets = head[13]
        base = 24 if version == 0 else 28
        eof_at = base + 2 * size_of_offsets
        flags = int.from_bytes(head[20:24], "little")
    elif version in (2, 3):
        size_of_offsets = head[9]
        eof_at = 12 + 2 * size_of_offsets
        flags = head[11]
    else:
        return {"error": f"unknown superblock version {version}"}
    raw = head[eof_at : eof_at + size_of_offsets]
    if len(raw) < size_of_offsets:
        return {"version": version, "error": "superblock not yet written"}
    out: dict[str, Any] = {
        "version": version,
        "stored_eof": int.from_bytes(raw, "little"),
        "flags": flags,
    }
    if version >= 3:
        # bit 0: file open for writing; bit 2: open for SWMR writing
        out["write_open"] = bool(flags & 0x1)
        out["swmr_write"] = bool(flags & 0x4)
    return out


def probe_superblock(path: Path, size: int) -> dict[str, Any]:
    sb = read_superblock(path)
    if "stored_eof" not in sb:
        return {**sb, "complete": None if "error" in sb else False}
    complete = sb["stored_eof"] == size
    if sb.get("write_open"):
        complete = False
    return {**sb, "complete": complete}


def probe_tail(path: Path, size: int) -> dict[str, Any]:
    if size == 0:
        return {"complete": False, "nonzero": 0}
    with path.open("rb") as f:
        f.seek(max(0, size - TAIL_BYTES))
        tail = f.read()
    nonzero = int(np.count_nonzero(np.frombuffer(tail, dtype=np.uint8)))
    return {"complete": nonzero > 0, "nonzero": nonzero, "read": len(tail)}


def walk(group: h5py.Group) -> Iterator[h5py.Dataset]:
    """Every dataset below group, skipping anything that can't be read yet.

    h5py's visititems gives up on the first unreadable B-tree; in a partial
    file some group indexes haven't arrived while others have.
    """
    try:
        names = list(group.keys())
    except Exception:  # noqa: BLE001
        return
    for name in names:
        try:
            obj = group[name]
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, h5py.Dataset):
            yield obj
        elif isinstance(obj, h5py.Group):
            yield from walk(obj)


def find_image_dataset(handle: h5py.File) -> h5py.Dataset | None:
    """The largest 3D dataset: the image stack (raymx_data, JF data)."""
    best = [d for d in walk(handle) if d.ndim == 3]
    if not best:
        return None
    return max(best, key=lambda d: int(np.prod(d.shape[1:], dtype=np.int64)))


def expected_frames(handle: h5py.File, path_template: str | None, run: int | None):
    """Expected frame count, from a configured path or `*/header/scan_cmd`."""
    if path_template:
        key = path_template.format(run=run or 0)
        if key in handle:
            return int(handle[key][()]), key
        return None, f"missing {key}"
    for name in handle:
        key = f"{name}/header/scan_cmd"
        if key in handle:
            value = handle[key][()]
            text = value.decode() if isinstance(value, bytes) else str(value)
            match = SCAN_CMD_RE.search(text)
            if match:
                return int(match.group(1)), f"{key}={text!r}"
            return None, f"{key}={text!r} (no count)"
    return None, "no scan_cmd"


def probe_h5open(path: Path) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        with h5py.File(path, "r"):
            pass
    except Exception as e:  # noqa: BLE001 - any failure is a result
        return {"complete": False, "error": f"{type(e).__name__}: {e}"}
    return {"complete": True, "seconds": round(time.perf_counter() - start, 4)}


def probe_frames(path: Path, size: int, args: argparse.Namespace) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        with h5py.File(path, "r") as handle:
            data = find_image_dataset(handle)
            if data is None:
                return {"complete": None, "error": "no 3D dataset"}
            n = int(data.shape[0])
            out: dict[str, Any] = {"dataset": data.name, "n_frames": n}
            out["n_chunks"] = data.id.get_num_chunks() if data.chunks else None
            expected, source = expected_frames(
                handle, args.expected_frames_path, run_number(path)
            )
            out["expected"] = expected
            out["expected_source"] = source
            if n == 0:
                return {**out, "complete": False, "error": "no frames"}
            data[n - 1]  # fails if the end of the data is missing
            if data.chunks and n:
                info = data.id.get_chunk_info(out["n_chunks"] - 1)
                out["last_chunk_end"] = info.byte_offset + info.size
                if out["last_chunk_end"] > size:
                    return {**out, "complete": False, "error": "chunk beyond EOF"}
            out["seconds"] = round(time.perf_counter() - start, 4)
            if expected is not None:
                out["complete"] = n == expected
            else:
                out["complete"] = None if args.require_expected else True
            return out
    except Exception as e:  # noqa: BLE001
        return {"complete": False, "error": f"{type(e).__name__}: {e}"}


class PaddedFile(io.RawIOBase):
    """A read-only file that claims to be `length` bytes long.

    Reads beyond the real end return zeros, so HDF5 will open a file that is
    still arriving (it otherwise refuses one shorter than its stored EOF).
    """

    def __init__(self, path: Path, length: int):
        self._f = path.open("rb")
        self._length = length
        self._pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self._pos = offset
        elif whence == io.SEEK_CUR:
            self._pos += offset
        else:
            self._pos = self._length + offset
        return self._pos

    def tell(self) -> int:
        return self._pos

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        want = min(len(view), max(0, self._length - self._pos))
        self._f.seek(self._pos)
        got = self._f.readinto(view[:want]) or 0
        view[got:want] = b"\0" * (want - got)
        self._pos += want
        return want

    def close(self) -> None:
        self._f.close()
        super().close()


def probe_partial(
    path: Path, size: int, first_hole: int | None, args: argparse.Namespace
) -> dict[str, Any]:
    """How many frames are readable now, even if the file is incomplete."""
    sb = read_superblock(path)
    if "stored_eof" not in sb:
        return {"complete": None, "error": sb.get("error", "no superblock")}
    arrived = size if first_hole is None else min(size, first_hole)
    length = max(sb["stored_eof"], size)
    out: dict[str, Any] = {"arrived": arrived, "padded_to": length}
    start = time.perf_counter()
    try:
        with PaddedFile(path, length) as fobj, h5py.File(fobj, "r") as handle:
            data = find_image_dataset(handle)
            if data is None:
                return {**out, "complete": None, "error": "no 3D dataset"}
            n = int(data.shape[0])
            expected, _source = expected_frames(
                handle, args.expected_frames_path, run_number(path)
            )
            out.update(dataset=data.name, n_frames=n, expected=expected)
            if not data.chunks:
                return {**out, "complete": None, "error": "contiguous dataset"}
            readable = 0
            index_error = None
            for i in range(data.id.get_num_chunks()):
                try:
                    info = data.id.get_chunk_info(i)
                except Exception as e:  # noqa: BLE001 - index not arrived yet
                    index_error = f"chunk {i}: {type(e).__name__}: {e}"
                    break
                if info.byte_offset is None or info.byte_offset + info.size > arrived:
                    break
                readable = info.chunk_offset[0] + data.chunks[0]
            readable = min(readable, n)
            out["readable_frames"] = readable
            if index_error:
                out["index_error"] = index_error
            if readable:
                frame = data[readable - 1]
                out["last_readable_nonzero"] = bool(np.any(frame))
            out["seconds"] = round(time.perf_counter() - start, 4)
            target = expected if expected is not None else n
            out["complete"] = readable == target and arrived >= sb["stored_eof"]
            return out
    except Exception as e:  # noqa: BLE001
        return {**out, "complete": False, "error": f"{type(e).__name__}: {e}"}


RUN_GROUP_RE = re.compile(r"R\d+")


@dataclass
class Template:
    """Where each frame's chunk sits in a complete file from the same writer.

    The PAL Rayonix writer puts frame i at the same byte offset in every run
    (checked on runs 1-6 of ue_261126), so a complete file tells us where to
    find frames in one that is still arriving, without its chunk index (which
    HDF5 writes near the end of the file).
    """

    source: str
    dataset: str  # with the R#### group replaced by R*
    dtype: str
    chunk_shape: tuple[int, ...]
    chunks: list[tuple[int, int, int]]  # (first frame, byte offset, size)

    @property
    def n_frames(self) -> int:
        return self.chunks[-1][0] + self.chunk_shape[0] if self.chunks else 0


def learn_template(path: Path) -> Template | None:
    with h5py.File(path, "r") as handle:
        data = find_image_dataset(handle)
        if data is None or not data.chunks or data.compression:
            return None
        chunks = []
        for i in range(data.id.get_num_chunks()):
            info = data.id.get_chunk_info(i)
            chunks.append((info.chunk_offset[0], info.byte_offset, info.size))
        chunks.sort()
        return Template(
            source=str(path),
            dataset=RUN_GROUP_RE.sub("R*", data.name, count=1),
            dtype=data.dtype.str,
            chunk_shape=tuple(data.chunks),
            chunks=chunks,
        )


def template_matches(template: Template, other: Template) -> bool:
    """Whether other's chunks agree with template over the frames both have."""
    shared = min(len(template.chunks), len(other.chunks))
    return (
        template.dataset == other.dataset
        and template.chunk_shape == other.chunk_shape
        and template.chunks[:shared] == other.chunks[:shared]
    )


def probe_template(
    path: Path, size: int, first_hole: int | None, args: argparse.Namespace
) -> dict[str, Any]:
    """Frames readable now by byte offset, using a layout from a complete file."""
    templates: dict[str, Template] = args.templates
    if not templates:
        return {"complete": None, "error": "no template yet"}
    sb = read_superblock(path)
    if "stored_eof" not in sb:
        return {"complete": None, "error": sb.get("error", "no superblock")}
    arrived = size if first_hole is None else min(size, first_hole)
    # The dataset's name, shape and the expected count are in object headers
    # near the start of the file, so they can be read through the padding.
    try:
        with (
            PaddedFile(path, max(sb["stored_eof"], size)) as fobj,
            h5py.File(fobj, "r") as handle,
        ):
            groups = [g for g in handle if RUN_GROUP_RE.fullmatch(g)]
            for template in templates.values():
                names = [template.dataset.replace("R*", g, 1) for g in groups]
                name = next((n for n in names if n in handle), None)
                if name:
                    break
            else:
                return {"complete": None, "error": "no template for this file"}
            n = int(handle[name].shape[0])
            expected, _source = expected_frames(
                handle, args.expected_frames_path, run_number(path)
            )
    except Exception as e:  # noqa: BLE001
        return {"complete": None, "error": f"{type(e).__name__}: {e}"}
    target = expected if expected is not None else n
    readable = 0
    last = None
    for frame, offset, length in template.chunks:
        if frame >= target or offset + length > arrived:
            break
        readable = min(frame + template.chunk_shape[0], target)
        last = (offset, length)
    out: dict[str, Any] = {
        "template": template.source,
        "expected": expected,
        "n_frames": n,
        "readable_frames": readable,
        "arrived": arrived,
    }
    if last is not None:
        with path.open("rb") as f:
            f.seek(last[0])
            raw = f.read(last[1])
        frame_data = np.frombuffer(raw, dtype=template.dtype)
        # All zero would mean the bytes are allocated but not yet written
        out["last_readable_nonzero"] = bool(np.any(frame_data))
    if len(template.chunks) and target > template.n_frames:
        out["warning"] = f"template has only {template.n_frames} frames"
    out["complete"] = readable == target and arrived >= sb["stored_eof"]
    return out


def update_templates(path: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Learn a layout from a complete file; report if it disagrees with ours."""
    try:
        new = learn_template(path)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}
    if new is None:
        return {"error": "not a chunked, uncompressed image stack"}
    old = args.templates.get(new.dataset)
    out: dict[str, Any] = {"dataset": new.dataset, "n_frames": new.n_frames}
    if old is not None:
        out["matches"] = template_matches(old, new)
        out["previous"] = old.source
        if not out["matches"]:
            print(f"  template from {path} disagrees with {old.source}")
    if old is None or new.n_frames > old.n_frames or not out.get("matches", True):
        args.templates[new.dataset] = new
        out["learned"] = True
    return out


def run_number(path: Path) -> int | None:
    match = re.search(r"(\d+)", path.name)
    return int(match.group(1)) if match else None


def probe_all(path: Path, args: argparse.Namespace) -> dict[str, Any]:
    stat = probe_stat(path)
    size = stat["size"]
    result: dict[str, Any] = {"stat": stat}
    timings: dict[str, float] = {}
    for name in args.probes:
        start = time.perf_counter()
        try:
            if name == "superblock":
                result[name] = probe_superblock(path, size)
            elif name == "tail":
                result[name] = probe_tail(path, size)
            elif name == "h5open":
                result[name] = probe_h5open(path)
            elif name == "frames":
                result[name] = probe_frames(path, size, args)
            elif name == "partial":
                result[name] = probe_partial(path, size, stat["first_hole"], args)
            elif name == "template":
                result[name] = probe_template(path, size, stat["first_hole"], args)
        except FileNotFoundError:
            raise
        except Exception as e:  # noqa: BLE001 - keep the watcher going
            result[name] = {"complete": None, "error": f"{type(e).__name__}: {e}"}
        timings[name] = round(time.perf_counter() - start, 4)
    result["timings"] = timings
    return result


# --- watch ------------------------------------------------------------------


@dataclass
class Tracked:
    path: Path
    first_seen: float
    existing: bool
    size: int = -1
    mtime: float = -1.0
    last_change: float = 0.0
    settled_at: float | None = None
    last_line: str = ""
    complete_since: dict[str, float] = field(default_factory=dict)


def discover(dirs: list[Path], pattern: str) -> Iterator[Path]:
    for root in dirs:
        for path in sorted(root.glob(pattern)):
            if path.is_file():
                yield path


def short(result: dict[str, Any]) -> str:
    marks = {True: "Y", False: "-", None: "?"}
    parts = []
    for name in PROBES:
        if name in result:
            parts.append(f"{name}={marks[result[name].get('complete')]}")
    frames = result.get("frames", {})
    if "n_frames" in frames:
        parts.append(f"frames {frames['n_frames']}/{frames.get('expected')}")
    for name in ("partial", "template"):
        probe = result.get(name, {})
        if "readable_frames" in probe:
            parts.append(f"{name} {probe['readable_frames']}/{probe.get('expected')}")
    sb = result.get("superblock", {})
    if "stored_eof" in sb:
        parts.append(f"eof {result['stat']['size']}/{sb['stored_eof']}")
    return " ".join(parts)


def watch(args: argparse.Namespace) -> None:
    dirs = [Path(d) for d in args.dirs]
    log = Path(args.log).open("a", buffering=1)
    tracked: dict[Path, Tracked] = {}
    started = time.time()
    print(f"Watching {', '.join(map(str, dirs))} for {args.glob}; log {args.log}")
    first = True
    try:
        while True:
            now = time.time()
            for path in discover(dirs, args.glob):
                if path not in tracked:
                    if first and args.ignore_existing:
                        tracked[path] = Tracked(path, now, True, settled_at=now)
                        continue
                    tracked[path] = Tracked(path, now, first, last_change=now)
                    print(f"{fmt_time(now)} new {path}{' (existing)' if first else ''}")
                poll(tracked[path], now, args, log)
            first = False
            if args.duration and time.time() - started > args.duration:
                break
            time.sleep(max(0.0, args.interval - (time.time() - now)))
    except KeyboardInterrupt:
        pass
    finally:
        log.close()


def poll(t: Tracked, now: float, args: argparse.Namespace, log) -> None:
    try:
        st = t.path.stat()
    except FileNotFoundError:
        return
    changed = st.st_size != t.size or st.st_mtime != t.mtime
    if changed:
        if t.size >= 0:
            t.settled_at = None
        t.size, t.mtime, t.last_change = st.st_size, st.st_mtime, now
    if t.settled_at is not None:
        return
    try:
        result = probe_all(t.path, args)
    except FileNotFoundError:
        return
    record = {
        "t": now,
        "path": str(t.path),
        "existing": t.existing,
        "first_seen": t.first_seen,
        "last_change": t.last_change,
        **result,
    }
    line = short(result)
    if line != t.last_line or changed:
        print(f"{fmt_time(now)} {t.path.name} size={st.st_size} {line}")
        t.last_line = line
    for name in args.probes:
        if result.get(name, {}).get("complete"):
            t.complete_since.setdefault(name, now)
        else:
            t.complete_since.pop(name, None)
    all_done = all(
        n in t.complete_since for n in args.probes if n not in ("tail", "template")
    )
    quiet = now - t.last_change
    if t.existing or (all_done and quiet >= args.settle) or quiet >= args.give_up:
        t.settled_at = now
        record["settled"] = True
        if "template" in args.probes and result.get("frames", {}).get("complete"):
            record["template_update"] = update_templates(t.path, args)
        print(f"{fmt_time(now)} {t.path.name} settled (quiet {quiet:.0f}s)")
    log.write(json.dumps(record, default=str) + "\n")


def fmt_time(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t % 1 * 10)}"


# --- summarise ----------------------------------------------------------------


def summarise(args: argparse.Namespace) -> None:
    by_path: dict[str, list[dict]] = {}
    with Path(args.log).open() as f:
        for line in f:
            record = json.loads(line)
            by_path.setdefault(record["path"], []).append(record)
    max_run = max((run_number(Path(p)) or 0 for p in by_path), default=0)
    for path in sorted(by_path):
        records = sorted(by_path[path], key=lambda r: r["t"])
        if all(r.get("existing") for r in records):
            final = records[-1]
            verdicts = {n: final[n].get("complete") for n in PROBES if n in final}
            print(f"\n{path} (existing at start): {verdicts}")
            print_template_update(records)
            continue
        later_exists = (run_number(Path(path)) or 0) < max_run
        summarise_file(path, records, later_exists)


def print_template_update(records: list[dict]) -> None:
    for record in records:
        if "template_update" in record:
            print(f"  layout: {record['template_update']}")


def summarise_file(path: str, records: list[dict], later_exists: bool) -> None:
    first_seen = records[0]["first_seen"]
    final_size = records[-1]["stat"]["size"]
    # The moment the data was complete: the poll that first saw the final size
    # and mtime. From the records, not `last_change`, which a restarted watch
    # resets to when it first saw the file again.
    final = (final_size, records[-1]["stat"]["mtime"])
    done_at = first_seen
    for previous, record in zip(records, records[1:], strict=False):
        before = (previous["stat"]["size"], previous["stat"]["mtime"])
        after = (record["stat"]["size"], record["stat"]["mtime"])
        if after != before and after == final:
            done_at = record["t"]
    print(f"\n{path}")
    print(
        f"  seen {fmt_time(first_seen)}, final size {final_size}, "
        f"last change {done_at - first_seen:.1f}s after first seen, "
        f"{len(records)} polls"
    )
    print(f"  {'probe':<11} {'first complete':>15} {'vs last change':>15}  early/flaps")
    for name in PROBES:
        values = [(r["t"], r.get(name, {}).get("complete")) for r in records]
        if not any(name in r for r in records):
            continue
        first_true = next((t for t, v in values if v), None)
        # Said complete while the file was still changing
        early = [t for t, v in values if v and t < done_at]
        flaps = sum(
            1 for (_, a), (_, b) in zip(values, values[1:], strict=False) if a and not b
        )
        if first_true is None:
            print(f"  {name:<11} {'never':>15}")
            continue
        print(
            f"  {name:<11} {first_true - first_seen:>14.1f}s "
            f"{first_true - done_at:>+14.1f}s  {len(early)}/{flaps}"
        )
    for name in ("partial", "template"):
        progress = [
            (r["t"], r[name]["readable_frames"], r[name].get("expected"))
            for r in records
            if "readable_frames" in r.get(name, {})
        ]
        some = next(((t, k, e) for t, k, e in progress if k), None)
        if some:
            t, k, e = some
            print(
                f"  {name}: first readable frames at {t - first_seen:.1f}s "
                f"({k}/{e}), {t - done_at:+.1f}s vs last change"
            )
    print_template_update(records)
    wait = PAL_STABLE_SECONDS if later_exists else PAL_LONE_STABLE_SECONDS
    print(
        f"  pal stat rule: ready at +{done_at + wait - first_seen:.1f}s "
        f"({wait:.0f}s quiet; {'a later run exists' if later_exists else 'newest run'}"
        ", plus up to one scan interval)"
    )


# --- probe (one-shot) -----------------------------------------------------------


def probe_cmd(args: argparse.Namespace) -> None:
    for path in map(Path, args.files):
        result = probe_all(path, args)
        print(f"{path}: {short(result)}")
        if args.verbose:
            print(json.dumps(result, indent=2, default=str))


# --- simulate -------------------------------------------------------------------


def simulate(args: argparse.Namespace) -> None:
    src, dest = Path(args.src), Path(args.dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if args.mode == "h5write":
        simulate_h5write(src, dest, args.frame_rate)
        return
    size = src.stat().st_size
    block = args.block * 1024 * 1024
    delay = block / (args.rate * 1024 * 1024)
    target = dest.with_name(f".{dest.name}.partial") if args.mode == "rename" else dest
    with src.open("rb") as fin, target.open("wb") as fout:
        if args.mode == "sparse":
            fout.truncate(size)
        while chunk := fin.read(block):
            fout.write(chunk)
            fout.flush()
            time.sleep(delay)
    if args.mode == "rename":
        os.rename(target, dest)
    print(f"Wrote {dest} ({size} bytes, {args.mode})")


def simulate_h5write(src: Path, dest: Path, frame_rate: float) -> None:
    """Rewrite SRC frame by frame, as the DAQ writer would."""
    with h5py.File(src, "r") as fin:
        data = find_image_dataset(fin)
        if data is None:
            sys.exit("no 3D dataset in source")
        stack = data.parent
        n = data.shape[0]
        per_frame = [
            ds
            for ds in stack.values()
            if isinstance(ds, h5py.Dataset) and ds.ndim and ds.shape[0] == n
        ]
        with h5py.File(dest, "w", libver="earliest") as fout:
            for name, item in fin.items():
                group = fout.create_group(name)
                for sub in item:
                    if f"{name}/{sub}" != stack.name.lstrip("/"):
                        fin.copy(item[sub], group, name=sub)
            out_group = fout.require_group(stack.name)
            outs = []
            for ds in per_frame:
                chunks = ds.chunks or (1, *ds.shape[1:])
                outs.append(
                    out_group.create_dataset(
                        Path(ds.name).name,
                        shape=(0, *ds.shape[1:]),
                        maxshape=(None, *ds.shape[1:]),
                        dtype=ds.dtype,
                        chunks=chunks,
                    )
                )
            fout.flush()
            for i in range(n):
                for ds, out in zip(per_frame, outs, strict=True):
                    out.resize(i + 1, axis=0)
                    out[i] = ds[i]
                fout.flush()
                time.sleep(1 / frame_rate)
    print(f"Wrote {dest} ({n} frames, h5write)")


# --- main -----------------------------------------------------------------------


def add_probe_options(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--probes",
        type=lambda s: s.split(","),
        default=PROBES,
        help=f"comma-separated subset of {','.join(PROBES)}",
    )
    p.add_argument(
        "--expected-frames-path",
        help="HDF5 path holding the expected frame count, formatted with {run}; "
        "default: parse R####/header/scan_cmd",
    )
    p.add_argument(
        "--template",
        action="append",
        default=[],
        help="complete file to learn the frame layout from (repeatable); "
        "watch also learns from existing and newly completed files",
    )
    p.add_argument(
        "--require-expected",
        action="store_true",
        help="frames probe says 'unknown' rather than complete without a count",
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("watch", help="probe new or changing files until complete")
    p.add_argument("dirs", nargs="+")
    p.add_argument("--glob", default="*/*.h5", help="relative to each dir")
    p.add_argument("--log", default="arrival.jsonl")
    p.add_argument("--interval", type=float, default=1.0, help="seconds between polls")
    p.add_argument(
        "--settle",
        type=float,
        default=120.0,
        help="stop probing once every probe agrees and nothing changed this long",
    )
    p.add_argument(
        "--give-up", type=float, default=1800.0, help="stop probing after this quiet"
    )
    p.add_argument("--ignore-existing", action="store_true")
    p.add_argument("--duration", type=float, help="exit after this many seconds")
    add_probe_options(p)
    p.set_defaults(func=watch)

    p = sub.add_parser("probe", help="run every probe on files once")
    p.add_argument("files", nargs="+")
    p.add_argument("-v", "--verbose", action="store_true")
    add_probe_options(p)
    p.set_defaults(func=probe_cmd)

    p = sub.add_parser("summarise", help="report from a watch log")
    p.add_argument("log")
    p.set_defaults(func=summarise)

    p = sub.add_parser("simulate", help="write a file the way a transfer might")
    p.add_argument("src")
    p.add_argument("dest")
    p.add_argument(
        "--mode",
        choices=["copy", "sparse", "rename", "h5write"],
        default="copy",
        help="copy: sequential in place; sparse: preallocate then fill; "
        "rename: write a hidden file then rename; h5write: HDF5 writer "
        "appending frames",
    )
    p.add_argument("--rate", type=float, default=100.0, help="MiB/s (byte modes)")
    p.add_argument("--block", type=int, default=4, help="MiB per write (byte modes)")
    p.add_argument("--frame-rate", type=float, default=30.0, help="h5write frames/s")
    p.set_defaults(func=simulate)

    args = parser.parse_args(argv)
    args.templates = {}
    for path in getattr(args, "template", []):
        info = update_templates(Path(path), args)
        if "error" in info:
            sys.exit(f"{path}: {info['error']}")
    args.func(args)


if __name__ == "__main__":
    main()
