"""Run one partition of the pytest suite, keeping each module together."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=int)
    parser.add_argument("count", type=int)
    args = parser.parse_args()
    if not 0 <= args.index < args.count:
        parser.error("index must be between 0 and count - 1")
    files = sorted(set(Path("tests").rglob("test_*.py")) | set(Path("tests").rglob("*_test.py")))
    shard = files[args.index::args.count]
    if not shard:
        parser.error("selected shard has no test modules")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", "-ra",
         "--durations=10", *map(str, shard)],
        shell=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
