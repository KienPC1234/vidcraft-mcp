"""Linux process measurements from procfs."""
from pathlib import Path


def process_rss_mb(pid: int) -> float | None:
    try:
        with (Path("/proc") / str(pid) / "status").open(encoding="ascii", errors="ignore") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except (OSError, ValueError):
        return None
    return None
