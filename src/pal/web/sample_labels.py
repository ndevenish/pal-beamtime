"""Labels for configured samples, whose names need not be unique."""

import re
from collections import Counter, defaultdict
from itertools import combinations

from ..config import Sample
from ..crystal import space_group_label

CELL_AXES = ("a", "b", "c", "α", "β", "γ")


def sample_labels(samples: dict[str, Sample]) -> dict[str, str]:
    by_name: dict[str, list[str]] = defaultdict(list)
    for key, sample in samples.items():
        by_name[sample.name].append(key)

    labels = {}
    for name, keys in by_name.items():
        if len(keys) == 1:
            labels[keys[0]] = name
            continue
        by_group: dict[str, list[str]] = defaultdict(list)
        for key in keys:
            by_group[space_group_label(samples[key].space_group)].append(key)
        for group, members in by_group.items():
            cells = {key: tuple(samples[key].unit_cell) for key in members}
            unique_cells = set(cells.values())
            counts = Counter(cells.values())
            variants: Counter[tuple[float, ...]] = Counter()
            for key in sorted(members):
                cell = cells[key]
                details = [group, *_cell_details(cell, unique_cells)]
                if counts[cell] > 1:
                    variants[cell] += 1
                    details.append(f"variant {variants[cell]}")
                labels[key] = f"{name} ({', '.join(details)})"
    return labels


def _cell_details(cell: tuple[float, ...], cells: set[tuple[float, ...]]) -> list[str]:
    if len(cells) == 1:
        return []
    others = cells - {cell}
    varying = [i for i, value in enumerate(cell) if any(c[i] != value for c in others)]
    # Prefer one uniquely identifying parameter, then the shortest combination.
    for size in range(1, len(varying) + 1):
        for axes in combinations(varying, size):
            if all(any(other[i] != cell[i] for i in axes) for other in others):
                return [
                    f"{CELL_AXES[i]}={str(cell[i]).removesuffix('.0')}" for i in axes
                ]
    return []


def suggestion_summary(
    summary: str,
    rates: list[tuple[str, float]],
    cells: dict | None,
    labels: dict[str, str],
) -> str:
    """Display names in the indexing and quicken cell summaries."""
    if cells:
        text = cells["summary"]
        if best := cells.get("best"):
            text = re.sub(
                rf"^(not decisive: (?:best )?|no candidate fits: best )?"
                rf"{re.escape(best)}(?= \(| with ln LR |: )",
                lambda m: (m[1] or "") + labels.get(best, "Unknown sample"),
                text,
            )
        if runner := cells.get("runner_up"):
            text = re.sub(
                rf"(?<= over ){re.escape(runner)}(?= \(bootstrap 5%:)",
                lambda _: labels.get(runner, "Unknown sample"),
                text,
            )
        return summary.removesuffix(cells["summary"]) + text

    lead, sep, rest = summary.partition("; indexed: ")
    if not sep or not rates:
        return summary
    _, note, cell = rest.partition("; with no cell, ")
    indexed = ", ".join(
        f"{labels.get(key, 'Unknown sample')} {rate:.0%}" for key, rate in rates
    )
    return lead + sep + indexed + note + cell
