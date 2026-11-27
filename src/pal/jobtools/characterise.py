"""Help a characterise job: pick a subset of images, then summarise indexing.

Standalone: this file is copied into each job directory and run with the DIALS
python (``dials.python characterise.py ...``). It imports only the standard
library and DIALS/dxtbx/cctbx.

  subset IMPORTED --max-images N -o SUBSET
      Keep N images spread evenly over the run. Expects stills (import with
      convert_sequences_to_stills=True), where each image is one experiment.

  summarise WORKDIR --candidate KEY=DIR ... [--no-cell DIR] --stats FILE
      Count hits in WORKDIR/strong.refl and the images indexed in each DIR,
      and write them to FILE for pal.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path


def _load(path: Path):
    from dxtbx.model.experiment_list import ExperimentListFactory

    return ExperimentListFactory.from_json_file(str(path), check_format=False)


def evenly_spaced(n: int, k: int) -> list[int]:
    """k indices spread evenly over range(n), including the first."""
    if k >= n:
        return list(range(n))
    return [i * n // k for i in range(k)]


def subset(imported: Path, max_images: int, output: Path) -> int:
    from dxtbx.model.experiment_list import ExperimentList

    experiments = _load(imported)
    keep = evenly_spaced(len(experiments), max_images)
    ExperimentList([experiments[i] for i in keep]).as_file(str(output))
    print(f"Kept {len(keep)} of {len(experiments)} images")
    return len(keep)


def _image_key(experiment) -> tuple[str, int]:
    iset = experiment.imageset
    return (iset.paths()[0], int(iset.indices()[0]))


def _exit_code(directory: Path) -> int | None:
    """The exit code dials.ssx_index failed with, which the job script
    writes; None if it succeeded. (It exits 0 when nothing indexes.)"""
    path = directory / "exit_code"
    if not path.is_file():
        return None
    try:
        return int(path.read_text().strip())
    except ValueError:
        return -1


def _indexed(directory: Path) -> tuple[set[tuple[str, int]], list]:
    expt = directory / "indexed.expt"
    if not expt.is_file():
        return set(), []
    experiments = _load(expt)
    return {_image_key(e) for e in experiments}, [e.crystal for e in experiments]


def summarise(
    workdir: Path,
    candidates: dict[str, Path],
    no_cell: Path | None,
    hit_threshold: int,
) -> dict:
    from dials.array_family import flex

    images = _load(workdir / "subset.expt")
    spots: Counter[int] = Counter()
    strong = workdir / "strong.refl"
    if strong.is_file():
        spots.update(int(i) for i in flex.reflection_table.from_file(str(strong))["id"])

    stats: dict = {
        "n_images": len(images),
        "n_hits": sum(1 for i in range(len(images)) if spots[i] >= hit_threshold),
        "hit_threshold": hit_threshold,
        "candidates": {},
        "no_cell": None,
    }
    for key, directory in candidates.items():
        indexed, crystals = _indexed(workdir / directory)
        stats["candidates"][key] = {
            "n_indexed_images": len(indexed),
            "n_lattices": len(crystals),
            "exit_code": _exit_code(workdir / directory),
        }
    if no_cell is not None:
        indexed, crystals = _indexed(workdir / no_cell)
        cells = [c.get_unit_cell().niggli_cell().parameters() for c in crystals]
        stats["no_cell"] = {
            "n_indexed_images": len(indexed),
            "n_lattices": len(crystals),
            "exit_code": _exit_code(workdir / no_cell),
            # Rough: the median of each reduced cell parameter
            "median_cell": (
                [round(statistics.median(c[i] for c in cells), 2) for i in range(6)]
                if cells
                else None
            ),
        }
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_subset = sub.add_parser("subset")
    p_subset.add_argument("imported", type=Path)
    p_subset.add_argument("--max-images", type=int, default=300)
    p_subset.add_argument("-o", "--output", type=Path, default=Path("subset.expt"))

    p_sum = sub.add_parser("summarise")
    p_sum.add_argument("workdir", type=Path)
    p_sum.add_argument("--candidate", action="append", default=[], metavar="KEY=DIR")
    p_sum.add_argument("--no-cell", type=Path, default=None)
    p_sum.add_argument("--stats", type=Path, default=Path("pal_stats.json"))
    p_sum.add_argument("--hit-threshold", type=int, default=10)

    args = parser.parse_args(argv)
    if args.command == "subset":
        subset(args.imported, args.max_images, args.output)
        return 0

    candidates = {}
    for item in args.candidate:
        key, sep, directory = item.partition("=")
        if not sep:
            parser.error(f"--candidate needs KEY=DIR, got {item!r}")
        candidates[key] = Path(directory)
    stats = summarise(args.workdir, candidates, args.no_cell, args.hit_threshold)
    args.stats.write_text(json.dumps(stats, indent=2))
    print(json.dumps(stats))
    failed = failures(stats)
    if failed:
        # A crash would otherwise read as "nothing indexed"
        print("Indexing failed: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


def failures(stats: dict) -> list[str]:
    """Which indexing runs failed, when there were hits for them to index
    (with none, dials.ssx_index failing to find a max cell is expected)."""
    if not stats["n_hits"]:
        return []
    out = [
        f"{key} (exit {c['exit_code']})"
        for key, c in stats["candidates"].items()
        if c["exit_code"] is not None
    ]
    no_cell = stats["no_cell"]
    if no_cell and no_cell["exit_code"] is not None:
        out.append(f"no cell (exit {no_cell['exit_code']})")
    return out


if __name__ == "__main__":
    sys.exit(main())
