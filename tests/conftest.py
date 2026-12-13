from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def venue_payload() -> dict:
    return json.loads((FIXTURES / "venue_prhn.json").read_text())
