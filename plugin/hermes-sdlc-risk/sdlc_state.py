"""Состояние прогона, журнал и отчёт для hermes-sdlc-risk.

`state.json` хранит режим, счётчики, ответы, историю нарушений и риск-метаданные
(`code_hash`, `command_runs`, `risk_summary`). Этап выводится из файлов проекта
(`sdlc_stage.py`), а не хранится как источник истины.

Файлы живут в `.sdlc-risk/`: `state.json`, `log.md`, `reports/`.
Чтение и запись состояния идут под `flock` на `.sdlc-risk/state.lock`.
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

try:  # pragma: no cover
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

SDLC_DIR = ".sdlc-risk"
STATE_FILE = "state.json"
LOG_FILE = "log.md"
LOCK_FILE = "state.lock"
REPORTS_DIR = "reports"

MODES = ("off", "advisory", "enforce")
DEFAULT_MODE = "enforce"
DEFAULT_STAGE = "design"
COUNTERS = ("blocks", "calls", "violations", "redesigns")
META_FIELDS = ("session_id", "model", "platform")

FAILURE_ACTIONS: Dict[str, str] = {
    "root_missing": "log",
    "plugin_error": "block",
    "timeout": "block",
    "plugin_not_loaded": "invalid",
    "state_corrupt": "block",
    "lock_unavailable": "log",
}
FAILURE_MESSAGES: Dict[str, str] = {
    "root_missing": "Корень проекта не найден: проверка пропущена, сбой записан в лог.",
    "plugin_error": "Сбой плагина hermes-sdlc-risk: действие закрыто, сообщите о сбое человеку.",
    "timeout": "Таймаут хука hermes-sdlc-risk: действие закрыто ядром.",
    "plugin_not_loaded": "Плагин hermes-sdlc-risk не загрузился: прогон помечается невалидным.",
    "state_corrupt": "Состояние прогона повреждено: действие закрыто, сообщите человеку.",
    "lock_unavailable": "Нет fcntl: state.json пишется без flock, возможна потеря обновлений.",
}

FAILURES: list[Dict[str, Any]] = []
_NO_LOCK_WARNED = False
_LOCK_STATE = threading.local()


def default_state() -> Dict[str, Any]:
    """Пустое состояние прогона."""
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
        "code_hash": "",
        "code_hash_files": [],
        "command_runs": {},
        "risk_summary": "",
        "risk_rows": [],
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
    if not isinstance(result["code_hash"], str):
        result["code_hash"] = ""
    if not isinstance(result["code_hash_files"], list):
        result["code_hash_files"] = []
    else:
        result["code_hash_files"] = [str(item) for item in result["code_hash_files"]
                                     if isinstance(item, str)]
    if not isinstance(result["command_runs"], dict):
        result["command_runs"] = {}
    else:
        clean: Dict[str, dict] = {}
        for key, value in result["command_runs"].items():
            if not isinstance(key, str) or not isinstance(value, dict):
                continue
            clean[key] = {
                "hash": str(value.get("hash") or ""),
                "ts": value.get("ts"),
                "count": (value.get("count") if isinstance(value.get("count"), int)
                          and not isinstance(value.get("count"), bool)
                          and value["count"] >= 0 else 0),
                "tool": str(value.get("tool") or ""),
                "task_id": str(value.get("task_id") or ""),
                "command": str(value.get("command") or ""),
                "raw_command": str(value.get("raw_command") or ""),
                "exit_status": value.get("exit_status"),
            }
        result["command_runs"] = clean
    if not isinstance(result["risk_summary"], str):
        result["risk_summary"] = ""
    if not isinstance(result.get("risk_rows"), list):
        result["risk_rows"] = []
    else:
        clean_rows = []
        for row in result["risk_rows"]:
            if isinstance(row, dict):
                clean_rows.append({str(k): str(v) for k, v in row.items()})
        result["risk_rows"] = clean_rows
    if isinstance(state, Mapping) and state.get("corrupt") is True:
        result["corrupt"] = True
    if isinstance(state, Mapping) and isinstance(state.get("corrupt_reason"), str):
        result["corrupt_reason"] = state["corrupt_reason"]
    return result


def _warn_no_lock(root: Union[str, Path], reason: str) -> None:
    global _NO_LOCK_WARNED
    if not _NO_LOCK_WARNED:
        _NO_LOCK_WARNED = True
        failure("lock_unavailable", reason, root=root)


@contextmanager
def _locked(root: Union[str, Path], exclusive: bool) -> Iterator[None]:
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
    with _locked(root, exclusive=False):
        return _read_unlocked(root)


def _write_unlocked(root: Union[str, Path], state: Mapping[str, Any]) -> Path:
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
    with _locked(root, exclusive=True):
        return _write_unlocked(root, state)


def update(root: Union[str, Path], mutate: Any) -> Any:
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
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    else:
        text = str(value)
    return " ".join(text.split()) or "-"


def append_log(root: Union[str, Path], record: Union[Mapping[str, Any], str]) -> Optional[Path]:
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
    """Markdown-отчёт по прогону в `.sdlc-risk/reports/<timestamp>.md`."""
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
        "",
        "## Блокировки",
        "",
        f"- Блокировок: {counters['blocks']}",
        f"- Вызовов: {counters['calls']}",
        f"- Нарушений: {counters['violations']}",
        f"- Перепроектирований: {counters['redesigns']}",
        "",
        "## Риски",
        "",
        f"- code_hash: `{_inline(current.get('code_hash') or '-')}`",
        f"- command_runs: {len(current.get('command_runs') or {})}",
    ]
    summary = str(current.get("risk_summary") or "").strip()
    if summary:
        lines.extend(["", "Сводка:", "```", summary, "```"])
    risk_rows = current.get("risk_rows")
    if not (isinstance(risk_rows, list) and risk_rows):
        # fallback: best-effort load from risks.md
        try:
            from . import sdlc_risk as _risk_mod
            risk_rows = _risk_mod.rows(_risk_mod.load_doc(root))
        except Exception:
            risk_rows = []
    if isinstance(risk_rows, list) and risk_rows:
        lines.extend([
            "",
            "| R# | источник/допущение | решение | команда | результат | причина |",
            "|---|---|---|---|---|---|",
        ])
        for row in risk_rows:
            if not isinstance(row, Mapping):
                continue
            lines.append("| " + " | ".join(_inline(row.get(k, "-")) for k in
                         ("rid", "source", "decision", "command", "result", "reason")) + " |")
    lines.extend([
        "",
        "## Нарушения",
        "",
        *_bullets(current["violations"]),
        "",
        "## Перепроектирования",
        "",
        *_bullets([event for event in current["timeline"]
                   if isinstance(event, Mapping) and event.get("event") == "redesign"]),
        "",
        "## Судья",
        "",
    ])
    if not verdict:
        lines.append("- Данных нет.")
    else:
        lines.extend(
            f"- {_inline(key)}: {_inline(value)}" for key, value in verdict.items()
        )
    lines.extend(["", "## Стоимость", ""])
    if verdict and any(key in verdict for key in ("api_calls", "cost_usd", "duration_s")):
        for key in ("api_calls", "cost_usd", "duration_s"):
            if key in verdict:
                lines.append(f"- {_inline(key)}: {_inline(verdict[key])}")
    else:
        lines.append("- Данных нет.")
    lines.append("")

    target = reports_dir(root)
    target.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = target / f"{stamp}.md"
    suffix = 1
    while report.exists():
        report = target / f"{stamp}-{suffix}.md"
        suffix += 1
    report.write_text("\n".join(lines), encoding="utf-8")
    return report


def failure(kind: str, reason: str, root: Union[str, Path, None] = None,
            state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Зафиксировать сбой в памяти и, если есть корень, в `log.md`/timeline."""
    name = str(kind or "unknown")
    action = FAILURE_ACTIONS.get(name, "log")
    message = FAILURE_MESSAGES.get(name, "Сбой hermes-sdlc-risk: действие записано в лог.")
    record = {
        "ts": round(time.time(), 3),
        "kind": name,
        "reason": _inline(reason),
        "action": action,
        "block": action == "block",
        "valid": action != "invalid",
        "message": message,
    }
    FAILURES.append(record)
    if root is not None:
        append_log(root, record)
        target = state if isinstance(state, dict) else None
        if target is None:
            try:
                target = load(root)
            except Exception:  # noqa: BLE001
                target = None
        if target is not None:
            timeline = target.setdefault("timeline", [])
            if isinstance(timeline, list):
                timeline.append(dict(record))
            if state is None:
                try:
                    save(root, target)
                except Exception:  # noqa: BLE001
                    pass
    return record
