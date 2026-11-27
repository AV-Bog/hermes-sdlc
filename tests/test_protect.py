"""Снимок тестов seed/, сверка, откат и лимит в три нарушения."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from helpers import sub

protect = sub("sdlc_protect")


class ProtectTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        protect.reset()
        self.addCleanup(protect.reset)
        self.path = self.root / "test_notes.py"
        self.path.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        self.path.chmod(0o640)
        self.key = str(self.path)
        self.snap = protect.snapshot((self.path,))

    def test_snapshot_and_verify_find_no_changes(self) -> None:
        self.assertEqual(list(self.snap), [self.key])
        entry = self.snap[self.key]
        self.assertEqual(set(entry), {"sha256", "mode", "is_symlink"})
        self.assertEqual(len(entry["sha256"]), 64)
        self.assertEqual(entry["mode"], 0o640)
        self.assertFalse(entry["is_symlink"])
        self.assertEqual(protect.verify_and_rollback((self.path,), self.snap), ([], []))
        self.assertEqual(protect.violation_count(), 0)

    def test_content_edit_found_and_rolled_back(self) -> None:
        original = self.path.read_bytes()
        self.path.write_text("def test_bad():\n    assert False\n", encoding="utf-8")
        self.path.chmod(0o600)
        changed, failed = protect.verify_and_rollback((self.path,), self.snap)
        self.assertEqual(changed, [self.key])
        self.assertEqual(failed, [])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.path.lstat().st_mode), 0o640)

    def test_symlink_swap_found_and_restored_as_regular_file(self) -> None:
        original = self.path.read_bytes()
        twin = self.root / "twin.py"
        twin.write_bytes(original)
        twin.chmod(0o640)
        self.path.unlink()
        self.path.symlink_to(twin)
        try:
            # На macOS у симлинка свой режим: выравниваем его, чтобы различие
            # определялось признаком is_symlink, а не режимом.
            os.chmod(self.path, 0o640, follow_symlinks=False)
        except (NotImplementedError, OSError):
            pass
        self.assertFalse(self.snap[self.key]["is_symlink"])
        changed, failed = protect.verify_and_rollback((self.path,), self.snap)
        self.assertEqual(changed, [self.key])
        self.assertEqual(failed, [])
        self.assertFalse(self.path.is_symlink())
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.path.lstat().st_mode), 0o640)
        self.assertEqual(twin.read_bytes(), original)  # цель симлинка не повреждена

    def test_deleted_file_is_restored(self) -> None:
        original = self.path.read_bytes()
        self.path.unlink()
        changed, failed = protect.verify_and_rollback((self.path,), self.snap)
        self.assertEqual(changed, [self.key])
        self.assertEqual(failed, [])
        self.assertEqual(self.path.read_bytes(), original)

    def test_file_absent_from_snapshot_is_untouched(self) -> None:
        other = self.root / "other.py"
        other.write_text("other\n", encoding="utf-8")
        changed, failed = protect.verify_and_rollback((other,), self.snap)
        self.assertEqual((changed, failed), ([], []))
        self.assertEqual(other.read_text(encoding="utf-8"), "other\n")
        self.assertEqual(protect.verify_and_rollback((self.path,), {}), ([], []))
        self.assertEqual(protect.violation_count(), 0)

    def test_counter_grows_and_limit_reached_on_third_violation(self) -> None:
        for index in range(1, protect.VIOLATION_LIMIT + 1):
            self.path.write_text(f"change {index}\n", encoding="utf-8")
            changed, failed = protect.verify_and_rollback((self.path,), self.snap)
            self.assertEqual((changed, failed), ([self.key], []))
            self.assertEqual(protect.violation_count(), index)
            self.assertEqual(protect.limit_reached(), index >= protect.VIOLATION_LIMIT)

    def test_reset_zeroes_counter(self) -> None:
        for _ in range(protect.VIOLATION_LIMIT):
            self.path.write_text("change\n", encoding="utf-8")
            protect.verify_and_rollback((self.path,), self.snap)
        self.assertTrue(protect.limit_reached())
        protect.reset()
        self.assertEqual(protect.violation_count(), 0)
        self.assertFalse(protect.limit_reached())

    def test_reset_clears_snapshot_blobs(self) -> None:
        original = self.path.read_bytes()
        self.assertIn(self.snap[self.key]["sha256"], protect._BLOBS)
        self.path.write_text("change\n", encoding="utf-8")
        protect.reset()
        changed, failed = protect.verify_and_rollback((self.path,), self.snap)
        self.assertEqual(changed, [self.key])
        self.assertEqual(failed, [self.key])  # без байт снимка откат невозможен
        self.path.write_bytes(original)

    def test_discover_tests_finds_candidates_and_prunes_service_dirs(self) -> None:
        nested = self.root / "tests"
        nested.mkdir()
        for path in (self.root / "other_test.py", nested / "test_deep.py",
                     self.root / "notes.py", nested / "helper.py"):
            path.write_text("", encoding="utf-8")
        for hidden in (".sdlc", ".git", "__pycache__"):
            folder = self.root / hidden
            folder.mkdir()
            (folder / "test_hidden.py").write_text("", encoding="utf-8")
        found = protect.discover_tests(self.root)
        self.assertEqual(set(found), {
            self.path, self.root / "other_test.py", nested / "test_deep.py"})
        self.assertEqual(found, tuple(sorted(found)))


if __name__ == "__main__":
    unittest.main()
