"""Стадии с учётом risks.md и design.md."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from helpers import sub_risk

stage = sub_risk("sdlc_stage")
risk = sub_risk("sdlc_risk")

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


class StageRiskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, name: str, text: str) -> None:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_no_risks_means_design(self) -> None:
        ins = stage.detect_stage(self.root)
        self.assertEqual(ins.stage, stage.DESIGN)
        self.assertFalse(ins.plan_ok)
        self.assertFalse(ins.code_ok)
        self.assertIn("risks.md", ins.reason)

    def test_invalid_risks_blocks_design_even_if_design_present(self) -> None:
        self.write("risks.md", "## R1\n- Статус: открыто\n")
        self.write("design.md", DESIGN_OK)
        ins = stage.detect_stage(self.root)
        self.assertEqual(ins.stage, stage.DESIGN)
        self.assertFalse(ins.plan_ok)
        self.assertFalse(ins.code_ok)

    def test_valid_risks_but_no_design_is_design(self) -> None:
        self.write("risks.md", RISKS_OK)
        ins = stage.detect_stage(self.root)
        self.assertEqual(ins.stage, stage.DESIGN)
        self.assertTrue(ins.plan_ok)
        self.assertTrue(ins.code_ok)
        self.assertFalse(ins.design_ok)

    def test_valid_risks_and_design_missing_files_is_code(self) -> None:
        self.write("risks.md", RISKS_OK)
        self.write("design.md", DESIGN_OK)
        ins = stage.detect_stage(self.root)
        self.assertEqual(ins.stage, stage.CODE)
        self.assertTrue(ins.plan_ok)
        self.assertTrue(ins.code_ok)
        self.assertTrue(ins.design_ok)

    def test_all_files_present_is_verify(self) -> None:
        self.write("risks.md", RISKS_OK)
        self.write("design.md", DESIGN_OK)
        self.write("src/app.py", "print('ok')\n")
        ins = stage.detect_stage(self.root)
        self.assertEqual(ins.stage, stage.VERIFY)

    def test_invalid_risks_degrades_to_design(self) -> None:
        self.write("risks.md", RISKS_OK)
        self.write("design.md", DESIGN_OK)
        self.write("src/app.py", "print('ok')\n")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.VERIFY)
        # break risks after verify
        self.write("risks.md", "битый")
        ins = stage.detect_stage(self.root)
        self.assertEqual(ins.stage, stage.DESIGN)
        self.assertFalse(ins.plan_ok)
        self.assertFalse(ins.code_ok)

    def test_plan_ok_allows_design_but_code_gate_blocks_code(self) -> None:
        # базовая фиксация есть, но решений/проверок/категорий нет -> можно писать design.md, но не кодить
        risks = """## R1 — Риск
- Категория: Рестарт/состояние
- Неопределённость: что-то
- Статус: открыто
- Источник/допущение: наблюдение
- Решение:
- Проверка/критерий:
- Команда:
- Результат:
- Причина:
"""
        self.write("risks.md", risks)
        ins = stage.detect_stage(self.root)
        self.assertEqual(ins.stage, stage.DESIGN)
        self.assertTrue(ins.plan_ok)
        self.assertFalse(ins.code_ok)
        # design.md можно писать (plan gate ok)
        self.write("design.md", DESIGN_OK)
        ins2 = stage.detect_stage(self.root)
        self.assertEqual(ins2.stage, stage.DESIGN)
        self.assertTrue(ins2.plan_ok)
        self.assertFalse(ins2.code_ok)

    def test_cache_notices_risks_change(self) -> None:
        self.write("risks.md", RISKS_OK)
        self.write("design.md", DESIGN_OK)
        self.write("src/app.py", "print('ok')\n")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.VERIFY)
        self.write("risks.md", RISKS_OK.replace("Статус: допущение", "Статус: открыто", 1))
        self.assertEqual(stage.detect_stage(self.root).stage, stage.DESIGN)


if __name__ == "__main__":
    unittest.main()
