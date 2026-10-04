import importlib.util
import json
from pathlib import Path

import pytest


def test_animation_budget_reserves_before_submission_and_never_retries(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "loops" / "04_page_companions.py"
    spec = importlib.util.spec_from_file_location("companions", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "LEDGER", tmp_path / "generation.json")
    ledger = {"reserved_usd": 2.8, "submissions": {}}
    module.reserve(ledger, "sleeping", "video", 0.2)
    stored = json.loads(module.LEDGER.read_text())
    assert stored["reserved_usd"] == 3
    assert stored["submissions"]["sleeping:video"]["status"] == "submitting"
    with pytest.raises(RuntimeError, match="paid retry"):
        module.reserve(ledger, "sleeping", "video", 0.2)
    with pytest.raises(RuntimeError, match="budget cap"):
        module.reserve(ledger, "watching", "video", 0.2)
    assert ledger == stored
