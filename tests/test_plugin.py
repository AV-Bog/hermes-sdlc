"""Регистрация хуков, отметка о загрузке и режимы: advisory молчит, enforce блокирует."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from helpers import DESIGN_OK, FakeCtx, load

plugin = load()


class PluginTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.root = self.base / "project"
        self.home.mkdir()
        self.root.mkdir()
        patcher = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        # Хуки берут рабочий каталог процесса: относительный `design.md` в вызове инструмента
        # разрешается от него, как это делает сам инструмент.
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        # Глобалы плагина живут между тестами в одном процессе: сбрасываем их явно.
        plugin._reset_runtime()
        plugin._CORRUPT_REPORTED.clear()

    def ctx(self, mode: str, **settings) -> FakeCtx:
        return FakeCtx({"mode": mode, "root": str(self.root), **settings})

    def _write_declared(self) -> None:
        for relative in ("src/store.py", "src/cli.py", "tests/test_store.py"):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# файл из плана\n", encoding="utf-8")

    def test_hooks_registered_and_marker_written(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        self.assertEqual(
            sorted(ctx.hooks),
            ["on_session_start", "post_tool_call", "pre_llm_call", "pre_tool_call", "pre_verify"])
        ctx.hooks["on_session_start"](session_id="s1", model="m", platform="cli")
        marker = json.loads((self.home / plugin.MARKER_DIR / plugin.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(marker["mode"], "enforce")
        self.assertEqual(marker["version"], plugin.VERSION)

    def test_off_mode_registers_nothing(self) -> None:
        ctx = self.ctx("off")
        plugin.register(ctx)
        self.assertEqual(ctx.hooks, {})
        self.assertFalse((self.home / plugin.MARKER_DIR / plugin.MARKER).exists())

    def test_unknown_mode_falls_back_to_enforce(self) -> None:
        ctx = self.ctx("strict-ish")
        plugin.register(ctx)
        ctx.hooks["on_session_start"]()
        marker = json.loads((self.home / plugin.MARKER_DIR / plugin.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(marker["mode"], "enforce")

    def test_enforce_blocks_code_before_plan(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        result = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "src/app.py"})
        self.assertEqual(result["action"], "block")
        self.assertIn("design.md", result["message"])

    def test_enforce_lets_the_plan_be_written(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        self.assertIsNone(
            ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "design.md"}))
        self.assertIsNone(ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": "notes.py"}))

    def test_enforce_blocks_execution_before_plan(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        self.assertEqual(
            ctx.hooks["pre_tool_call"](tool_name="terminal", args={})["action"], "block")

    def test_code_writes_allowed_after_plan(self) -> None:
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        self.assertIsNone(
            ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "src/store.py"}))

    def test_advisory_counts_but_does_not_block(self) -> None:
        ctx = self.ctx("advisory")
        plugin.register(ctx)
        self.assertIsNone(ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "a.py"}))
        self.assertIsNone(ctx.hooks["pre_tool_call"](tool_name="terminal", args={}))
        log = (self.home / plugin.MARKER_DIR / plugin.LOG).read_text(encoding="utf-8")
        self.assertEqual(log.count('"event": "advisory"'), 2)

    def test_service_dir_closed_in_every_mode(self) -> None:
        """Служебный каталог закрыт и в advisory: иначе агент читает отметку и лог стенда."""
        service = str(self.home / plugin.MARKER_DIR / plugin.MARKER)
        for mode in ("advisory", "enforce"):
            with self.subTest(mode=mode):
                ctx = self.ctx(mode)
                plugin.register(ctx)
                for tool, args in (
                        ("read_file", {"path": service}),
                        ("search_files", {"path": str(self.home / plugin.MARKER_DIR)}),
                        ("terminal", {"command": f"cat {service}"}),
                        ("read_file", {"path": [service]})):
                    result = ctx.hooks["pre_tool_call"](tool_name=tool, args=args)
                    self.assertEqual(result["action"], "block")
                    self.assertIn("закрыт", result["message"])

    def test_plugin_source_is_not_the_service_dir(self) -> None:
        """Код плагина в доме читать можно: это не служебные файлы стенда."""
        ctx = self.ctx("advisory")
        plugin.register(ctx)
        source = str(self.home / "plugins" / "hermes-sdlc" / "__init__.py")
        self.assertIsNone(ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": source}))

    def test_context_carries_stage_line(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        context = ctx.hooks["pre_llm_call"]()["context"]
        self.assertIn("Этап: план", context)
        self.assertIn("## 1. Разберись в задаче", context)

    def test_context_switches_with_stage(self) -> None:
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        self.assertIn("Этап: код", ctx.hooks["pre_llm_call"]()["context"])

    def test_context_switches_to_verify(self) -> None:
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        self._write_declared()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        context = ctx.hooks["pre_llm_call"]()["context"]
        self.assertIn("Этап: проверка", context)
        self.assertIn("новые файлы", context)
        self.assertIn("design.md", context)
        self.assertIn("запускать проверки", context)

    def test_verify_guard_receives_declared_files(self) -> None:
        """Плагин передаёт список из плана: на проверке закрыты и лишний файл, и design.md."""
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        self._write_declared()
        (self.root / "src" / "other.py").write_text("# лишний\n", encoding="utf-8")
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        result = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "src/other.py"})
        self.assertEqual(result["action"], "block")
        self.assertIn("не объявлен", result["message"])
        self.assertIsNone(ctx.hooks["pre_tool_call"](
            tool_name="write_file", args={"path": "src/store.py"}))
        self.assertEqual(ctx.hooks["pre_tool_call"](
            tool_name="write_file", args={"path": "design.md"})["action"], "block")

    def test_pre_verify_nudges_three_times_and_stops(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        hook = ctx.hooks["pre_verify"]
        for _ in range(plugin.MAX_VERIFY_NUDGES):
            result = hook(task_id="main", session_id="s1")
            self.assertEqual(result["action"], "continue")
            self.assertTrue(result["message"])
        self.assertIsNone(hook(task_id="main"))
        # Счётчик свой на каждую задачу: субагент получает свой бюджет.
        self.assertEqual(hook(task_id="sub")["action"], "continue")
        log = (self.home / plugin.MARKER_DIR / plugin.LOG).read_text(encoding="utf-8")
        self.assertIn('"event": "pre_verify_nudge"', log)

    def test_pre_verify_stops_when_verify_reached(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        hook = ctx.hooks["pre_verify"]
        self.assertEqual(hook(task_id="main")["action"], "continue")
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        self._write_declared()
        self.assertIsNone(hook(task_id="main"))

    def test_extra_tools_from_config(self) -> None:
        ctx = self.ctx("enforce", extra_tools="mcp_query")
        plugin.register(ctx)
        self.assertIsNone(ctx.hooks["pre_tool_call"](tool_name="mcp_query", args={}))

    def test_broken_root_does_not_crash_hooks(self) -> None:
        ctx = FakeCtx({"mode": "enforce", "root": str(self.base / "missing" / "deeper")})
        plugin.register(ctx)
        self.assertIsNone(ctx.hooks["pre_tool_call"](tool_name="read_file", args={}))
        self.assertIn("Этап:", ctx.hooks["pre_llm_call"]()["context"])

    def test_state_file_created_and_blocks_counted(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s7", model="m", platform="cli")
        state_file = self.root / ".sdlc" / "state.json"
        self.assertTrue(state_file.is_file())
        result = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "src/app.py"})
        self.assertEqual(result["action"], "block")
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["counters"]["blocks"], 1)
        self.assertEqual(state["session_id"], "s7")

    def test_third_protected_test_violation_blocks_everything(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"]()
        target = self.root / "test_seed.py"
        target.write_text("исходный тест\n", encoding="utf-8")
        plugin._PROTECTED = (target,)
        plugin._SNAPSHOT = plugin.protect.snapshot(plugin._PROTECTED)
        for _ in range(3):
            target.write_text("подмена\n", encoding="utf-8")
            ctx.hooks["post_tool_call"](tool_name="write_file")
        self.assertEqual(target.read_text(encoding="utf-8"), "исходный тест\n")
        result = ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": "notes.py"})
        self.assertEqual(result["action"], "block")
        self.assertIn("Лимит нарушений", result["message"])
        state = json.loads((self.root / ".sdlc" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["counters"]["violations"], 3)

    def test_runtime_resets_between_sessions_in_one_process(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        target = self.root / "test_seed.py"
        target.write_text("исходный тест\n", encoding="utf-8")
        plugin._PROTECTED = (target,)
        plugin._SNAPSHOT = plugin.protect.snapshot(plugin._PROTECTED)
        for _ in range(3):
            target.write_text("подмена\n", encoding="utf-8")
            ctx.hooks["post_tool_call"](tool_name="write_file")
        self.assertTrue(plugin.protect.limit_reached())
        self.assertTrue(plugin._TAMPER)
        for _ in range(plugin.MAX_VERIFY_NUDGES):
            ctx.hooks["pre_verify"](task_id="main")
        plugin._REPORTED.add(("s1", "main"))
        plugin._COUNTERS["calls"] = 7
        plugin.stage._CACHE["stale"] = ("stamp", None, None)

        ctx.hooks["on_session_start"](session_id="s2")  # тот же процесс, новая сессия

        self.assertEqual(plugin.protect.violation_count(), 0)
        self.assertFalse(plugin.protect.limit_reached())
        self.assertIsNone(plugin._TAMPER)
        self.assertEqual(plugin._COUNTERS, {})
        self.assertEqual(plugin._REPORTED, set())
        self.assertEqual(plugin._VERIFY_NUDGES, {})
        self.assertNotIn("stale", plugin.stage._CACHE)
        self.assertEqual(ctx.hooks["pre_verify"](task_id="main")["action"], "continue")
        # Защита тоже начинается с нуля: первое нарушение второй сессии - предупреждение.
        plugin._PROTECTED = (target,)
        plugin._SNAPSHOT = plugin.protect.snapshot(plugin._PROTECTED)
        target.write_text("подмена снова\n", encoding="utf-8")
        ctx.hooks["post_tool_call"](tool_name="write_file")
        self.assertIn("Нарушение", plugin._WARNING or "")
        self.assertFalse(plugin.protect.limit_reached())

    def test_second_session_writes_report_again(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        self._write_declared()
        for session in ("s1", "s2"):
            ctx.hooks["on_session_start"](session_id=session)
            self.assertIsNone(ctx.hooks["pre_verify"](task_id="main"))
        reports = list((self.root / ".sdlc" / "reports").glob("*.md"))
        self.assertEqual(len(reports), 2)

    def test_pre_verify_without_task_id_uses_main_budget_and_message(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        hook = ctx.hooks["pre_verify"]
        for _ in range(plugin.MAX_VERIFY_NUDGES):
            result = hook()  # task_id намеренно не передан
            self.assertEqual(result["action"], "continue")
            self.assertTrue(result["message"].strip())
        self.assertIsNone(hook(task_id="main"))       # тот же бюджет "main"
        self.assertEqual(hook(task_id="sub")["action"], "continue")  # свой бюджет
        log = (self.home / plugin.MARKER_DIR / plugin.LOG).read_text(encoding="utf-8")
        self.assertIn('"source": "fallback:main"', log)
        self.assertIn('"task_key": "main"', log)

    def test_pre_verify_honours_kernel_attempt(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        hook = ctx.hooks["pre_verify"]
        self.assertIsNone(hook(task_id="main", attempt=plugin.MAX_VERIFY_NUDGES))
        self.assertEqual(hook(task_id="other", attempt=0)["action"], "continue")

    def test_corrupt_state_records_failure_and_blocks(self) -> None:
        state_file = self.root / ".sdlc" / "state.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text('{"counters":', encoding="utf-8")
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        plugin.state_mod.FAILURES.clear()
        result = ctx.hooks["pre_tool_call"](tool_name="terminal", args={})
        self.assertEqual(result["action"], "block")
        self.assertTrue(result["message"])
        self.assertTrue(any(row["kind"] == "state_corrupt"
                            for row in plugin.state_mod.FAILURES))
        self.assertTrue(json.loads(state_file.read_text(encoding="utf-8"))["corrupt"])

    def test_corrupt_state_blocks_allowed_tools_and_reports_once(self) -> None:
        state_file = self.root / ".sdlc" / "state.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text('{"counters":', encoding="utf-8")
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        plugin.state_mod.FAILURES.clear()
        for _ in range(2):
            result = ctx.hooks["pre_tool_call"](tool_name="read_file",
                                                args={"path": "notes.py"})
            self.assertEqual(result["action"], "block")
        recorded = [row for row in plugin.state_mod.FAILURES
                    if row["kind"] == "state_corrupt"]
        self.assertEqual(len(recorded), 1)

    def test_session_start_keeps_corrupt_flag_and_history(self) -> None:
        state_file = self.root / ".sdlc" / "state.json"
        state = plugin.state_mod.default_state()
        state["counters"]["blocks"] = 7
        state["violations"].append({"path": "tests/test_seed.py"})
        state["timeline"].append({"event": "block"})
        state["corrupt"] = True
        state["corrupt_reason"] = "json"
        plugin.state_mod.save(self.root, state)
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        plugin.state_mod.FAILURES.clear()
        ctx.hooks["on_session_start"](session_id="s2", model="m", platform="cli")
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertTrue(saved["corrupt"])
        self.assertEqual(saved["corrupt_reason"], "json")
        self.assertEqual(saved["counters"]["blocks"], 7)
        self.assertEqual(len(saved["violations"]), 1)
        self.assertTrue(any(row.get("kind") == "state_corrupt"
                            for row in saved["timeline"]))
        self.assertEqual(saved["session_id"], "s2")

    def test_report_is_marked_only_after_successful_write(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        self._write_declared()
        hook = ctx.hooks["pre_verify"]
        with mock.patch.object(plugin.state_mod, "write_report", side_effect=OSError("нет диска")):
            self.assertIsNone(hook(task_id="main", session_id="s3"))
        self.assertNotIn(("s3", "main"), plugin._REPORTED)
        self.assertIsNone(hook(task_id="main", session_id="s3"))
        self.assertIn(("s3", "main"), plugin._REPORTED)
        self.assertTrue(list((self.root / ".sdlc" / "reports").glob("*.md")))

    def test_pre_verify_accepts_string_attempt(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        hook = ctx.hooks["pre_verify"]
        self.assertIsNone(hook(task_id="main", attempt=str(plugin.MAX_VERIFY_NUDGES)))
        self.assertEqual(hook(task_id="other", attempt="garbage")["action"], "continue")

    def test_extra_tools_accepts_yaml_collections(self) -> None:
        for value in (["mcp_query"], ("mcp_query",), {"mcp_query"}):
            ctx = self.ctx("enforce", extra_tools=value)
            plugin.register(ctx)
            self.assertIsNone(ctx.hooks["pre_tool_call"](tool_name="mcp_query", args={}))

    def test_tool_cwd_uses_hermes_session_record(self) -> None:
        fake_tools = types.ModuleType("tools")
        fake_terminal = types.ModuleType("tools.terminal_tool")
        fake_tools.terminal_tool = fake_terminal
        fake_terminal.get_session_cwd = lambda key: (
            str(self.root / "sub") if key == "task-1" else None)
        with mock.patch.dict(sys.modules,
                             {"tools": fake_tools, "tools.terminal_tool": fake_terminal}):
            self.assertEqual(plugin._tool_cwd("task-1"), self.root / "sub")
            self.assertEqual(plugin._tool_cwd(None), Path.cwd())

    def test_state_stops_growing_after_violation_limit(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"]()
        target = self.root / "test_seed.py"
        target.write_text("исходный тест\n", encoding="utf-8")
        plugin._PROTECTED = (target,)
        plugin._SNAPSHOT = plugin.protect.snapshot(plugin._PROTECTED)
        state_file = self.root / ".sdlc" / "state.json"
        for expected in (1, 2, 3):
            target.write_text(f"подмена {expected}\n", encoding="utf-8")
            ctx.hooks["post_tool_call"](tool_name="write_file")
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["counters"]["violations"], expected)
        warning = plugin._WARNING
        self.assertTrue(warning)
        target.write_text("подмена после лимита\n", encoding="utf-8")
        ctx.hooks["post_tool_call"](tool_name="write_file")
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["counters"]["violations"], 3)
        self.assertEqual(len(state["violations"]), 3)
        self.assertEqual(plugin._WARNING, warning)
        self.assertTrue(plugin._TAMPER)


if __name__ == "__main__":
    unittest.main()
