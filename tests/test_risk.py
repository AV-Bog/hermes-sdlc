"""Парсер и гейты risks.md."""

from __future__ import annotations

import unittest

from helpers import sub_risk

risk = sub_risk("sdlc_risk")


def doc(text: str):
    return risk.parse_risks(text)


BASE = """## R1 — Рестарт
- Категория: Рестарт/состояние
- Неопределённость: что будет при рестарте
- Статус: допущение
- Источник/допущение: логика в памяти
- Решение: сохранять состояние
- Проверка/критерий: после рестарта данные на месте
- Covers: R1
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R2 — Время
- Категория: время/догон
- Неопределённость: догон после простоя
- Статус: найдено
- Источник/допущение: код
- Решение: вычислять от now
- Проверка/критерий: догон не дублирует
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R3 — Идемпотентность
- Категория: идемпотентность
- Неопределённость: повторный запуск
- Статус: ответ
- Источник/допущение: пользователь
- Решение: ключ идемпотентности
- Проверка/критерий: повтор не создаёт дубль
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R4 — Частичный сбой
- Категория: частичный сбой/таймаут
- Неопределённость: таймаут после записи
- Статус: допущение
- Источник/допущение: сеть
- Решение: повтор безопасен
- Проверка/критерий: нет дубля
- Команда: python3 -m pytest -q
- Результат:
- Причина:

## R5 — Чужие данные
- Категория: чужие данные
- Неопределённость: доступ к чужому ресурсу
- Статус: N/A
- Источник/допущение: нет пользователей
- Решение: не применимо
- Проверка/критерий: нет поверхности
- Команда:
- Результат:
- Причина: один локальный пользователь

## R6 — No-op
- Категория: no-op
- Неопределённость: повтор без изменений
- Статус: допущение
- Источник/допущение: спецификация
- Решение: не менять состояние
- Проверка/критерий: состояние не меняется
- Команда: python3 -m pytest -q
- Результат:
- Причина:
"""


class RiskParseTest(unittest.TestCase):
    def test_parse_canonical_blocks(self) -> None:
        parsed = doc(BASE)
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual([item.rid for item in parsed.items], ["R1", "R2", "R3", "R4", "R5", "R6"])
        self.assertEqual(parsed.items[0].covers, ("R1",))

    def test_case_and_yo_normalized(self) -> None:
        text = BASE.replace("Неопределённость:", "Неопределенность:").replace("Статус: допущение", "Статус: ДОПУЩЕНИЕ", 1)
        parsed = doc(text)
        self.assertTrue(parsed.ok, parsed.errors)
        gate = risk.inspect_design(parsed)
        self.assertTrue(gate.ok, gate.blockers)

    def test_duplicate_rid_is_error(self) -> None:
        parsed = doc(BASE + "\n## R1 — Дубль\n- Категория: no-op\n")
        self.assertFalse(parsed.ok)
        self.assertTrue(any(err["code"] == "duplicate_risk" for err in parsed.errors))

    def test_unknown_keys_ignored(self) -> None:
        text = BASE.replace("- Команда: python3 -m pytest -q", "- Команда: python3 -m pytest -q\n- Лишнее: значение", 1)
        parsed = doc(text)
        self.assertTrue(parsed.ok, parsed.errors)

    def test_covers_csv_and_unknown_id(self) -> None:
        text = BASE.replace("Covers: R1", "Covers: R1, R2")
        parsed = doc(text)
        self.assertTrue(parsed.ok, parsed.errors)
        self.assertEqual(parsed.items[0].covers, ("R1", "R2"))

        bad = doc(BASE.replace("Covers: R1", "Covers: R1,R99"))
        self.assertFalse(bad.ok)
        self.assertTrue(any(err["code"] == "unknown_cover" for err in bad.errors))

    def test_missing_file(self) -> None:
        parsed = risk.parse_risks(None)
        self.assertFalse(parsed.ok)
        gate = risk.inspect_design(parsed)
        self.assertFalse(gate.ok)


