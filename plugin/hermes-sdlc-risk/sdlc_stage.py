"""Этап работы выводится из файлов проекта, а не хранится счётчиком.

Три этапа: `design`, `code`, `verify`.
- `design`: нет валидного `risks.md` или нет валидного `design.md`.
- `code`: planning+design валидны, но не все объявленные файлы есть на диске.
- `verify`: planning+design валидны и все объявленные файлы есть на диске.

Порог planning: `inspect_design(risks) == inspect_code(risks)`.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional, Tuple

from . import sdlc_risk as risk_mod

DESIGN = "design"
CODE = "code"
VERIFY = "verify"

DESIGN_FILE = "design.md"
RISKS_FILE = risk_mod.RISKS_FILE
ARCH_SECTION = "архитектура"

SECTIONS: Tuple[str, ...] = ("функциональность", "требования", "архитектура", "вопросы и допущения")

CODE_EXTENSIONS = frozenset({
    ".py", ".pyx", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".rb", ".java",
    ".kt", ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".sh", ".sql", ".html",
    ".css", ".scss", ".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".txt", ".md", ".adoc",
})

_HEADER = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*$")
_BOLD_HEADER = re.compile(r"^\s{0,3}\*\*(.+?)\*\*\s*:?\s*$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_PATH_LIKE = re.compile(r"^[A-Za-z0-9_./-]+$")
_VERSION = re.compile(r"^\d+(?:\.\d+)+$")
_ENUMERATION = re.compile(r"^(?:раздел\s*)?\d+[.)]?\s+")

ALIASES = {
    "что делаем": "функциональность",
    "функционал": "функциональность",
    "функциональность и поведение": "функциональность",
    "требования и критерии приемки": "требования",
    "критерии приемки": "требования",
    "вопросы": "вопросы и допущения",
    "допущения": "вопросы и допущения",
}

FILE_SECTIONS: Tuple[str, ...] = (ARCH_SECTION, "файлы", "файлы проекта", "список файлов")
ROOT_FILE_NAMES = frozenset({
    "Dockerfile", "Makefile", "LICENSE", "README", ".env", ".gitignore", ".dockerignore",
    "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "pom.xml", "build.gradle", "Gemfile",
    "package.json", "Procfile",
})


@dataclass(frozen=True)
class DesignInspection:
    ok: bool
    reason: str
    files: Tuple[str, ...] = ()
    missing_sections: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Inspection:
    """Что показал осмотр проекта: этап, причина и объявленные файлы."""

    stage: str
    reason: str
    files: Tuple[str, ...] = ()
    missing_sections: Tuple[str, ...] = ()
    design_ok: bool = False
    risk_gate: Optional[risk_mod.Gate] = None
    plan_ok: bool = False
    code_ok: bool = False


def _normalise(text: str) -> str:
    value = " ".join(text.replace("ё", "е").replace("Ё", "Е").split()).strip(" :#").lower()
    value = _ENUMERATION.sub("", value).strip(" :#")
    return ALIASES.get(value, value)


def sections(text: str) -> Tuple[Tuple[str, int], ...]:
    found = []
    for index, line in enumerate(text.splitlines()):
        match = _HEADER.match(line)
        name = match.group(2) if match else None
        if name is None:
            bold = _BOLD_HEADER.match(line)
            name = bold.group(1) if bold else None
        if name is None:
            continue
        normalised = _normalise(name)
        if normalised:
            found.append((normalised, index))
    return tuple(found)


def _section_body(text: str, headers: Tuple[Tuple[str, int], ...], name: str) -> str:
    lines = text.splitlines()
    for position, (header, index) in enumerate(headers):
        if header != name:
            continue
        end = headers[position + 1][1] if position + 1 < len(headers) else len(lines)
        return "\n".join(lines[index + 1:end])
    return ""


def _looks_like_path(candidate: str) -> bool:
    if not candidate or candidate.startswith(("http://", "https://")):
        return False
    if _VERSION.match(candidate) or not _PATH_LIKE.match(candidate):
        return False
    pure = PurePosixPath(candidate)
    if pure.is_absolute() or ".." in pure.parts:
        return False
    return ("/" in candidate or candidate in ROOT_FILE_NAMES
            or Path(candidate).suffix.lower() in CODE_EXTENSIONS)


def _inside_root(root: Path, relative: str) -> bool:
    try:
        (root / relative).resolve().relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def declared_files(text: str) -> Tuple[str, ...]:
    headers = sections(text)
    seen, files = set(), []
    for section in FILE_SECTIONS:
        for line in _section_body(text, headers, section).splitlines():
            match = _BULLET.match(line)
            if not match:
                continue
            raw = match.group(1).strip().strip("`'\"").strip()
            candidate = raw.split()[0].strip("`'\",;").rstrip(".") if raw else ""
            if not _looks_like_path(candidate):
                continue
            normalised = str(Path(candidate))
            if normalised not in seen:
                seen.add(normalised)
                files.append(normalised)
    return tuple(files)


def inspect_design(text: Optional[str]) -> DesignInspection:
    if text is None:
        return DesignInspection(False, "нет design.md")
    headers = sections(text)
    present = {name for name, _ in headers}
    missing = tuple(section for section in SECTIONS if section not in present)
    if missing:
        return DesignInspection(False, "в design.md нет разделов: " + ", ".join(missing),
                                missing_sections=missing)
    files = declared_files(text)
    if not files:
        return DesignInspection(False, "в разделе «Архитектура» нет списка файлов")
    return DesignInspection(True, "план объявлен: " + ", ".join(files), files=files)


def _file_state(root: Path, relative: str) -> Tuple[str, bool, Optional[int]]:
    path = root / relative
    try:
        info = path.lstat()
    except OSError:
        return (relative, False, None)
    if not stat.S_ISREG(info.st_mode):
        return (relative, False, None)
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return (relative, False, None)
    return (relative, True, info.st_mtime_ns)


def _files_state(root: Path, files: Tuple[str, ...]) -> Tuple[Tuple[str, bool, Optional[int]], ...]:
    return tuple(_file_state(root, relative) for relative in files)


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except OSError:
        return None


def detect_stage(root: Path) -> Inspection:
    """Осмотр корня проекта: этап зависит от risks.md, design.md и файлов плана."""
    root = Path(root)
    design_path = root / DESIGN_FILE
    risks_path = root / RISKS_FILE
    design_bytes = _read_bytes(design_path)
    risks_bytes = _read_bytes(risks_path)
    design_hash = _hash_bytes(design_bytes) if design_bytes is not None else "missing"
    risks_hash = _hash_bytes(risks_bytes) if risks_bytes is not None else "missing"
    key = str(root)

    cached = _CACHE.get(key)
    if cached is not None and cached[0] == design_hash and cached[1] == risks_hash:
        state = _files_state(root, cached[2].files)
        if cached[3] == state:
            return cached[4]

    risks_doc = risk_mod.parse_risks(
        risks_bytes.decode("utf-8", errors="replace") if risks_bytes is not None else None,
        source=RISKS_FILE)
    plan_gate = risk_mod.inspect_plan(risks_doc)
    code_gate = risk_mod.inspect_code(risks_doc)
    plan_ok = plan_gate.ok
    code_ok = code_gate.ok

    design = inspect_design(design_bytes.decode("utf-8", errors="replace")
                            if design_bytes is not None else None)

    # Для code/verify нужен code_gate; для записи design.md достаточно plan_gate.
    if not code_ok:
        # Если design уже валиден, показываем риск-блокер для перехода к коду.
        # Если design ещё нет — показываем либо plan-блокер, либо отсутствие design.
        if not plan_ok:
            reason = f"risks.md: {plan_gate.reason}"
            gate = plan_gate
        elif not design.ok:
            reason = design.reason
            gate = code_gate
        else:
            reason = f"risks.md: {code_gate.reason}"
            gate = code_gate
        result = Inspection(DESIGN, reason, files=design.files,
                            missing_sections=design.missing_sections,
                            design_ok=design.ok, risk_gate=gate,
                            plan_ok=plan_ok, code_ok=code_ok)
    elif not design.ok:
        result = Inspection(DESIGN, design.reason, files=design.files,
                            missing_sections=design.missing_sections,
                            design_ok=False, risk_gate=code_gate,
                            plan_ok=plan_ok, code_ok=code_ok)
    else:
        unsafe = tuple(relative for relative in design.files if not _inside_root(root, relative))
        if unsafe:
            result = Inspection(CODE, "в плане объявлены пути вне проекта: " + ", ".join(unsafe),
                                files=design.files, design_ok=True,
                                risk_gate=code_gate, plan_ok=plan_ok, code_ok=code_ok)
        else:
            missing = tuple(relative for relative in design.files
                            if not _file_state(root, relative)[1])
            if missing:
                result = Inspection(CODE, "в плане объявлены файлы, которых нет на диске: "
                                    + ", ".join(missing), files=design.files,
                                    design_ok=True, risk_gate=code_gate,
                                    plan_ok=plan_ok, code_ok=code_ok)
            else:
                result = Inspection(VERIFY, "все файлы из плана на диске", files=design.files,
                                    design_ok=True, risk_gate=code_gate,
                                    plan_ok=plan_ok, code_ok=code_ok)

    state = _files_state(root, design.files)
    _CACHE[key] = (design_hash, risks_hash, design, state, result)
    return result


def load_risks(root: Path) -> risk_mod.RisksDoc:
    return risk_mod.load_doc(root)


_CACHE: dict = {}
