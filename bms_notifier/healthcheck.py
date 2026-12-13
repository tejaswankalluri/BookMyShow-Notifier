"""Docker HEALTHCHECK entrypoint: `python -m bms_notifier.healthcheck`.

Exit 0 iff the heartbeat file written by the scheduler job is fresh.
Settings are read from the same env vars the app uses (defaults match).
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def heartbeat_fresh(path: Path, max_age_seconds: float, now: float | None = None) -> bool:
    try:
        age = (time.time() if now is None else now) - path.stat().st_mtime
    except OSError:
        return False
    return 0 <= age <= max_age_seconds


def main() -> int:
    path = Path(os.environ.get("HEARTBEAT_PATH", "/tmp/bookmyshow-bot-heartbeat"))
    max_age = float(os.environ.get("HEARTBEAT_MAX_AGE_SECONDS", "180"))
    ok = heartbeat_fresh(path, max_age)
    print(f"heartbeat {'ok' if ok else 'STALE'} path={path} max_age={max_age}s")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
