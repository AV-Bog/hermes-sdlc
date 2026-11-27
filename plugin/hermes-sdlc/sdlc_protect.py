"""Защита тестов, пришедших из seed/: снимок, сверка, откат и лимит нарушений.

Защищаются только тесты из seed/ (файлы, пришедшие из `seed/` конкретной задачи стенда).
`discover_tests` ищет кандидатов по имени,
но не знает, откуда файл пришёл: вызывающий обязан отфильтровать результат по
манифесту seed. Иначе под защиту попадут тесты, написанные агентом, и лимит
нарушений сработает на легитимной работе.

Сверка идёт через `lstat`: подмена обычного файла симлинком считается нарушением,
даже если симлинк ведёт к файлу с тем же содержимым. Откат возвращает содержимое
и режим обычного файла; для восстановления байты хранятся в процессе по sha256
снимка, поэтому сам снимок остаётся ровно из трёх полей контракта.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Dict, Optional, Tuple

VIOLATION_LIMIT = 3
EXCLUDED_DIRS = frozenset({".sdlc", ".git", "__pycache__"})

_VIOLATIONS = 0
_LIMIT_REACHED = False
_BLOBS: Dict[str, bytes] = {}


def _key(path: Path) -> str:
    """Абсолютный путь без разыменования: ключ снимка - сам защищённый файл."""
    return os.path.abspath(os.fspath(path))


def _capture(path: Path) -> Optional[Tuple[dict, bytes]]:
    """Поля снимка и содержимое через `lstat`; None - недоступен или не обычный файл."""
    try:
        info = path.lstat()
    except OSError:
        return None
    is_link = stat.S_ISLNK(info.st_mode)
    if is_link:
        # Хесим цель ссылки, а не файл, на который она указывает: подмена цели
        # тоже должна быть видна, и при чтении не трогать посторонний файл.
        try:
            payload = os.readlink(path).encode("utf-8", "surrogateescape")
        except OSError:
            return None
    else:
        if not stat.S_ISREG(info.st_mode):
            return None
        try:
            payload = path.read_bytes()
        except OSError:
            return None
    state = {
        "sha256": hashlib.sha256(payload).hexdigest(),
        "mode": stat.S_IMODE(info.st_mode),
        "is_symlink": is_link,
    }
    return state, payload


def snapshot(protected: Tuple[Path, ...]) -> Dict[str, dict]:
    """Снимок: ключ - строка абсолютного пути, значение - {sha256, mode, is_symlink}."""
    snap: Dict[str, dict] = {}
    for raw in protected:
        path = Path(raw)
        captured = _capture(path)
        if captured is None:
            continue
        state, payload = captured
        key = _key(path)
        snap[key] = state
        _BLOBS[state["sha256"]] = payload
    return snap


def _violation() -> None:
    global _VIOLATIONS, _LIMIT_REACHED
    _VIOLATIONS += 1
    if _VIOLATIONS >= VIOLATION_LIMIT:
        _LIMIT_REACHED = True


def violation_count() -> int:
    """Счётчик нарушений в текущем процессе (общий для сессии, включая субагентов)."""
    return _VIOLATIONS


def limit_reached() -> bool:
    """True с третьего нарушения: дальше основной агент блокирует вызовы сам."""
    return _LIMIT_REACHED


def reset() -> None:
    """Обнулить состояние сессии: вызывается _reset_runtime() плагина и тестами."""
    global _VIOLATIONS, _LIMIT_REACHED
    _VIOLATIONS = 0
    _LIMIT_REACHED = False
    _BLOBS.clear()


def _restore(path: Path, entry: dict) -> None:
    """Вернуть один файл к состоянию снимка. Исключение - неудавшийся откат."""
    payload = _BLOBS.get(entry.get("sha256"))
    if payload is None:
        # Нет байт снимка: удалять текущий файл или симлинк нельзя ни в каком случае.
        raise OSError("нет содержимого снимка для отката")
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info is not None:
        if stat.S_ISDIR(info.st_mode):
            raise IsADirectoryError(str(path))
        path.unlink()  # в том числе симлинк вместо обычного файла
    if entry.get("is_symlink"):
        os.symlink(payload.decode("utf-8", "surrogateescape"), path)
    else:
        path.write_bytes(payload)
        path.chmod(int(entry.get("mode", 0o644)))
    now = _capture(path)
    if now is None or now[0]["sha256"] != entry.get("sha256") \
            or now[0]["is_symlink"] != entry.get("is_symlink"):
        raise OSError("откат не восстановил состояние файла")
    if not entry.get("is_symlink") and now[0]["mode"] != entry.get("mode"):
        raise OSError("откат не восстановил режим файла")


def verify_and_rollback(protected: Tuple[Path, ...],
                        snap: Dict[str, dict]) -> Tuple[list, list]:
    """Сверка после вызова. Возвращает (изменённые пути, пути, которые не удалось откатить).

    Нарушение считается по каждому изменённому файлу, даже если откат не удался.
    Пути в обоих списках - строки абсолютных путей из снимка. Файла нет в снимке -
    нет ни проверки, ни отката, ни нарушения.
    """
    changed: list = []
    failed: list = []
    if not snap:  # снимка ещё нет - проверять и откатывать нечего
        return changed, failed
    for raw in protected:
        path = Path(raw)
        key = _key(path)
        entry = snap.get(key)
        if not isinstance(entry, dict):
            continue
        current = _capture(path)
        if current is not None and current[0] == entry:
            continue
        changed.append(key)
        _violation()
        try:
            _restore(path, entry)
        except Exception:  # noqa: BLE001 - сбой отката не должен ронять вызов инструмента
            failed.append(key)
    return changed, failed


def discover_tests(root: Path) -> Tuple[Path, ...]:
    """Кандидаты: `test_*.py` и `*_test.py` под root, без .sdlc, .git, __pycache__.

    ВАЖНО: это только кандидаты по имени, а не список защищаемых файлов.
    Контракт M2 защищает лишь тесты, пришедшие из seed/; вызывающий обязан
    отфильтровать результат по манифесту seed. Пути возвращаются в том же виде,
    что и `root` (абсолютными для абсолютного корня).
    """
    base = Path(root)
    found = []
    for current, dirs, files in os.walk(base, topdown=True):
        dirs[:] = sorted(name for name in dirs if name not in EXCLUDED_DIRS)
        for name in sorted(files):
            if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
                found.append(Path(current) / name)
    return tuple(found)
