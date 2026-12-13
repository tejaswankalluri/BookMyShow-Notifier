import os
import time
from pathlib import Path

from bms_notifier.healthcheck import heartbeat_fresh


def test_missing_file_is_stale(tmp_path: Path) -> None:
    assert heartbeat_fresh(tmp_path / "nope", 180) is False


def test_fresh_and_stale(tmp_path: Path) -> None:
    p = tmp_path / "hb"
    p.touch()
    assert heartbeat_fresh(p, 180) is True
    old = time.time() - 1000
    os.utime(p, (old, old))
    assert heartbeat_fresh(p, 180) is False
    assert heartbeat_fresh(p, 2000) is True
