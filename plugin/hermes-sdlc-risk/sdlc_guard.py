"""Права по этапам для hermes-sdlc-risk.

Отличия от hermes-sdlc:
- артефакты проекта: `design.md` + `risks.md`;
- `risks.md` разрешён в design/code/verify;
- `design.md` в design разрешён только когда planning gate (`inspect_design`) ok;
- `design.md` в code разрешён (redesign), в verify запрещён;
- код/terminal/execute_code в design запрещены;
- проверяются все пути в вызове (включая V4A/вложенные args).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, FrozenSet, Mapping, Optional, Tuple

from .sdlc_stage import CODE, DESIGN, DESIGN_FILE, RISKS_FILE, VERIFY

STAGE_LABEL = {DESIGN: "план", CODE: "код", VERIFY: "проверка"}

READ_TOOLS: FrozenSet[str] = frozenset({
    "read_file", "search_files", "skill_view", "skills_list", "todo_list", "clarify",
    "web_search", "web_extract",
})

PATH_TOOLS: FrozenSet[str] = frozenset({"write_file", "patch"})

PATH_KEYS = ("path", "file_path", "target", "filename")
NESTED_KEYS = ("args", "input", "params", "options")
WRITE_HINTS = ("write", "patch", "edit", "create", "save", "delete", "remove", "move",
               "copy", "replace")

_V4A_HEADER = re.compile(
    r"^\*{3}\s*(?:Update|Add|Delete|Move)\s+File:\s*(.+?)\s*$", re.MULTILINE)
_V4A_RENAME = re.compile(r"^(.+?)\s*->\s*(.+)$")

STAGE_TOOLS: Mapping[str, FrozenSet[str]] = {
    DESIGN: READ_TOOLS | PATH_TOOLS | {"delegate_task"},
    CODE: READ_TOOLS | PATH_TOOLS | {"terminal", "execute_code", "delegate_task"},
    VERIFY: READ_TOOLS | PATH_TOOLS | {"terminal", "execute_code", "delegate_task"},
}

EXPECTATION = {
    DESIGN: "Сейчас ожидается валидный risks.md, затем design.md с функциональностью, "
            "требованиями, архитектурой и списком файлов.",
    CODE: "План и риски валидны, идёт реализация файлов из списка плана.",
    VERIFY: "Все файлы из плана на диске: запускайте проверки, фиксируйте результат в risks.md "
            "и правьте только существующие файлы из списка плана.",
}


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    message: str = ""


def stage_label(stage: str) -> str:
    return STAGE_LABEL.get(stage, stage)


def _v4a_paths(args: Mapping[str, Any]) -> Tuple[str, ...]:
    text = args.get("patch")
    if not isinstance(text, str) or "*** Begin Patch" not in text:
        return ()
    found: list[str] = []
    for match in _V4A_HEADER.finditer(text):
        header = match.group(1).strip().strip("`'\"")
        rename = _V4A_RENAME.match(header)
        candidates = rename.groups() if rename else (header,)
        found.extend(item.strip().strip("`'\"") for item in candidates if item.strip())
    return tuple(found)


def extract_paths(args: Optional[Mapping[str, Any]], depth: int = 0) -> Tuple[str, ...]:
    if not args or depth > 3 or not isinstance(args, Mapping):
        return ()
    found: list[str] = []
    for key in PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            found.append(value.strip())
    for key in NESTED_KEYS:
        nested = args.get(key)
        if isinstance(nested, Mapping):
            found.extend(extract_paths(nested, depth + 1))
    found.extend(_v4a_paths(args))
    return tuple(dict.fromkeys(found))


def extract_path(args: Optional[Mapping[str, Any]], depth: int = 0) -> Optional[str]:
    paths = extract_paths(args, depth)
    return paths[0] if paths else None


def requires_path(tool: str) -> bool:
    name = tool.lower()
    return tool in PATH_TOOLS or any(hint in name for hint in WRITE_HINTS)


def candidate_path(raw: str, cwd: Path) -> Optional[Path]:
    text = (raw or "").strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    return candidate if candidate.is_absolute() else cwd / candidate


def target_path(raw: str, root: Path, cwd: Path) -> Optional[Path]:
    candidate = candidate_path(raw, cwd)
    if candidate is None:
        return None
    try:
        return Path(os.path.abspath(os.fspath(candidate)))
    except (OSError, ValueError):
        return None


def resolved_target(raw: str, cwd: Path) -> Optional[Path]:
    candidate = candidate_path(raw, cwd)
    if candidate is None:
        return None
    try:
        return candidate.resolve()
    except (OSError, RuntimeError):
        return None


def escape_target(lexical: Path, root: Path) -> Optional[Path]:
    root_abs = Path(os.path.abspath(os.fspath(root)))
    try:
        lexical.relative_to(root_abs)
    except ValueError:
        return None
    try:
        resolved = lexical.resolve()
    except (OSError, RuntimeError):
        return None
    try:
        resolved.relative_to(Path(root).resolve())
    except ValueError:
        return resolved
    return None


def _display(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _allowed_example(root: Path, declared: Tuple[str, ...]) -> str:
    for relative in declared:
        if (root / relative).exists():
            return (f"Например, можно поправить существующий файл {relative}, "
                    f"запустить проверку или дописать {RISKS_FILE}.")
    return (f"Например, можно запустить проверку, дописать {RISKS_FILE} или поправить "
            f"существующий файл из списка плана.")


def _is_risks(relative: str) -> bool:
    return relative == RISKS_FILE


def _is_design(relative: str) -> bool:
    return relative == DESIGN_FILE


def check(
    stage: str,
    tool: str,
    args: Optional[Mapping[str, Any]],
    root: Path,
    cwd: Optional[Path] = None,
    extra_tools: FrozenSet[str] = frozenset(),
    declared: Tuple[str, ...] = (),
    plan_ok: bool = False,
) -> Verdict:
    allowed = STAGE_TOOLS.get(stage, READ_TOOLS) | set(extra_tools)
    label = stage_label(stage)
    if tool not in allowed:
        return Verdict(False, (
            f"Этап «{label}»: вызов {tool} закрыт. Разрешено: {', '.join(sorted(allowed))}. "
            f"{EXPECTATION.get(stage, '')}").strip())

    if requires_path(tool):
        raws = extract_paths(args)
        if not raws:
            return Verdict(False, (
                f"Этап «{label}»: инструмент {tool} меняет файлы, но путь не указан. "
                f"Передайте path/file_path/target/filename, вложенный args или заголовки "
                f"V4A Patch. {EXPECTATION.get(stage, '')}").strip())
        cwd_path = Path(cwd or Path.cwd())
        root_abs = Path(os.path.abspath(os.fspath(root)))
        root_real = Path(root).resolve()
        for raw in raws:
            target = target_path(raw, root, cwd_path)
            if target is None:
                return Verdict(False, (
                    f"Этап «{label}»: не удалось определить путь для {tool} из аргументов. "
                    f"Передайте явный путь внутри проекта."))
            try:
                relative = str(target.relative_to(root_abs))
            except ValueError:
                return Verdict(False, (
                    f"Этап «{label}»: путь {raw} ведёт вне корня проекта. "
                    f"Запись разрешена только внутри {root_abs}. "
                    f"{EXPECTATION.get(stage, '')}").strip())
            actual = resolved_target(raw, cwd_path)
            if actual is None:
                return Verdict(False, (
                    f"Этап «{label}»: не удалось разыменовать путь {raw}. "
                    f"Передайте обычный файл внутри проекта."))
            try:
                actual.relative_to(root_real)
            except ValueError:
                return Verdict(False, (
                    f"Этап «{label}»: путь {_display(target, root_abs)} ведёт через симлинк "
                    f"вне корня ({_display(actual, root_real)}). "
                    f"Запись через симлинк запрещена."))

            if _is_risks(relative):
                continue

            if stage == DESIGN:
                if _is_design(relative):
                    if not plan_ok:
                        return Verdict(False, (
                            f"Этап «{label}»: {DESIGN_FILE} можно писать только после базовой фиксации рисков "
                            f"в {RISKS_FILE} (R#, неопределённость, источник/допущение, статус). "
                            f"Сначала закройте блокеры рисков."))
                    continue
                return Verdict(False, (
                    f"Этап «{label}»: менять можно только {RISKS_FILE}"
                    + (f" и {DESIGN_FILE} (после валидного {RISKS_FILE})" if plan_ok else "")
                    + f", а этот вызов меняет {_display(target, root_abs)}. "
                    f"{EXPECTATION.get(stage, '')}").strip())

            if stage == VERIFY and _is_design(relative):
                return Verdict(False, (
                    f"Этап «{label}»: {DESIGN_FILE} на этапе проверки не правится. "
                    f"{_allowed_example(root_abs, declared)}"))

            if _is_design(relative):
                continue  # code: redesign allowed

            if stage == VERIFY and not actual.exists():
                return Verdict(False, (
                    f"Этап «{label}»: новый файл {relative} создавать нельзя. "
                    f"{_allowed_example(root_abs, declared)}"))
            if declared and relative not in declared:
                return Verdict(False, (
                    f"Этап «{label}»: файл {relative} не объявлен в {DESIGN_FILE}. "
                    f"Например, можно записать объявленный в плане файл {declared[0]}."))
    return Verdict(True)
