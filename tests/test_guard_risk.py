"""Гард этапов для hermes-sdlc-risk."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from helpers import sub_risk

guard = sub_risk("sdlc_guard")
stage = sub_risk("sdlc_stage")


class GuardRiskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "design.md").write_text("# План\n", encoding="utf-8")
        (self.root / "risks.md").write_text("# Risks\n", encoding="utf-8")

    def check(self, stage_name, tool, args=None, declared=(), plan_ok=False):
        return guard.check(stage_name, tool, args or {}, self.root, self.root,
                           declared=declared, plan_ok=plan_ok)

    def test_terminal_blocked_in_design(self) -> None:
        v = self.check(stage.DESIGN, "terminal", {"command": "pytest -q"}, plan_ok=True)
        self.assertFalse(v.allowed)
        self.assertIn("terminal", v.message)

    def test_risks_allowed_in_all_stages(self) -> None:
        for st in (stage.DESIGN, stage.CODE, stage.VERIFY):
            v = self.check(st, "write_file", {"path": "risks.md"}, declared=("src/app.py",), plan_ok=True)
            self.assertTrue(v.allowed, (st, v.message))

    def test_design_md_only_when_planning_ok_in_design(self) -> None:
        blocked = self.check(stage.DESIGN, "write_file", {"path": "design.md"}, plan_ok=False)
        self.assertFalse(blocked.allowed)
        self.assertIn("risks.md", blocked.message)

        allowed = self.check(stage.DESIGN, "write_file", {"path": "design.md"}, plan_ok=True)
        self.assertTrue(allowed.allowed, allowed.message)

    def test_design_md_allowed_in_code_redesign_forbidden_in_verify(self) -> None:
        self.assertTrue(self.check(stage.CODE, "write_file", {"path": "design.md"}, declared=("src/app.py",), plan_ok=True).allowed)
        v = self.check(stage.VERIFY, "write_file", {"path": "design.md"}, declared=("src/app.py",), plan_ok=True)
        self.assertFalse(v.allowed)
        self.assertIn("не правится", v.message)

    def test_code_only_declared_files(self) -> None:
        ok = self.check(stage.CODE, "write_file", {"path": "src/app.py"}, declared=("src/app.py",), plan_ok=True)
        self.assertTrue(ok.allowed, ok.message)
        bad = self.check(stage.CODE, "write_file", {"path": "src/other.py"}, declared=("src/app.py",), plan_ok=True)
        self.assertFalse(bad.allowed)

    def test_verify_no_new_files(self) -> None:
        declared = ("src/app.py",)
        existing = self.root / "src/app.py"
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text("x", encoding="utf-8")
        ok = self.check(stage.VERIFY, "write_file", {"path": "src/app.py"}, declared=declared, plan_ok=True)
        self.assertTrue(ok.allowed, ok.message)
        newf = self.check(stage.VERIFY, "write_file", {"path": "src/new.py"}, declared=declared, plan_ok=True)
        self.assertFalse(newf.allowed)
        self.assertIn("новый файл", newf.message)

    def test_risks_and_design_same_call_in_design(self) -> None:
        # one path ok, other blocked when planning not ok
        patch = """*** Begin Patch
*** Update File: risks.md
@@
+ok
*** Update File: design.md
@@
+no
*** End Patch
"""
        v = self.check(stage.DESIGN, "patch", {"patch": patch}, plan_ok=False)
        self.assertFalse(v.allowed)

        v2 = self.check(stage.DESIGN, "patch", {"patch": patch}, plan_ok=True)
        self.assertTrue(v2.allowed, v2.message)

    def test_v4a_paths_checked(self) -> None:
        patch = """*** Begin Patch
*** Add File: src/evil.py
+boom
*** End Patch
"""
        v = self.check(stage.CODE, "patch", {"path": "src/app.py", "patch": patch}, declared=("src/app.py",), plan_ok=True)
        self.assertFalse(v.allowed)
        self.assertIn("evil.py", v.message)


if __name__ == "__main__":
    unittest.main()
