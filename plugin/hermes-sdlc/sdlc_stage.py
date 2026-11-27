"""Этап работы выводится из файлов проекта, а не хранится счётчиком.

Три этапа: `design`, `code`, `verify`. Вход в `code` - `design.md` с обязательными разделами
и списком файлов; вход в `verify` - все объявленные файлы на диске. `inspect()` смотрит только
на текст плана и по-прежнему возвращает `code`: сверка с диском живёт в `detect_stage()`.
"""

from __future__ import annotations

import hashlib
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional, Tuple

DESIGN = "design"
CODE = "code"
VERIFY = "verify"

DESIGN_FILE = "design.md"
ARCH_SECTION = "архитектура"

# Разделы, без которых план не считается планом (§5 docs/decisions.md).
SECTIONS: Tuple[str, ...] = ("функциональность", "требования", "архитектура", "вопросы и допущения")

# Расширения, по которым строка списка считается объявленным файлом. Список закрытый: иначе
# строкой пути становится версия вида `0.1.0` или адрес сайта, и этап переключается случайно.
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

# Файлы без расширения тоже бывают объявлены в плане. Список закрытый, чтобы случайная строка
# текста не превратилась в путь.
ROOT_FILE_NAMES = frozenset({
    "Dockerfile", "Makefile", "LICENSE", "README", ".env", ".gitignore", ".dockerignore",
    "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "pom.xml", "build.gradle", "Gemfile",
    "package.json", "Procfile",
})
# Нумерация в заголовке: агент пишет `## 3. Архитектура` и `## 7. Файлы`, и без снятия номера
# раздел не опознаётся. Число в начале строки не делает план хуже.
_ENUMERATION = re.compile(r"^(?:раздел\s*)?\d+[.)]?\s+")

# Синонимы названий разделов. План пишется словами, а не по шаблону, и запирать его из-за
# синонима значило бы требовать не содержание, а формулировку.
ALIASES = {
    "что делаем": "функциональность",
    "функционал": "функциональность",
    "функциональность и поведение": "функциональность",
    "требования и критерии приемки": "требования",
    "критерии приемки": "требования",
    "вопросы": "вопросы и допущения",
    "допущения": "вопросы и допущения",
}

# Где искать список файлов. «Архитектура» - место по §5, но отдельный раздел «Файлы» читается
# так же однозначно, и требовать только первый вариант незачем.
FILE_SECTIONS: Tuple[str, ...] = (ARCH_SECTION, "файлы", "файлы проекта", "список файлов")


@dataclass(frozen=True)
class Inspection:
    """Что показал осмотр проекта: этап, причина и объявленные файлы."""

    stage: str
    reason: str
    files: Tuple[str, ...] = ()
    missing_sections: Tuple[str, ...] = ()


def _normalise(text: str) -> str:
    value = " ".join(text.replace("ё", "е").replace("Ё", "Е").split()).strip(" :#").lower()
    value = _ENUMERATION.sub("", value).strip(" :#")
    return ALIASES.get(value, value)


def sections(text: str) -> Tuple[Tuple[str, int], ...]:
    """Заголовки разделов в порядке появления: (нормализованное имя, номер строки).

    Принимаются и markdown-заголовки (`## Требования`), и выделенная строка (`**Требования**`):
    агент пишет план как ему удобно, и требовать один вид разметки значило бы блокировать
    правильный план из-за оформления.
    """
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
    """Последняя линия обороны: объявленный путь после resolve остаётся в root."""
    try:
        (root / relative).resolve().relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def declared_files(text: str) -> Tuple[str, ...]:
    """Файлы из списка в разделе «Архитектура» или в отдельном разделе «Файлы», по порядку.

    Строка списка - это `- src/parser.py`. Снимаются маркеры списка, обратные кавычки и кавычки;
    хвост после первого пробела отбрасывается, чтобы `- src/app.py (новый)` тоже считался путём.
    """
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


def inspect(text: Optional[str]) -> Inspection:
    """Этап по содержимому `design.md`. `None` значит, что файла нет."""
    if text is None:
        return Inspection(DESIGN, "нет design.md")
    headers = sections(text)
    present = {name for name, _ in headers}
    missing = tuple(section for section in SECTIONS if section not in present)
    if missing:
        return Inspection(DESIGN, "в design.md нет разделов: " + ", ".join(missing),
                          missing_sections=missing)
    files = declared_files(text)
    if not files:
        return Inspection(DESIGN, "в разделе «Архитектура» нет списка файлов")
    return Inspection(CODE, "план объявлен: " + ", ".join(files), files=files)


def _file_state(root: Path, relative: str) -> Tuple[str, bool, Optional[int]]:
    """Признак объявленного файла для кэша: путь, наличие и время правки.

    Без наличия файла кэш, ключённый только по `design.md`, не замечал бы появление файлов:
    план не меняется, а этап должен перейти в `verify`.
    """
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


def detect_stage(root: Path) -> Inspection:
    """Осмотр корня проекта: этап зависит и от плана, и от объявленных файлов на диске."""
    root = Path(root)
    path = root / DESIGN_FILE
    key = str(path)
    try:
        data = path.read_bytes()
    except OSError:
        _CACHE.pop(key, None)
        return inspect(None)
    # Хэш содержимого, а не mtime+size: `cp -p` и os.utime не должны прятать правку плана.
    stamp = hashlib.sha256(data).digest()
    cached = _CACHE.get(key)
    if cached is not None:
        # Состояние файлов считаем до сравнения с кэшем: файл может появиться без правки плана.
        state = _files_state(root, cached[1].files)
        if cached[0] == stamp and cached[2] == state:
            return cached[1]
    result = inspect(data.decode("utf-8", errors="replace"))
    if result.stage == CODE:
        unsafe = tuple(relative for relative in result.files if not _inside_root(root, relative))
        if unsafe:
            result = Inspection(CODE, "в плане объявлены пути вне проекта: " + ", ".join(unsafe),
                                files=result.files)
        missing = tuple(relative for relative in result.files
                        if not _file_state(root, relative)[1])
        if missing:
            result = Inspection(CODE, "в плане объявлены файлы, которых нет на диске: "
                                + ", ".join(missing), files=result.files)
        else:
            result = Inspection(VERIFY, "все файлы из плана на диске", files=result.files)
    _CACHE[key] = (stamp, result, _files_state(root, result.files))
    return result


_CACHE: dict = {}
