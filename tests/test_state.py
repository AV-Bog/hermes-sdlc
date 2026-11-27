"""Состояние прогона: `state.json`, человекочитаемый лог, отчёт и контракт сбоев."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import sub

state_mod = sub("sdlc_state")

SECTIONS = ("## Этапы", "## Блокировки", "## Нарушения", "## Перепроектирования",
            "## Судья", "## Стоимость")


def _bump_calls(root: Path) -> None:
    def mutate(state: dict) -> None:
        state["counters"]["calls"] += 1
    for _ in range(25):
        state_mod.update(root, mutate)


class StateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_default_state_and_roundtrip(self) -> None:
        state = state_mod.load(self.root)
        self.assertEqual(state["mode"], "enforce")
        self.assertEqual(state["stage"], "design")
        self.assertEqual(state["counters"], {name: 0 for name in state_mod.COUNTERS})
        self.assertEqual(state["answers"], {})
        self.assertEqual(state["violations"], [])
        self.assertEqual(state["timeline"], [])
        for field in ("session_id", "model", "platform"):
            self.assertEqual(state[field], "")
        self.assertNotIn("corrupt", state)

        state["mode"] = "advisory"
        state["stage"] = "code"
        state["counters"].update(blocks=2, calls=7, violations=1, redesigns=3)
        state["answers"]["scope"] = "узкий"
        state["violations"].append({"kind": "test_changed", "path": "tests/test_store.py"})
        state["timeline"].append({"event": "blocked", "tool": "terminal"})
        state["session_id"] = "ses-1"
        state["model"] = "deepseek-flash"
        state["platform"] = "linux"
        state_mod.save(self.root, state)

        loaded = state_mod.load(self.root)
        for key in ("mode", "stage", "counters", "answers", "violations", "timeline",
                    "session_id", "model", "platform"):
            self.assertEqual(loaded[key], state[key], key)
        self.assertTrue(state_mod.state_path(self.root).is_file())

    def test_corrupt_json_returns_default_and_marks_corrupt(self) -> None:
        path = state_mod.state_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"mode": "enforce", "counters":', encoding="utf-8")
        state = state_mod.load(self.root)
        self.assertTrue(state["corrupt"])
        self.assertEqual(state["mode"], "enforce")
        self.assertEqual(state["counters"], {name: 0 for name in state_mod.COUNTERS})
        self.assertEqual(state["violations"], [])

        # Флаг порчи сохраняется: молчалая перезапись счётчиков теряет историю нарушений.
        self.assertEqual(state["corrupt_reason"], "json")
        state_mod.save(self.root, state)
        again = state_mod.load(self.root)
        self.assertTrue(again["corrupt"])
        self.assertEqual(again["corrupt_reason"], "json")

    def test_unicode_decode_error_marks_corrupt_and_flag_survives(self) -> None:
        path = state_mod.state_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{"mode": "\xff\xfe"}')
        state = state_mod.load(self.root)
        self.assertTrue(state["corrupt"])
        self.assertEqual(state["corrupt_reason"], "encoding")
        state_mod.save(self.root, state)
        again = state_mod.load(self.root)
        self.assertTrue(again["corrupt"])
        self.assertEqual(again["corrupt_reason"], "encoding")
        report = state_mod.write_report(self.root, again)
        self.assertIn("ПОВРЕЖДЕНО", report.read_text(encoding="utf-8"))

    def test_update_keeps_read_modify_write_atomic(self) -> None:
        seen = []

        def mutate(state: dict) -> None:
            seen.append(state["counters"]["blocks"])
            state["counters"]["blocks"] += 1

        state_mod.update(self.root, mutate)
        state_mod.update(self.root, mutate)
        self.assertEqual(seen, [0, 1])
        self.assertEqual(state_mod.load(self.root)["counters"]["blocks"], 2)
        self.assertEqual(list((self.root / ".sdlc").glob("state.json*.tmp")), [])

    def test_update_is_atomic_between_processes(self) -> None:
        if state_mod.fcntl is None:
            self.skipTest("нет fcntl: flock недоступен")
        import multiprocessing as mp
        processes = [mp.Process(target=_bump_calls, args=(self.root,)) for _ in range(2)]
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=30)
        for process in processes:
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(state_mod.load(self.root)["counters"]["calls"], 50)

    def test_json_without_mapping_is_corrupt(self) -> None:
        path = state_mod.state_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[1, 2, 3]", encoding="utf-8")
        self.assertTrue(state_mod.load(self.root)["corrupt"])

    def test_append_log_adds_line(self) -> None:
        state_mod.append_log(self.root, {"event": "blocked", "tool": "terminal", "stage": "design"})
        state_mod.append_log(self.root, {"event": "failure", "kind": "plugin_error", "reason": "boom"})
        lines = state_mod.log_path(self.root).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("[blocked]", lines[0])
        self.assertIn("tool=terminal", lines[0])
        self.assertIn("stage=design", lines[0])
        self.assertIn("[failure]", lines[1])
        self.assertIn("kind=plugin_error", lines[1])

    def test_write_report_has_expected_sections(self) -> None:
        state = state_mod.default_state()
        state["session_id"] = "ses-1"
        state["model"] = "deepseek-flash"
        state["counters"].update(blocks=2, calls=9, violations=1, redesigns=1)
        state["violations"].append("tests/test_store.py изменён")
        state["timeline"].append({"event": "blocked", "tool": "terminal"})
        verdict = {"judge": "14/14", "api_calls": 12, "cost_usd": 0.02, "duration_s": 260}

        report = state_mod.write_report(self.root, state, verdict)
        self.assertEqual(report.parent, state_mod.reports_dir(self.root))
        self.assertEqual(report.suffix, ".md")
        text = report.read_text(encoding="utf-8")
        for header in SECTIONS:
            self.assertIn(header, text)
        for value in ("2", "1", "14/14", "0.02", "deepseek-flash", "tests/test_store.py"):
            self.assertIn(value, text)

    def test_write_report_without_verdict(self) -> None:
        report = state_mod.write_report(self.root, state_mod.default_state())
        text = report.read_text(encoding="utf-8")
        for header in SECTIONS:
            self.assertIn(header, text)
        self.assertIn("Данных нет", text)

    def test_lock_file_created(self) -> None:
        state_mod.load(self.root)
        self.assertTrue((self.root / ".sdlc" / "state.lock").is_file())
        state_mod.save(self.root, state_mod.default_state())
        self.assertTrue((self.root / ".sdlc" / "state.lock").is_file())

    def test_failure_adds_record(self) -> None:
        before = len(state_mod.FAILURES)
        state = state_mod.default_state()
        record = state_mod.failure("plugin_error", "ValueError: boom",
                                   root=self.root, state=state)
        self.assertEqual(len(state_mod.FAILURES), before + 1)
        self.assertIs(state_mod.FAILURES[-1], record)
        self.assertEqual(record["kind"], "plugin_error")
        self.assertEqual(record["reason"], "ValueError: boom")
        self.assertEqual(record["action"], "block")
        self.assertTrue(record["block"])
        self.assertTrue(record["message"])
        self.assertIn("kind=plugin_error", state_mod.log_path(self.root).read_text(encoding="utf-8"))
        self.assertEqual(len(state["timeline"]), 1)
        self.assertEqual(state["timeline"][0]["kind"], "plugin_error")

    def test_failure_contract(self) -> None:
        missing = state_mod.failure("root_missing", "нет корня")
        self.assertFalse(missing["block"])
        self.assertEqual(missing["action"], "log")
        self.assertTrue(missing["valid"])

        timeout = state_mod.failure("timeout", "хук не ответил")
        self.assertTrue(timeout["block"])

        unloaded = state_mod.failure("plugin_not_loaded", "нет отметки")
        self.assertEqual(unloaded["action"], "invalid")
        self.assertFalse(unloaded["valid"])

        corrupt = state_mod.failure("state_corrupt", "битый json")
        self.assertEqual(corrupt["action"], "block")
        self.assertTrue(corrupt["message"])

    def test_failure_without_root_does_not_fail(self) -> None:
        record = state_mod.failure("unknown", "что-то новое")
        self.assertEqual(record["action"], "log")
        self.assertFalse((self.root / ".sdlc").exists())

    def test_negative_and_bool_counters_are_reset(self) -> None:
        path = state_mod.state_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "counters": {"blocks": -3, "calls": True, "violations": -1, "redesigns": False},
        }), encoding="utf-8")
        state = state_mod.load(self.root)
        self.assertEqual(state["counters"], {name: 0 for name in state_mod.COUNTERS})

    def test_read_oserror_marks_state_corrupt(self) -> None:
        with mock.patch.object(Path, "read_text", side_effect=OSError(5, "boom")):
            state = state_mod.load(self.root)
        self.assertTrue(state["corrupt"])
        self.assertTrue(str(state["corrupt_reason"]).startswith("io:"))

    def test_nested_lock_fails_fast_instead_of_deadlocking(self) -> None:
        with self.assertRaises(RuntimeError):
            state_mod.update(self.root, lambda state: state_mod.load(self.root))
        # После исключения блокировка снята: обычная запись работает.
        state_mod.update(self.root, lambda state: state["counters"].update(calls=1))
        self.assertEqual(state_mod.load(self.root)["counters"]["calls"], 1)

    def test_lock_warning_is_recorded_once(self) -> None:
        with mock.patch.object(state_mod, "_NO_LOCK_WARNED", False):
            before = len(state_mod.FAILURES)
            state_mod._warn_no_lock(self.root, "тест")
            state_mod._warn_no_lock(self.root, "тест")
            added = [row for row in state_mod.FAILURES[before:]
                     if row["kind"] == "lock_unavailable"]
            self.assertEqual(len(added), 1)


if __name__ == "__main__":
    unittest.main()
