"""Summarise an xia2.ssx run: per-image spot counts and lattices.

Standalone: this file is copied into each integrate job directory and run with
the DIALS python (``dials.python ssx_results.py WORKDIR ...``). It imports only
the standard library and DIALS/dxtbx.

Writes, in ssx-live's format (JSON lines, one record per image):
  - pia.json:   {file, file-number, n_spots_total, num_strong_pixels}
  - index.json: {file-number, n_unindexed, lattices: [{unit_cell, space_group, n_indexed}]}
and a summary statistics file for pal.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path


def _frame_of(experiment, position: int) -> int | None:
    """The 0-based frame index within its file for a still experiment."""
    if experiment.scan is not None:
        return int(experiment.scan.get_array_range()[0])
    indices = list(experiment.imageset.indices())
    if len(indices) == 1:
        return int(indices[0])
    return None


def _path_of(experiment, frame: int) -> str:
    iset = experiment.imageset
    paths = list(iset.paths())
    if len(paths) == 1:
        return paths[0]
    try:
        scan = iset.get_scan()
        first = scan.get_array_range()[0] if scan is not None else 0
        return iset.get_path(frame - first)
    except Exception:  # noqa: BLE001
        return paths[0]


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w") as f:
        for record in records:
            f.write(json.dumps(record) + "\n")
    os.replace(tmp, path)


def summarise(workdir: Path, hit_threshold: int) -> tuple[dict, list[dict], list[dict]]:
    from dials.array_family import flex
    from dxtbx.model.experiment_list import ExperimentListFactory

    def load(path: Path):
        return ExperimentListFactory.from_json_file(str(path), check_format=False)

    # (path, frame) -> per-image record
    images: dict[tuple[str, int], dict] = {}
    lattices: dict[tuple[str, int], list[dict]] = defaultdict(list)
    unmapped = 0

    batches = sorted(p for p in workdir.glob("batch_*") if p.is_dir())
    for batch in batches:
        imported_file = batch / "imported.expt"
        strong_file = batch / "strong.refl"
        if not imported_file.is_file():
            continue
        imported = load(imported_file)
        keys: list[tuple[str, int] | None] = []
        for i, expt in enumerate(imported):
            frame = _frame_of(expt, i)
            if frame is None:
                frame = i
            key = (_path_of(expt, frame), frame)
            keys.append(key)
            images.setdefault(
                key, {"n_spots_total": 0, "num_strong_pixels": 0, "n_indexed": 0}
            )

        if strong_file.is_file():
            strong = flex.reflection_table.from_file(str(strong_file))
            ids = list(strong["id"])
            n_signal = (
                list(strong["n_signal"]) if "n_signal" in strong else [0] * len(ids)
            )
            for expt_id, pixels in zip(ids, n_signal, strict=True):
                if 0 <= expt_id < len(keys) and keys[expt_id] is not None:
                    rec = images[keys[expt_id]]
                    rec["n_spots_total"] += 1
                    rec["num_strong_pixels"] += int(pixels)

        indexed_expt = batch / "indexed.expt"
        indexed_refl = batch / "indexed.refl"
        if indexed_expt.is_file() and indexed_refl.is_file():
            indexed = load(indexed_expt)
            refl = flex.reflection_table.from_file(str(indexed_refl))
            counts: dict[int, int] = defaultdict(int)
            for expt_id in refl["id"]:
                if expt_id >= 0:
                    counts[int(expt_id)] += 1
            for i, expt in enumerate(indexed):
                frame = _frame_of(expt, i)
                if frame is None:
                    unmapped += 1
                    continue
                key = (_path_of(expt, frame), frame)
                cell = expt.crystal.get_unit_cell().parameters()
                lattices[key].append(
                    {
                        "unit_cell": [round(float(x), 4) for x in cell],
                        "space_group": str(expt.crystal.get_space_group().info()),
                        "n_indexed": counts.get(i, 0),
                    }
                )

    n_integrated = 0
    for expt_file in sorted((workdir / "DataFiles").glob("integrated*.expt")):
        n_integrated += len(load(expt_file))

    ordered = sorted(images)
    pia: list[dict] = []
    index: list[dict] = []
    for number, key in enumerate(ordered):
        rec = images[key]
        pia.append(
            {
                "file": key[0],
                "file-number": number,
                "n_spots_total": rec["n_spots_total"],
                "num_strong_pixels": rec["num_strong_pixels"],
            }
        )
        if key in lattices:
            n_indexed = sum(lat["n_indexed"] for lat in lattices[key])
            index.append(
                {
                    "file-number": number,
                    "n_unindexed": max(rec["n_spots_total"] - n_indexed, 0),
                    "lattices": lattices[key],
                }
            )

    stats = {
        "n_images": len(ordered),
        "n_hits": sum(
            1 for k in ordered if images[k]["n_spots_total"] >= hit_threshold
        ),
        "n_indexed_images": len(index),
        "n_lattices": sum(len(v) for v in lattices.values()),
        "n_integrated": n_integrated,
        "hit_threshold": hit_threshold,
        "unmapped_lattices": unmapped,
    }
    return stats, pia, index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("workdir", type=Path)
    parser.add_argument("--stats", type=Path, default=Path("pal_stats.json"))
    parser.add_argument("--hitfind-dir", type=Path, default=None)
    parser.add_argument("--file-number-base", type=int, default=0)
    parser.add_argument("--hit-threshold", type=int, default=10)
    args = parser.parse_args(argv)

    stats, pia, index = summarise(args.workdir, args.hit_threshold)
    if args.file_number_base:
        for record in (*pia, *index):
            record["file-number"] += args.file_number_base

    args.stats.write_text(json.dumps(stats, indent=2))
    if args.hitfind_dir:
        _write_jsonl(args.hitfind_dir / "pia.json", pia)
        _write_jsonl(args.hitfind_dir / "index.json", index)
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
