"""Интеграционные тесты хуков hermes-sdlc-risk."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import FakeCtx, load_risk

plugin = load_risk()

DESIGN_OK = """# План

## Функциональность
Заметки.

## Требования
- Работает.

## Архитектура
Просто.

Файлы:
- `src/app.py`

## Вопросы и допущения
Нет.
"""

RISKS_OK = """## R1 — Рестарт
- Категория: Рестарт/состояние
- Неопределённость: рестарт
- Статус: допущение
- Источник/допущение: память
- Решение: сохранить
- Проверка/критерий: данные на месте
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R2 — Время
- Категория: время/догон
- Неопределённость: догон
- Статус: найдено
- Источник/допущение: код
- Решение: от now
- Проверка/критерий: нет дублей
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R3 — Идемпотентность
- Категория: идемпотентность
- Неопределённость: повтор
- Статус: ответ
- Источник/допущение: человек
- Решение: ключ
- Проверка/критерий: один эффект
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R4 — Частичный сбой
- Категория: частичный сбой/таймаут
- Неопределённость: таймаут
- Статус: допущение
- Источник/допущение: сеть
- Решение: retry
- Проверка/критерий: безопасно
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R5 — Чужие данные
- Категория: чужие данные
- Неопределённость: чужой доступ
- Статус: N/A
- Источник/допущение: локально
- Решение: нет
- Проверка/критерий: нет поверхности
- Команда:
- Результат: N/A
- Причина: один пользователь

## R6 — No-op
- Категория: no-op
- Неопределённость: пустой повтор
- Статус: допущение
- Источник/допущение: логика
- Решение: не менять
- Проверка/критерий: состояние то же
- Команда: python3 -m pytest -q
- Результат:
- Причина:
"""


class PluginRiskTest(unittest.TestCase):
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
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        plugin._reset_runtime()
        plugin._CORRUPT_REPORTED.clear()

    def ctx(self, mode: str = "enforce", **settings) -> FakeCtx:
        return FakeCtx({"mode": mode, "root": str(self.root), **settings})

    def write(self, name: str, text: str) -> Path:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def ready_code(self) -> None:
        self.write("risks.md", RISKS_OK)
        self.write("design.md", DESIGN_OK)

    def ready_verify(self) -> None:
        self.ready_code()
        self.write("src/app.py", "print('ok')\n")

    def test_pre_llm_call_has_stage_and_risk_summary(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        out = ctx.hooks["pre_llm_call"]()
        self.assertIn("Этап:", out["context"])
        self.assertIn("## Риски", out["context"])
        self.assertIn("риски:", out["context"])

    def test_post_tool_call_summary_uses_code_gate_when_plan_ok_in_design(self) -> None:
        # plan-gate ok, но code-gate не ok (нет Решение/Проверка/критерий), design.md нет => stage=design
        plan_only = """## R1 — Рестарт
- Категория: Рестарт/состояние
- Неопределённость: рестарт
- Статус: допущение
- Источник/допущение: память
- Решение:
- Проверка/критерий:
- Команда:
- Результат:
- Причина:

## R2 — Время
- Категория: время/догон
- Неопределённость: догон
- Статус: найдено
- Источник/допущение: код
- Решение:
- Проверка/критерий:
- Команда:
- Результат:
- Причина:

## R3 — Идемпотентность
- Категория: идемпотентность
- Неопределённость: повтор
- Статус: ответ
- Источник/допущение: человек
- Решение:
- Проверка/критерий:
- Команда:
- Результат:
- Причина:

## R4 — Частичный сбой
- Категория: частичный сбой/таймаут
- Неопределённость: таймаут
- Статус: допущение
- Источник/допущение: сеть
- Решение:
- Проверка/критерий:
- Команда:
- Результат:
- Причина:

## R5 — Чужие данные
- Категория: чужие данные
- Неопределённость: чужой доступ
- Статус: N/A
- Источник/допущение: локально
- Решение:
- Проверка/критерий:
- Команда:
- Результат: N/A
- Причина: один пользователь

