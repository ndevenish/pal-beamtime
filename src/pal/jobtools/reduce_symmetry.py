"""Prepare job-local integrated models in the dataset's requested space group."""

from __future__ import annotations

import argparse
from pathlib import Path


def stage_inputs(space_group: str, output: Path, runs: list[Path]) -> None:
    from cctbx import sgtbx
    from dials.util.reindex import reindex_experiments
    from dxtbx.model.experiment_list import ExperimentListFactory

    group = sgtbx.space_group_info(symbol=space_group).group()
    identity = sgtbx.change_of_basis_op("a,b,c")
    for i, run in enumerate(runs):
        source = run / "DataFiles"
        dest = output / str(i) / "DataFiles"
        dest.mkdir(parents=True)
        for models in sorted(source.glob("integrated*.expt")):
            experiments = ExperimentListFactory.from_json_file(
                str(models), check_format=False
            )
            path = dest / models.name
            if any(c.get_space_group() != group for c in experiments.crystals()):
                # The basis is unchanged, so reflection indices and intensities
                # can be passed through as they were integrated.
                reindex_experiments(experiments, identity, group).as_file(str(path))
            else:
                path.symlink_to(models.resolve())
        for reflections in sorted(source.glob("integrated*.refl")):
            (dest / reflections.name).symlink_to(reflections.resolve())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("space_group")
    parser.add_argument("output", type=Path)
    parser.add_argument("runs", type=Path, nargs="+")
    args = parser.parse_args()
    stage_inputs(args.space_group, args.output, args.runs)


if __name__ == "__main__":
    main()
