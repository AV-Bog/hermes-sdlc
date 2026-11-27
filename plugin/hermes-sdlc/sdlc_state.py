"""Состояние прогона, журнал и отчёт (§6, §9 docs/decisions.md).

`state.json` хранит не этап - этап выводится из файлов проекта (`sdlc_stage.py`), - а режим,
счётчики, ответы человека и историю нарушений. Три файла живут в `.sdlc/`: `state.json`,
`log.md` (человекочитаемый журнал) и `reports/` (markdown-отчёты по прогону).

Две сессии в одном проекте - открытая проблема (§13), поэтому чтение и запись состояния
идут под `flock` на `.sdlc/state.lock`. На системе без `fcntl` модуль работает без блокировки:
журнал и отчёт важнее блокировки, и сбой блокировки не должен ронять ход агента.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, Mapping, Optional, Sequence, Union

try:  # pragma: no cover - ветка для систем без POSIX-блокировок
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

SDLC_DIR = ".sdlc"
STATE_FILE = "state.json"
LOG_FILE = "log.md"
LOCK_FILE = "state.lock"
REPORTS_DIR = "reports"

MODES = ("off", "advisory", "enforce")
DEFAULT_MODE = "enforce"
DEFAULT_STAGE = "design"
COUNTERS = ("blocks", "calls", "violations", "redesigns")
META_FIELDS = ("session_id", "model", "platform")

# Контракт сбоев §9: что делать с действием и валиден ли прогон.
FAILURE_ACTIONS: Dict[str, str] = {
    "root_missing": "log",          # не блокировать, запись в лог
    "plugin_error": "block",        # свой код ловит и закрывает действие
    "timeout": "block",             # закрыто блокирует ядро
    "plugin_not_loaded": "invalid", # прогон помечается невалидным
    "state_corrupt": "block",       # fail-closed: счётчики недостоверны
    "lock_unavailable": "log",      # работает без flock, но с предупреждением
}
FAILURE_MESSAGES: Dict[str, str] = {
    "root_missing": "Корень проекта не найден: проверка пропущена, сбой записан в лог.",
    "plugin_error": "Сбой плагина hermes-sdlc: действие закрыто, сообщите о сбое человеку.",
    "timeout": "Таймаут хука hermes-sdlc: действие закрыто ядром.",
    "plugin_not_loaded": "Плагин hermes-sdlc не загрузился: прогон помечается невалидным.",
    "state_corrupt": "Состояние прогона повреждено: действие закрыто, сообщите человеку.",
    "lock_unavailable": "Нет fcntl: state.json пишется без flock, возможна потеря обновлений.",
}

# Сбои, произошедшие в этом процессе, когда корень проекта ещё неизвестен.
FAILURES: list[Dict[str, Any]] = []
_NO_LOCK_WARNED = False
_LOCK_STATE = threading.local()


def default_state() -> Dict[str, Any]:
    """Пустое состояние прогона. Возвращается при отсутствии или порче `state.json`."""
    return {
        "mode": DEFAULT_MODE,
        "stage": DEFAULT_STAGE,
        "counters": {name: 0 for name in COUNTERS},
        "answers": {},
        "violations": [],
        "timeline": [],
        "session_id": "",
        "model": "",
        "platform": "",
    }


def sdlc_dir(root: Union[str, Path]) -> Path:
    return Path(root) / SDLC_DIR


def state_path(root: Union[str, Path]) -> Path:
    return sdlc_dir(root) / STATE_FILE


def log_path(root: Union[str, Path]) -> Path:
    return sdlc_dir(root) / LOG_FILE


def reports_dir(root: Union[str, Path]) -> Path:
    return sdlc_dir(root) / REPORTS_DIR


def _normalise(state: Any) -> Dict[str, Any]:
    """Привести состояние к схеме: битые или отсутствующие поля заменить пустыми."""
    result = copy.deepcopy(state) if isinstance(state, dict) else {}
    base = default_state()
    for key, value in base.items():
        if key not in result:
            result[key] = copy.deepcopy(value)
    if not isinstance(result["mode"], str) or result["mode"] not in MODES:
        result["mode"] = base["mode"]
    if not isinstance(result["stage"], str):
        result["stage"] = base["stage"]
    counters = result["counters"] if isinstance(result["counters"], dict) else {}
    result["counters"] = {
        name: (value if isinstance(value := counters.get(name), int)
               and not isinstance(value, bool) and value >= 0 else 0) for name in COUNTERS
    }
    if not isinstance(result["answers"], dict):
        result["answers"] = {}
    for key in ("violations", "timeline"):
        if not isinstance(result[key], list):
            result[key] = []
    for key in META_FIELDS:
        if not isinstance(result[key], str):
            result[key] = ""
    if isinstance(state, Mapping) and state.get("corrupt") is True:
        result["corrupt"] = True
    if isinstance(state, Mapping) and isinstance(state.get("corrupt_reason"), str):
        result["corrupt_reason"] = state["corrupt_reason"]
    return result


def _warn_no_lock(root: Union[str, Path], reason: str) -> None:
    """Один раз на процесс: работа без flock возможна, но должна быть видна в журнале."""
    global _NO_LOCK_WARNED
    if not _NO_LOCK_WARNED:
        _NO_LOCK_WARNED = True
        failure("lock_unavailable", reason, root=root)


@contextmanager
def _locked(root: Union[str, Path], exclusive: bool) -> Iterator[None]:
    """Блокировка на время всей операции. Вложенные вызовы запрещены во избежание deadlock."""
    if getattr(_LOCK_STATE, "depth", 0):
        raise RuntimeError("state_mod: нельзя вызывать load/save/update внутри mutate()")
    _LOCK_STATE.depth = 1
    try:
        path = sdlc_dir(root) / LOCK_FILE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = path.open("a+")
        except OSError as exc:
            _warn_no_lock(root, f"state.lock недоступен: {exc.strerror or exc}")
            yield
            return
        with handle:
            locked = False
            if fcntl is not None:
                try:
                    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
                    fcntl.flock(handle.fileno(), mode)
                    locked = True
                except OSError as exc:
                    _warn_no_lock(root, f"flock недоступен: {exc.strerror or exc}")
            else:
                _warn_no_lock(root, "fcntl недоступен")
            try:
                yield
            finally:
                if locked and fcntl is not None:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
    finally:
        _LOCK_STATE.depth = 0


def _read_unlocked(root: Union[str, Path]) -> Dict[str, Any]:
    """Тело `load()` без захвата блокировки (вызывается только внутри `_locked`)."""
    path = state_path(root)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default_state()
    except UnicodeError:
        result = default_state()
        result["corrupt"] = True
        result["corrupt_reason"] = "encoding"
        return result
    except OSError as exc:
        result = default_state()
        result["corrupt"] = True
        result["corrupt_reason"] = f"io:{exc.errno or 'unknown'}"
        return result
    try:
        raw = json.loads(text)
    except (ValueError, TypeError):
        result = default_state()
        result["corrupt"] = True
        result["corrupt_reason"] = "json"
        return result
    if not isinstance(raw, dict):
        result = default_state()
        result["corrupt"] = True
        result["corrupt_reason"] = "type"
        return result
    return _normalise(raw)


def load(root: Union[str, Path]) -> Dict[str, Any]:
    """Прочитать состояние. Нет файла - дефолт, порча - дефолт с флагом `corrupt`."""
    with _locked(root, exclusive=False):
        return _read_unlocked(root)


def _write_unlocked(root: Union[str, Path], state: Mapping[str, Any]) -> Path:
    """Записать состояние без захвата блокировки (только внутри `_locked`)."""
    path = state_path(root)
    payload = json.dumps(_normalise(state), ensure_ascii=False, indent=2, sort_keys=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload + "\n")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return path


def save(root: Union[str, Path], state: Mapping[str, Any]) -> Path:
    """Записать состояние. Возвращает путь к `state.json`."""
    with _locked(root, exclusive=True):
        return _write_unlocked(root, state)


def update(root: Union[str, Path], mutate: Any) -> Any:
    """read -> mutate -> write под ОДНИМ exclusive lock: потеря обновлений исключена."""
    with _locked(root, exclusive=True):
        state = _read_unlocked(root)
        result = mutate(state)
        _write_unlocked(root, state)
    return result


def _stamp(value: Any = None) -> str:
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value).strftime("%Y-%m-%dT%H:%M:%S")
        except (OSError, ValueError, OverflowError):
            pass
    if isinstance(value, str) and value.strip():
        return " ".join(value.split())
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _inline(value: Any) -> str:
    """Одно строка для журнала и отчёта: переносы и вложенность не ломают разметку."""
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    else:
        text = str(value)
    return " ".join(text.split()) or "-"


def append_log(root: Union[str, Path], record: Union[Mapping[str, Any], str]) -> Optional[Path]:
    """Добавить одну человекочитаемую строку в `.sdlc/log.md`."""
    if isinstance(record, Mapping):
        data = dict(record)
        if "event" in data:
            event = _inline(data.pop("event"))
        elif "kind" in data:
            event = _inline(data.pop("kind"))
        else:
            event = "info"
        stamp = _stamp(data.pop("ts", None))
        fields = " ".join(
            f"{key}={_inline(value)}" for key, value in data.items()
            if value not in (None, ""))
        line = f"{stamp} [{event}]" + (f" {fields}" if fields else "")
    else:
        line = f"{_stamp()} {_inline(record)}"
    path = log_path(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(" ".join(line.split()) + "\n")
    except OSError:
        return None
    return path


def _bullets(items: Sequence[Any]) -> list[str]:
    if not items:
        return ["- Нет."]
    return ["- " + _inline(item) for item in items]


def write_report(
    root: Union[str, Path],
    state: Mapping[str, Any],
    verdict: Optional[Mapping[str, Any]] = None,
) -> Path:
    """Markdown-отчёт по прогону в `.sdlc/reports/<timestamp>.md`."""
    current = _normalise(state)
    counters = current["counters"]
    lines = [
        "# Отчёт прогона",
        "",
        f"- Сессия: {_inline(current['session_id'])}",
        f"- Модель: {_inline(current['model'])}",
        f"- Платформа: {_inline(current['platform'])}",
        "",
        "## Этапы",
        "",
        f"- Текущий этап: `{_inline(current['stage'])}`",
        f"- Режим: `{_inline(current['mode'])}`",
        f"- Состояние: {'ПОВРЕЖДЕНО' if current.get('corrupt') else 'норма'}"
        f"{' (' + _inline(current.get('corrupt_reason')) + ')' if current.get('corrupt') else ''}",
        f"- Событий: {len(current['timeline'])}",
        *_bullets(current["timeline"]),
        "",
        "## Блокировки",
        "",
        f"- Всего: {counters['blocks']}",
        "",
        "## Нарушения",
        "",
        f"- Всего: {counters['violations']}",
        *_bullets(current["violations"]),
        "",
        "## Перепроектирования",
        "",
        f"- Всего: {counters['redesigns']}",
        "",
        "## Судья",
        "",
    ]
    if isinstance(verdict, Mapping) and verdict:
        lines.extend(f"- {_inline(key)}: {_inline(value)}" for key, value in sorted(
            verdict.items(), key=lambda item: str(item[0])))
    else:
        lines.append("- Данных нет.")
    lines.extend(["", "## Стоимость", "", f"- Вызовы инструментов: {counters['calls']}"])
    if isinstance(verdict, Mapping):
        for key in ("api_calls", "cost_usd", "duration_s", "tokens"):
            if key in verdict:
                lines.append(f"- {key}: {_inline(verdict[key])}")
    cost = current.get("cost")
    if isinstance(cost, Mapping):
        lines.extend(f"- {_inline(key)}: {_inline(value)}" for key, value in sorted(
            cost.items(), key=lambda item: str(item[0])))

    directory = reports_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    path = directory / f"{stamp}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def failure(
    kind: str,
    reason: Any,
    root: Union[str, Path, None] = None,
    state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Запись о сбое по контракту §9 и подсказка, как на него отвечать.

    Сбои всегда остаются в `FAILURES` этого процесса. С `root` запись идёт ещё и в `log.md`,
    с `state` - в историю событий прогона. Ответ хуку строится из полей `action`/`message`:
    пустой текст блокировки ядро молча отбрасывает.
    """
    name = _inline(kind)
    detail = _inline(reason)
    action = FAILURE_ACTIONS.get(name, "log")
    record: Dict[str, Any] = {
        "ts": round(time.time(), 3),
        "event": "failure",
        "kind": name,
        "reason": detail,
        "action": action,
        "block": action == "block",
        "valid": name != "plugin_not_loaded",
        "message": FAILURE_MESSAGES.get(name, f"Сбой {name}: {detail}"),
    }
    FAILURES.append(record)
    if root is not None:
        append_log(root, record)
    if isinstance(state, dict):
        events = state.setdefault("timeline", [])
        if isinstance(events, list):
            events.append({
                "ts": record["ts"],
                "event": "failure",
                "kind": name,
                "reason": detail,
                "action": action,
            })
    return record
