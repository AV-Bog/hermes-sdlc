"""Определение этапа и разбор списка файлов из `design.md`."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from helpers import DESIGN_NO_FILES, DESIGN_OK, sub

stage = sub("sdlc_stage")


DESIGN_NUMBERED = """# Очередь задач по HTTP: дизайн

## 1. Что делаем

Сервис принимает задачи по HTTP и отдаёт результат, когда он готов.

## 2. Требования и критерии приёмки

- Принятая задача не теряется.

## 3. Архитектура

Обработчик HTTP и хранилище задач, описание словами.

### HTTP-слой

Отдельный обработчик на каждый путь.

## 7. Файлы

- server.py
- jobs.py
- `tests/test_server.py`

## 8. Вопросы и допущения

- Хранение в памяти: уточнить, нужно ли переживать перезапуск.
"""


class InspectTest(unittest.TestCase):
    def test_no_design_file_means_design_stage(self) -> None:
        result = stage.inspect(None)
        self.assertEqual(result.stage, stage.DESIGN)
        self.assertIn("design.md", result.reason)

    def test_missing_sections_keep_design_stage(self) -> None:
        result = stage.inspect("## Функциональность\n\nЗаметки.\n")
        self.assertEqual(result.stage, stage.DESIGN)
        self.assertIn("требования", result.reason)
        self.assertIn("архитектура", result.reason)

    def test_full_plan_switches_to_code(self) -> None:
        """`inspect` смотрит только на текст: сверка с диском живёт в `detect_stage`."""
        result = stage.inspect(DESIGN_OK)
        self.assertEqual(result.stage, stage.CODE)
        self.assertEqual(result.files, ("src/store.py", "src/cli.py", "tests/test_store.py"))

    def test_architecture_without_file_list_keeps_design_stage(self) -> None:
        result = stage.inspect(DESIGN_NO_FILES)
        self.assertEqual(result.stage, stage.DESIGN)
        self.assertIn("нет списка файлов", result.reason)

    def test_bold_section_names_accepted(self) -> None:
        text = ("**Функциональность**\n\nЗаметки.\n\n**Требования**\n\nСтарый файл читается.\n\n"
                "**Архитектура**\n\n- src/app.py\n\n**Вопросы и допущения**\n\nНет.\n")
        result = stage.inspect(text)
        self.assertEqual(result.missing_sections, ())
        self.assertEqual(result.stage, stage.CODE)

    def test_prose_bullets_are_not_files(self) -> None:
        text = DESIGN_NO_FILES.replace(
            "Сервер принимает задачи и складывает в очередь.",
            "Сервер принимает задачи и складывает в очередь.\n\nФайлы:\n- сервер и очередь\n- 0.1.0")
        self.assertEqual(stage.declared_files(text), ())

    def test_backticks_and_trailing_comment_are_stripped(self) -> None:
        text = DESIGN_OK
        self.assertIn("src/cli.py", stage.declared_files(text))

    def test_duplicates_collapse(self) -> None:
        text = DESIGN_OK.replace("- tests/test_store.py", "- src/store.py\n- tests/test_store.py")
        files = stage.declared_files(text)
        self.assertEqual(files.count("src/store.py"), 1)

    def test_numbered_sections_are_recognised(self) -> None:
        """Прогон M1: агент пишет `## 3. Архитектура`, и без снятия номера раздел не виден."""
        result = stage.inspect(DESIGN_NUMBERED)
        self.assertEqual(result.missing_sections, ())
        self.assertEqual(result.stage, stage.CODE)

    def test_file_list_in_own_section(self) -> None:
        result = stage.inspect(DESIGN_NUMBERED)
        self.assertEqual(result.files, ("server.py", "jobs.py", "tests/test_server.py"))

    def test_section_alias_accepted(self) -> None:
        """«Что делаем» - то же, что «Функциональность»: план читают по смыслу, не по шаблону."""
        text = DESIGN_NUMBERED
        text = text.replace("## 1. Что делаем", "## 1. Функциональность")
        self.assertEqual(stage.inspect(text).stage, stage.CODE)

    def test_links_are_not_paths(self) -> None:
        text = DESIGN_NO_FILES.replace("Сервер принимает задачи и складывает в очередь.",
                                       "- https://example.com/queue.py")
        self.assertEqual(stage.declared_files(text), ())

    def test_absolute_and_parent_paths_are_not_declared(self) -> None:
        text = (DESIGN_OK.replace("- `src/store.py`", "- /etc/config.json")
                         .replace("- src/cli.py  (новый модуль разбора аргументов)",
                                  "- /tmp/other.py")
                         .replace("- tests/test_store.py", "- ../secret.py"))
        self.assertEqual(stage.declared_files(text), ())
        self.assertEqual(stage.inspect(text).stage, stage.DESIGN)

    def test_dotted_name_is_still_a_path(self) -> None:
        """`src/v1.2/app.py` не имеет '..' как компоненту и должен остаться путём."""
        text = DESIGN_OK.replace("- `src/store.py`", "- src/v1.2/app.py")
        self.assertIn("src/v1.2/app.py", stage.declared_files(text))

    def test_root_files_without_extension_are_declared(self) -> None:
        text = DESIGN_OK.replace("- `src/store.py`", "- Dockerfile")
        self.assertIn("Dockerfile", stage.declared_files(text))
        self.assertNotIn("0.1.0", stage.declared_files(
            DESIGN_OK.replace("- `src/store.py`", "- 0.1.0")))


class DetectStageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _write_plan(self) -> None:
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")

    def _write_declared(self) -> None:
        for relative in ("src/store.py", "src/cli.py", "tests/test_store.py"):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# файл из плана\n", encoding="utf-8")

    def test_absolute_paths_do_not_move_stage_to_verify(self) -> None:
        text = (DESIGN_OK.replace("- `src/store.py`", "- /etc/config.json")
                         .replace("- src/cli.py  (новый модуль разбора аргументов)",
                                  "- /tmp/other.py")
                         .replace("- tests/test_store.py", "- ../secret.py"))
        (self.root / "design.md").write_text(text, encoding="utf-8")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.DESIGN)

    def test_declared_symlink_to_external_file_keeps_code_stage(self) -> None:
        self._write_plan()
        outside = self.root.parent / "external_store.py"
        outside.write_text("# вне\n", encoding="utf-8")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        declared = self.root / "src" / "store.py"
        declared.parent.mkdir(parents=True, exist_ok=True)
        declared.symlink_to(outside)
        result = stage.detect_stage(self.root)
        self.assertEqual(result.stage, stage.CODE)
        self.assertIn("src/store.py", result.reason)

    def test_missing_file(self) -> None:
        self.assertEqual(stage.detect_stage(self.root).stage, stage.DESIGN)

    def test_file_appears_and_stage_moves(self) -> None:
        (self.root / "design.md").write_text(DESIGN_OK, encoding="utf-8")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.CODE)

    def test_cache_notices_edited_file(self) -> None:
        path = self.root / "design.md"
        path.write_text(DESIGN_NO_FILES, encoding="utf-8")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.DESIGN)
        path.write_text(DESIGN_OK, encoding="utf-8")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.CODE)

    def test_missing_declared_files_keep_code_and_are_named(self) -> None:
        self._write_plan()
        path = self.root / "src" / "store.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# есть\n", encoding="utf-8")
        result = stage.detect_stage(self.root)
        self.assertEqual(result.stage, stage.CODE)
        self.assertIn("src/cli.py", result.reason)
        self.assertIn("tests/test_store.py", result.reason)
        self.assertNotIn("src/store.py", result.reason)
        self.assertEqual(result.files, ("src/store.py", "src/cli.py", "tests/test_store.py"))

    def test_all_declared_files_switch_to_verify(self) -> None:
        self._write_plan()
        self._write_declared()
        result = stage.detect_stage(self.root)
        self.assertEqual(result.stage, stage.VERIFY)
        self.assertEqual(result.reason, "все файлы из плана на диске")
        self.assertEqual(result.files, ("src/store.py", "src/cli.py", "tests/test_store.py"))

    def test_cache_notices_new_file_without_plan_change(self) -> None:
        """План не трогаем: кэш ключён и по состоянию объявленных файлов."""
        self._write_plan()
        self.assertEqual(stage.detect_stage(self.root).stage, stage.CODE)
        self._write_declared()
        self.assertEqual(stage.detect_stage(self.root).stage, stage.VERIFY)

    def test_cache_notices_deleted_declared_file(self) -> None:
        self._write_plan()
        self._write_declared()
        self.assertEqual(stage.detect_stage(self.root).stage, stage.VERIFY)
        (self.root / "src" / "cli.py").unlink()
        result = stage.detect_stage(self.root)
        self.assertEqual(result.stage, stage.CODE)
        self.assertIn("src/cli.py", result.reason)

    def test_hash_cache_notices_edit_with_same_mtime(self) -> None:
        plan = self.root / "design.md"
        plan.write_text(DESIGN_NO_FILES, encoding="utf-8")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.DESIGN)
        stat = plan.stat()
        plan.write_text(DESIGN_OK, encoding="utf-8")
        os.utime(plan, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(stage.detect_stage(self.root).stage, stage.CODE)

    def test_unreadable_plan_drops_cache(self) -> None:
        plan = self.root / "design.md"
        plan.write_text(DESIGN_OK, encoding="utf-8")
        key = str(plan)
        self.assertEqual(stage.detect_stage(self.root).stage, stage.CODE)
        self.assertIn(key, stage._CACHE)
        plan.unlink()
        plan.symlink_to(self.root / "missing.md")
        self.assertEqual(stage.detect_stage(self.root).stage, stage.DESIGN)
        self.assertNotIn(key, stage._CACHE)


if __name__ == "__main__":
    unittest.main()
