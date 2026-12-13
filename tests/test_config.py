import pytest

from bms_notifier.config import Settings


def test_missing_token_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN"):
        Settings.from_env()


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    s = Settings.from_env()
    assert s.telegram_bot_token == "123:abc"
    assert s.bms_region_code == "HYD"
    assert s.bms_impersonate == "chrome"
    assert s.remainder_interval_seconds == 120
