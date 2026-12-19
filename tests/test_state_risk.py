"""Состояние hermes-sdlc-risk: новые поля и отчёт с рисками."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from helpers import sub_risk

state_mod = sub_risk("sdlc_state")


class StateRiskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_default_state_has_risk_fields(self) -> None:
        state = state_mod.load(self.root)
        self.assertEqual(state["code_hash"], "")
        self.assertEqual(state["code_hash_files"], [])
        self.assertEqual(state["command_runs"], {})
        self.assertEqual(state["risk_summary"], "")

    def test_roundtrip_new_fields(self) -> None:
        state = state_mod.default_state()
        state["code_hash"] = "abc123"
        state["code_hash_files"] = ["src/app.py"]
        state["command_runs"] = {"pytest -q": {"hash": "abc123", "ts": 1.0, "count": 2, "tool": "terminal", "task_id": "main"}}
        state["risk_summary"] = "риски: ok"
        state_mod.save(self.root, state)
        loaded = state_mod.load(self.root)
        self.assertEqual(loaded["code_hash"], "abc123")
        self.assertEqual(loaded["code_hash_files"], ["src/app.py"])
        self.assertEqual(loaded["command_runs"]["pytest -q"]["count"], 2)
        self.assertEqual(loaded["risk_summary"], "риски: ok")

    def test_report_has_risk_section(self) -> None:
        state = state_mod.default_state()
        state["risk_summary"] = "риски: блок\nпервый блокер: R1"
        report = state_mod.write_report(self.root, state)
        text = report.read_text(encoding="utf-8")
        self.assertIn("## Риски", text)
        self.assertIn("code_hash", text)
        self.assertIn("первый блокер: R1", text)

    def test_corrupt_state_marks_corrupt(self) -> None:
        path = state_mod.state_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{broken", encoding="utf-8")
        state = state_mod.load(self.root)
        self.assertTrue(state["corrupt"])


if __name__ == "__main__":
    unittest.main()
