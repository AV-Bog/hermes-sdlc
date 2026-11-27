"""Права по этапам: что закрыто, что открыто и всегда ли есть текст отказа."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from helpers import sub

guard = sub("sdlc_guard")
stage_mod = sub("sdlc_stage")


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "design.md").write_text("# План\n", encoding="utf-8")

    def allowed(self, stage: str, tool: str, args: dict | None = None,
                declared: tuple[str, ...] = (), **kwargs) -> bool:
        return guard.check(stage, tool, args or {}, self.root, self.root,
                           declared=declared, **kwargs).allowed

    def verdict(self, stage: str, tool: str, args: dict | None = None,
                declared: tuple[str, ...] = ()):
        return guard.check(stage, tool, args or {}, self.root, self.root, declared=declared)

    def test_design_blocks_execution_tools(self) -> None:
        for tool in ("terminal", "execute_code", "browser_exec", "computer_use"):
            self.assertFalse(self.allowed(stage_mod.DESIGN, tool), tool)

    def test_design_allows_reading(self) -> None:
        for tool in ("read_file", "search_files", "todo_list", "clarify", "delegate_task"):
            self.assertTrue(self.allowed(stage_mod.DESIGN, tool), tool)

    def test_design_allows_writing_the_plan(self) -> None:
        self.assertTrue(self.allowed(stage_mod.DESIGN, "write_file", {"path": "design.md"}))
        self.assertTrue(self.allowed(
            stage_mod.DESIGN, "patch", {"path": str(self.root / "design.md")}))

    def test_design_blocks_code_writes(self) -> None:
        for path in ("src/app.py", "notes.py", "tests/test_new.py"):
            self.assertFalse(self.allowed(stage_mod.DESIGN, "write_file", {"path": path}), path)

    def test_design_blocks_path_escaping_the_project(self) -> None:
        self.assertFalse(self.allowed(
            stage_mod.DESIGN, "write_file", {"path": "../../design.md"}))
        self.assertFalse(self.allowed(stage_mod.DESIGN, "write_file", {"path": "/tmp/design.md"}))

    def test_write_tool_without_path_is_blocked_with_message(self) -> None:
        for stage in (stage_mod.DESIGN, stage_mod.CODE, stage_mod.VERIFY):
            verdict = self.verdict(stage, "write_file", {})
            self.assertFalse(verdict.allowed, stage)
            self.assertGreater(len(verdict.message), 40, stage)

    def test_alternative_path_keys_are_checked(self) -> None:
        for args in ({"file_path": "src/app.py"}, {"target": "src/app.py"},
                     {"filename": "src/app.py"}):
            self.assertFalse(self.allowed(stage_mod.DESIGN, "write_file", args), args)

    def test_nested_args_are_checked(self) -> None:
        cases = ({"args": {"path": "src/app.py"}},
                 {"input": {"file_path": "src/app.py"}},
                 {"params": {"target": "src/app.py"}},
                 {"args": {"input": {"path": "src/app.py"}}})
        for args in cases:
            self.assertFalse(self.allowed(stage_mod.DESIGN, "write_file", args), args)

    def test_write_like_extra_tool_needs_path(self) -> None:
        extra = frozenset({"mcp_writer"})
        self.assertFalse(guard.check(stage_mod.DESIGN, "mcp_writer", {}, self.root, self.root,
                                     extra_tools=extra).allowed)
        self.assertFalse(guard.check(stage_mod.DESIGN, "mcp_writer",
                                     {"file_path": "src/app.py"}, self.root, self.root,
                                     extra_tools=extra).allowed)
        self.assertTrue(guard.check(stage_mod.DESIGN, "mcp_query", {}, self.root, self.root,
                                    extra_tools=frozenset({"mcp_query"})).allowed)

    def test_symlink_escape_is_blocked_on_every_writing_stage(self) -> None:
        outside = self.root.parent / "outside.py"
        outside.write_text("# вне корня\n", encoding="utf-8")
        link = self.root / "link.py"
        link.symlink_to(outside)
        for stage in (stage_mod.DESIGN, stage_mod.CODE, stage_mod.VERIFY):
            verdict = self.verdict(stage, "write_file", {"path": "link.py"}, ("link.py",))
            self.assertFalse(verdict.allowed, stage)
            self.assertIn("симлинк", verdict.message)
        self.assertEqual(outside.read_text(encoding="utf-8"), "# вне корня\n")

    def test_symlinked_parent_directory_escape_is_blocked(self) -> None:
        outside = self.root.parent / "escape_dir"
        outside.mkdir(exist_ok=True)
        (self.root / "linkdir").symlink_to(outside, target_is_directory=True)
        verdict = self.verdict(stage_mod.CODE, "write_file", {"path": "linkdir/new.py"},
                               ("linkdir/new.py",))
        self.assertFalse(verdict.allowed)
        self.assertIn("симлинк", verdict.message)

    def test_code_allows_writes_and_terminal(self) -> None:
        self.assertTrue(self.allowed(stage_mod.CODE, "write_file", {"path": "src/app.py"}))
        self.assertTrue(self.allowed(stage_mod.CODE, "terminal"))

    def test_code_still_blocks_unlisted_tools(self) -> None:
        self.assertFalse(self.allowed(stage_mod.CODE, "browser_exec"))

    def test_extra_tools_extend_the_list(self) -> None:
        self.assertFalse(self.allowed(stage_mod.DESIGN, "mcp_query"))
        self.assertTrue(self.allowed(stage_mod.DESIGN, "mcp_query",
                                     extra_tools=frozenset({"mcp_query"})))

    def test_design_behaviour_unchanged_with_declared(self) -> None:
        """Список файлов не ослабляет план: править по-прежнему можно только design.md."""
        declared = ("src/app.py",)
        self.assertFalse(self.allowed(stage_mod.DESIGN, "write_file",
                                      {"path": "src/app.py"}, declared))
        self.assertTrue(self.allowed(stage_mod.DESIGN, "write_file",
                                     {"path": "design.md"}, declared))

    def test_code_blocks_path_outside_declared(self) -> None:
        declared = ("src/app.py",)
        verdict = self.verdict(stage_mod.CODE, "write_file",
                               {"path": "src/other.py"}, declared)
        self.assertFalse(verdict.allowed)
        self.assertIn("src/other.py", verdict.message)
        self.assertIn("src/app.py", verdict.message)

    def test_code_allows_declared_path_and_plan(self) -> None:
        declared = ("src/app.py", "tests/test_app.py")
        self.assertTrue(self.allowed(stage_mod.CODE, "write_file",
                                     {"path": "src/app.py"}, declared))
        self.assertTrue(self.allowed(stage_mod.CODE, "patch",
                                     {"path": str(self.root / "tests" / "test_app.py")},
                                     declared))
        self.assertTrue(self.allowed(stage_mod.CODE, "write_file",
                                     {"path": "design.md"}, declared))
        self.assertTrue(self.allowed(stage_mod.CODE, "terminal", {}, declared))

    def test_verify_blocks_new_file(self) -> None:
        """Все объявленные файлы есть на диске, но новый файл создавать нельзя."""
        declared = ("src/app.py",)
        path = self.root / "src" / "app.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# есть\n", encoding="utf-8")
        verdict = self.verdict(stage_mod.VERIFY, "write_file", {"path": "src/new.py"}, declared)
        self.assertFalse(verdict.allowed)
        self.assertIn("новый файл", verdict.message)
        self.assertIn("src/new.py", verdict.message)
        self.assertIn("src/app.py", verdict.message)

    def test_verify_blocks_undeclared_even_if_file_exists(self) -> None:
        declared = ("src/app.py",)
        path = self.root / "src" / "other.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# есть\n", encoding="utf-8")
        verdict = self.verdict(stage_mod.VERIFY, "patch", {"path": "src/other.py"}, declared)
        self.assertFalse(verdict.allowed)
        self.assertIn("не объявлен", verdict.message)

    def test_verify_blocks_design_md(self) -> None:
        declared = ("src/app.py",)
        path = self.root / "src" / "app.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# есть\n", encoding="utf-8")
        verdict = self.verdict(stage_mod.VERIFY, "write_file", {"path": "design.md"}, declared)
        self.assertFalse(verdict.allowed)
        self.assertIn("design.md", verdict.message)
        self.assertIn("проверку", verdict.message)

    def test_verify_allows_existing_declared_file_and_terminal(self) -> None:
        declared = ("src/app.py", "tests/test_app.py")
        for relative in declared:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# есть\n", encoding="utf-8")
        self.assertTrue(self.allowed(stage_mod.VERIFY, "write_file",
                                     {"path": "src/app.py"}, declared))
        self.assertTrue(self.allowed(stage_mod.VERIFY, "patch",
                                     {"path": str(self.root / "tests" / "test_app.py")},
                                     declared))
        self.assertTrue(self.allowed(stage_mod.VERIFY, "terminal", {}, declared))

    def test_verify_blocks_new_file_from_list(self) -> None:
        declared = ("src/app.py",)
        verdict = self.verdict(stage_mod.VERIFY, "write_file", {"path": "src/app.py"}, declared)
        self.assertFalse(verdict.allowed)
        self.assertIn("новый файл", verdict.message)

    def test_every_refusal_has_a_message(self) -> None:
        """Блок без текста ядро отбрасывает молча: пустой `message` равен выключенной защите."""
        cases = [(stage_mod.DESIGN, "terminal", {}, ()),
                 (stage_mod.DESIGN, "write_file", {"path": "src/app.py"}, ()),
                 (stage_mod.DESIGN, "browser_exec", {}, ()),
                 (stage_mod.DESIGN, "mcp_query", {}, ()),
                 (stage_mod.CODE, "write_file", {"path": "src/other.py"}, ("src/app.py",)),
                 (stage_mod.VERIFY, "write_file", {"path": "design.md"}, ("src/app.py",)),
                 (stage_mod.VERIFY, "write_file", {"path": "src/new.py"}, ("src/app.py",)),
                 (stage_mod.VERIFY, "browser_exec", {}, ("src/app.py",))]
        for stage_name, tool, args, declared in cases:
            verdict = self.verdict(stage_name, tool, args, declared)
            self.assertFalse(verdict.allowed, tool)
            self.assertGreater(len(verdict.message), 40, tool)
            self.assertNotIn("  ", verdict.message)

    def test_v4a_patch_headers_are_all_checked(self) -> None:
        patch = ("*** Begin Patch\n"
                 "*** Add File: src/app.py\n"
                 "+code\n"
                 "*** End Patch\n")
        verdict = self.verdict(stage_mod.DESIGN, "patch",
                               {"path": "design.md", "patch": patch})
        self.assertFalse(verdict.allowed)
        self.assertIn("src/app.py", verdict.message)

    def test_v4a_patch_cannot_edit_plan_during_verify(self) -> None:
        declared = ("src/app.py",)
        path = self.root / "src" / "app.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# есть\n", encoding="utf-8")
        patch = ("*** Begin Patch\n"
                 "*** Update File: design.md\n"
                 "+# подмена\n"
                 "*** End Patch\n")
        verdict = self.verdict(stage_mod.VERIFY, "patch", {"patch": patch}, declared)
        self.assertFalse(verdict.allowed)
        self.assertIn("design.md", verdict.message)

    def test_v4a_rename_checks_both_names(self) -> None:
        patch = ("*** Begin Patch\n"
                 "*** Move File: design.md -> src/app.py\n"
                 "*** End Patch\n")
        verdict = self.verdict(stage_mod.DESIGN, "patch", {"patch": patch})
        self.assertFalse(verdict.allowed)
        self.assertIn("src/app.py", verdict.message)

    def test_every_path_key_is_checked(self) -> None:
        verdict = self.verdict(stage_mod.DESIGN, "write_file",
                               {"path": "design.md", "file_path": "src/app.py"})
        self.assertFalse(verdict.allowed)
        self.assertIn("src/app.py", verdict.message)

    def test_non_string_paths_are_refused(self) -> None:
        for args in ({"path": None}, {"path": b"src/app.py"},
                     {"path": ["design.md", "src/app.py"]}):
            verdict = self.verdict(stage_mod.DESIGN, "write_file", args)
            self.assertFalse(verdict.allowed, args)
            self.assertTrue(verdict.message, args)

    def test_dotdot_after_symlink_is_blocked(self) -> None:
        outside = self.root.parent / "escape_dir"
        outside.mkdir(exist_ok=True)
        (self.root / "linkdir").symlink_to(outside, target_is_directory=True)
        verdict = self.verdict(stage_mod.CODE, "write_file", {"path": "linkdir/../new.py"},
                               ("new.py",))
        self.assertFalse(verdict.allowed)
        self.assertIn("симлинк", verdict.message)

    def test_direct_escape_is_blocked_on_code_and_verify(self) -> None:
        for stage_name in (stage_mod.CODE, stage_mod.VERIFY):
            for raw in ("../evil.py", "/tmp/evil.py"):
                verdict = self.verdict(stage_name, "write_file", {"path": raw}, ("evil.py",))
                self.assertFalse(verdict.allowed, (stage_name, raw))
                self.assertIn("вне корня", verdict.message)


if __name__ == "__main__":
    unittest.main()
