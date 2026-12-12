"""pal's version, in ssx-live's scheme: `git describe` with the commits since
the tag as a fourth number, so tag `v1.4` three commits later reads
`v1.4.3-gabc1234` (plus `-dirty` with uncommitted changes)."""

import functools
import os
import re
import subprocess
from pathlib import Path

from pal import __version__

# The checkout pal runs from, when it runs from one (src/pal/version.py)
CHECKOUT = Path(__file__).resolve().parents[2]
# Written by the image build (Dockerfile), which has no .git
BUILD_VERSION = Path(__file__).with_name("BUILD_VERSION")


def reformat(described: str) -> str:
    """`v1.4-3-gabc1234` -> `v1.4.3-gabc1234`."""
    return re.sub(r"-(\d+)-g", r".\1-g", described, count=1)


@functools.cache
def version() -> str:
    """`APP_VERSION` if set, else the version an image was built with, else
    from git when running from a checkout, else the package's own version."""
    if explicit := os.environ.get("APP_VERSION"):
        return explicit
    try:
        if built := BUILD_VERSION.read_text().strip():
            return built
    except OSError:
        pass
    if (CHECKOUT / ".git").exists():
        try:
            described = subprocess.run(
                ["git", "describe", "--tags", "--always", "--dirty"],
                cwd=CHECKOUT,
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        else:
            if described:
                return reformat(described)
    return __version__