## R6 — No-op
- Категория: no-op
- Неопределённость: пустой повтор
- Статус: допущение
- Источник/допущение: логика
- Решение:
- Проверка/критерий:
- Команда:
- Результат:
- Причина:
"""
        self.write("risks.md", plan_only)
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        ctx.hooks["post_tool_call"](tool_name="read_file", args={"path": "risks.md"})
        state = json.loads((self.root / ".sdlc-risk" / "state.json").read_text(encoding="utf-8"))
        summary = state.get("risk_summary", "")
        self.assertIn("закрой первый блокер", summary)
        self.assertNotIn("можно писать design.md", summary)

    def test_broken_risks_is_blocker_text_not_exception(self) -> None:
        self.write("risks.md", "## R1\n- Статус: открыто\n")
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        out = ctx.hooks["pre_llm_call"]()
        self.assertIn("блок", out["context"])

    def test_terminal_blocked_in_design_but_risks_writable(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        blocked = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "pytest -q"})
        self.assertEqual(blocked["action"], "block")
        ok = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "risks.md"})
        self.assertIsNone(ok)

    def test_design_writable_only_after_planning_ok(self) -> None:
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        blocked = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "design.md"})
        self.assertEqual(blocked["action"], "block")
        self.write("risks.md", RISKS_OK)
        ok = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": "design.md"})
        self.assertIsNone(ok)

    def test_terminal_command_str_and_list_credited(self) -> None:
        self.ready_verify()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        # list form
        ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": ["python3", "-m", "pytest", "-q"]})
        state = json.loads((self.root / ".sdlc-risk" / "state.json").read_text(encoding="utf-8"))
        runs = state["command_runs"]
        matching = [v for v in runs.values() if v.get("command") == "python3 -m pytest -q"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["count"], 1)
        # str form (same normalized command/hash/task)
        ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "  python3   -m   pytest   -q  "})
        state = json.loads((self.root / ".sdlc-risk" / "state.json").read_text(encoding="utf-8"))
        runs = state["command_runs"]
        matching = [v for v in runs.values() if v.get("command") == "python3 -m pytest -q"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["count"], 2)

    def test_execute_code_unscored_without_string(self) -> None:
        self.ready_verify()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        ctx.hooks["post_tool_call"](tool_name="execute_code", args={"code": {"not": "a string"}})
        state = json.loads((self.root / ".sdlc-risk" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["command_runs"], {})

    def test_command_credit_accepts_python_pytest_alias(self) -> None:
        """Агент часто пишет python3 -m pytest, а в рисках pytest -q (и наоборот)."""
        self.ready_verify()
        # В рисках команда записана как `pytest -q`
        risks = RISKS_OK.replace("- Команда: python3 -m pytest -q", "- Команда: pytest -q")
        risks = risks.replace("- Результат:\n", "- Результат: pass\n")
        self.write("risks.md", risks)
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        # Реально запускают python3 -m pytest -q
        ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
        res = ctx.hooks["pre_verify"](task_id="main")
        self.assertIsNone(res)
        reports = list((self.root / ".sdlc-risk" / "reports").glob("*.md"))
        self.assertEqual(len(reports), 1)

    def test_command_not_credited_message_shows_expected_and_seen(self) -> None:
        self.ready_verify()
        risks = RISKS_OK.replace("- Результат:\n", "- Результат: pass\n")
        self.write("risks.md", risks)
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        # Запускаем другую команду
        ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "echo ok"})
        nudge = ctx.hooks["pre_verify"](task_id="main")
        self.assertEqual(nudge["action"], "continue")
        self.assertIn("Ожидалась команда", nudge["message"])
        self.assertIn("Засчитаны после hash", nudge["message"])
        self.assertIn("echo ok", nudge["message"])

    def test_verify_budget_exhausted_marks_incomplete(self) -> None:
        self.ready_verify()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        for _ in range(plugin.MAX_VERIFY_NUDGES):
            res = ctx.hooks["pre_verify"](task_id="main")
            self.assertEqual(res["action"], "continue")
        # budget exhausted -> None, but state/report must mark incomplete
        self.assertIsNone(ctx.hooks["pre_verify"](task_id="main"))
        state = json.loads((self.root / ".sdlc-risk" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["verify_incomplete"]["stage"], "verify")
        reports = list((self.root / ".sdlc-risk" / "reports").glob("*.md"))
        self.assertEqual(len(reports), 1)
        text = reports[0].read_text(encoding="utf-8")
        self.assertIn("incomplete", text)

    def test_repeat_limit_in_verify_enforce_blocks(self) -> None:
        self.ready_verify()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        # simulate same command repeats after hash; count comes from command_runs in state
        for _ in range(plugin.MAX_REPEAT_IN_VERIFY):
            res = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
            self.assertIsNone(res)
            ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
        blocked = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
        self.assertEqual(blocked["action"], "block")
        self.assertIn("code_hash", blocked["message"])

    def test_repeat_limit_in_verify_advisory_warns(self) -> None:
        self.ready_verify()
        ctx = self.ctx("advisory")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        for _ in range(plugin.MAX_REPEAT_IN_VERIFY + 2):
            res = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
            self.assertIsNone(res)
            ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
        # warning should be visible in context
        out = ctx.hooks["pre_llm_call"]()
        self.assertIn("Предупреждение", out["context"])

    def test_corrupt_state_fail_closed(self) -> None:
        self.ready_code()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        state_path = self.root / ".sdlc-risk" / "state.json"
        state_path.write_text("{broken", encoding="utf-8")
        res = ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": "x"})
        self.assertEqual(res["action"], "block")
        self.assertIn("поврежден", res["message"].lower())
        # post_tool_call не должен записывать command_runs/hash в повреждённое состояние
        ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertTrue(state.get("corrupt"))
        self.assertEqual(state.get("command_runs"), {})
        # code_hash не должен появиться как побочный эффект post_tool_call
        self.assertEqual(state.get("code_hash"), "")

    def test_corrupt_state_advisory_does_not_block_pre_tool_call(self) -> None:
        self.ready_code()
        ctx = self.ctx("advisory")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        state_path = self.root / ".sdlc-risk" / "state.json"
        state_path.write_text("{broken", encoding="utf-8")
        res = ctx.hooks["pre_tool_call"](tool_name="read_file", args={"path": "x"})
        self.assertIsNone(res)

    def test_corrupt_state_pre_verify_enforce_nudges_not_fail_open(self) -> None:
        self.ready_verify()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        state_path = self.root / ".sdlc-risk" / "state.json"
        state_path.write_text("{broken", encoding="utf-8")
        res = ctx.hooks["pre_verify"](task_id="main")
        self.assertEqual(res["action"], "continue")
        self.assertIn("поврежден", res["message"].lower())

    def test_pre_verify_nudges_on_incomplete_completion_then_reports(self) -> None:
        self.ready_verify()
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        # in verify but completion not closed
        nudge = ctx.hooks["pre_verify"](task_id="main")
        self.assertEqual(nudge["action"], "continue")
        self.assertIn("Первый блокер", nudge["message"])

        # close risks properly: all non-N/A rows pass, R5 stays N/A.
        risks = RISKS_OK
        # Replace only empty result lines (lines ending with 'Результат:')
        risks = risks.replace("- Результат:\n", "- Результат: pass\n")
        self.write("risks.md", risks)
        # credit the command after current hash
        ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "python3 -m pytest -q"})
        res = ctx.hooks["pre_verify"](task_id="main")
        self.assertIsNone(res)
        report_dir = self.root / ".sdlc-risk" / "reports"
        self.assertTrue(report_dir.exists())
        reports = list(report_dir.glob("*.md"))
        self.assertEqual(len(reports), 1)
        text = reports[0].read_text(encoding="utf-8")
        self.assertIn("## Риски", text)

    def test_pre_verify_budget_exhausted_not_verify_writes_incomplete_report(self) -> None:
        # No risks/design => stage is design, not verify.
        ctx = self.ctx("enforce")
        plugin.register(ctx)
        ctx.hooks["on_session_start"](session_id="s1")
        for _ in range(plugin.MAX_VERIFY_NUDGES):
            res = ctx.hooks["pre_verify"](task_id="main")
            self.assertEqual(res["action"], "continue")
        self.assertIsNone(ctx.hooks["pre_verify"](task_id="main"))
        state = json.loads((self.root / ".sdlc-risk" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["verify_incomplete"]["stage"], "design")
        reports = list((self.root / ".sdlc-risk" / "reports").glob("*.md"))
        self.assertEqual(len(reports), 1)
        text = reports[0].read_text(encoding="utf-8")
        self.assertIn("incomplete", text)


if __name__ == "__main__":
    unittest.main()