class RiskGateTest(unittest.TestCase):
    def test_plan_gate_allows_empty_solution_but_requires_basic_fields(self) -> None:
        broken = BASE.replace("- Решение: сохранять состояние\n", "", 1)
        plan = risk.inspect_plan(doc(broken))
        self.assertTrue(plan.ok, plan.blockers)  # можно писать design.md
        code = risk.inspect_code(doc(broken))
        self.assertFalse(code.ok)
        self.assertTrue(any(b["field"] == "Решение" for b in code.blockers))

    def test_open_status_blocks_code_but_not_plan(self) -> None:
        text = BASE.replace("- Статус: допущение", "- Статус: открыто", 1)
        plan = risk.inspect_plan(doc(text))
        self.assertTrue(plan.ok, plan.blockers)
        gate = risk.inspect_code(doc(text))
        self.assertFalse(gate.ok)
        self.assertTrue(any(b["code"] == "status_open" for b in gate.blockers))

    def test_na_status_requires_reason(self) -> None:
        text = BASE.replace("Причина: один локальный пользователь", "Причина:")
        gate = risk.inspect_design(doc(text))
        self.assertFalse(gate.ok)
        self.assertTrue(any(b["code"] == "na_without_reason" for b in gate.blockers))

    def test_missing_category_blocks_code_not_plan(self) -> None:
        text = BASE.replace("## R6 — No-op\n- Категория: no-op", "## R6 — No-op\n- Категория: прочее")
        plan = risk.inspect_plan(doc(text))
        self.assertTrue(plan.ok, plan.blockers)
        gate = risk.inspect_code(doc(text))
        self.assertFalse(gate.ok)
        self.assertTrue(any(b["code"] == "missing_category" and "no-op" in b["message"] for b in gate.blockers))

    def test_plan_and_code_thresholds_differ(self) -> None:
        # пустые Решение/Проверка допустимы для плана, но не для кода
        text = BASE.replace("- Решение: сохранять состояние\n", "", 1)
        parsed = doc(text)
        self.assertTrue(risk.inspect_plan(parsed).ok)
        self.assertFalse(risk.inspect_code(parsed).ok)

    def test_completion_requires_result(self) -> None:
        parsed = doc(BASE)
        gate = risk.inspect_completion(parsed, code_hash="h1", command_runs={})
        self.assertFalse(gate.ok)
        self.assertTrue(any(b["code"] == "result_empty" for b in gate.blockers))

    def test_completion_pass_requires_command_after_hash(self) -> None:
        text = BASE.replace("- Результат:\n", "- Результат: pass\n")
        gate = risk.inspect_completion(doc(text), code_hash="h2", command_runs={})
        self.assertFalse(gate.ok)
        self.assertTrue(any(b["code"] == "command_not_credited" for b in gate.blockers))

        # R5 уже имеет Статус N/A и пустой результат/команду — для завершения нужен результат N/A.
        text2 = text.replace(
            "## R5 — Чужие данные\n- Категория: чужие данные\n- Неопределённость: доступ к чужому ресурсу\n- Статус: N/A\n- Источник/допущение: нет пользователей\n- Решение: не применимо\n- Проверка/критерий: нет поверхности\n- Команда:\n- Результат: pass\n- Причина: один локальный пользователь",
            "## R5 — Чужие данные\n- Категория: чужие данные\n- Неопределённость: доступ к чужому ресурсу\n- Статус: N/A\n- Источник/допущение: нет пользователей\n- Решение: не применимо\n- Проверка/критерий: нет поверхности\n- Команда:\n- Результат: N/A\n- Причина: один локальный пользователь")
        good2 = risk.inspect_completion(doc(text2), code_hash="h2",
                                        command_runs={"python3 -m pytest -q": {"hash": "h2", "count": 1}})
        self.assertTrue(good2.ok, good2.blockers)

    def test_fail_infra_block_completion_and_need_reason(self) -> None:
        text = BASE.replace("Результат:", "Результат: fail", 1)
        # first row becomes fail but missing reason and not credited
        gate = risk.inspect_completion(doc(text), code_hash="h3",
                                       command_runs={"python3 -m pytest -q": {"hash": "h3"}})
        self.assertFalse(gate.ok)
        self.assertTrue(any(b["code"] == "missing_reason" for b in gate.blockers))
        self.assertTrue(any(b["code"] == "result_fail" for b in gate.blockers))

    def test_stale_hash_does_not_credit(self) -> None:
        text = BASE.replace("- Результат:\n", "- Результат: pass\n")
        text = text.replace(
            "## R5 — Чужие данные\n- Категория: чужие данные\n- Неопределённость: доступ к чужому ресурсу\n- Статус: N/A\n- Источник/допущение: нет пользователей\n- Решение: не применимо\n- Проверка/критерий: нет поверхности\n- Команда:\n- Результат: pass\n- Причина: один локальный пользователь",
            "## R5 — Чужие данные\n- Категория: чужие данные\n- Неопределённость: доступ к чужому ресурсу\n- Статус: N/A\n- Источник/допущение: нет пользователей\n- Решение: не применимо\n- Проверка/критерий: нет поверхности\n- Команда:\n- Результат: N/A\n- Причина: один локальный пользователь")
        gate = risk.inspect_completion(doc(text), code_hash="new",
                                       command_runs={"python3 -m pytest -q": {"hash": "old"}})
        self.assertFalse(gate.ok)
        self.assertTrue(any(b["code"] == "command_not_credited" for b in gate.blockers))

    def test_summary_is_short(self) -> None:
        gate = risk.inspect_design(doc(BASE))
        s = risk.summary(gate, "risks.md")
        self.assertLessEqual(len(s.splitlines()), 8)
        self.assertIn("риски:", s)
        self.assertIn("risks.md", s)


if __name__ == "__main__":
    unittest.main()
