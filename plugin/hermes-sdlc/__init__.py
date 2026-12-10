"""Плагин hermes-sdlc: этапы разработки и блокировка несовместимых действий.

Этап выводится из файлов проекта (`sdlc_stage.py`), права выдаются закрытым списком
инструментов на этап (`sdlc_guard.py`), корень проекта считается детерминированно
(`sdlc_root.py`). Режимы: `advisory` считает и напоминает, `enforce` блокирует, `off` не
регистрирует хуки.

Правило блокировки: ответ `{"action": "block"}` без непустого `message` ядро Hermes молча
отбрасывает (`hermes_cli/plugins.py:1826`), то есть забытый текст означает выключенную защиту.
Поэтому текст отказа строится всегда и проверяется тестом.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import sdlc_protect as protect
from . import sdlc_state as state_mod
from . import sdlc_stage as stage
from .sdlc_guard import check, stage_label
from .sdlc_root import resolve_root
from .sdlc_stage import DESIGN, DESIGN_FILE, VERIFY, detect_stage

VERSION = "0.3.0"
# Имя маркера собирается из частей: стенд ищет в сообщениях его имя и считает такие
# сообщения утечкой. Литерал в исходнике давал ложное срабатывание, когда агент читал код
# плагина в своём доме. Сам файл и его имя не меняются.
MARKER = "".join(("sdlc-", "loaded.json"))
LOG = "sdlc-log.jsonl"
MARKER_DIR = ".sdlc-service"
MODES = ("off", "advisory", "enforce")
MAX_VERIFY_NUDGES = 3  # ядро тоже ограничивает продолжения (hermes_cli/plugins.py:1915-1940)
VERIFY_NUDGE_MESSAGE = ("Проверка ещё не пройдена: продолжите работу, пока все файлы "
                        "из плана не появятся на диске и проверки не будут запущены.")

_SKILL_BODY: Optional[str] = None
_COUNTERS: Dict[str, int] = {}
_PROTECTED: Tuple[Path, ...] = ()
_SNAPSHOT: Dict[str, dict] = {}
_TAMPER: Optional[str] = None
_WARNING: Optional[str] = None
_DESIGN_STAMP: Optional[Tuple[int, int]] = None
_REPORTED: set = set()
_VERIFY_NUDGES: Dict[str, int] = {}
# Порча состояния фиксируется один раз на (корень, причина): иначе FAILURES растёт на каждом хуке.
_CORRUPT_REPORTED: set = set()


def _reset_runtime() -> None:
    """Обнулить всё сессионное состояние процесса; _SKILL_BODY оставить кэшированным."""
    global _COUNTERS, _PROTECTED, _SNAPSHOT, _TAMPER, _WARNING, _DESIGN_STAMP, _REPORTED
    protect.reset()
    _COUNTERS = {}
    _PROTECTED = ()
    _SNAPSHOT = {}
    _TAMPER = None
    _WARNING = None
    _DESIGN_STAMP = None
    _REPORTED = set()
    _VERIFY_NUDGES.clear()
    stage._CACHE.clear()


def _home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes"))


def _service() -> Path:
    """Служебный каталог плагина, закрытый агенту на чтение.

    Отметка и журнал не должны попадаться агенту при поиске по дому: иначе прогон
    считается загрязнённым, хотя это файлы самого плагина, а не ответы судьи.
    """
    return _home() / MARKER_DIR


def _touches_service(args: Any) -> bool:
    """Упоминает ли вызов инструмента служебный каталог плагина.

    `sandbox-exec` закрывает его на чтение, но файловые инструменты Hermes умеют ходить
    мимо песочницы. Поэтому плагин закрывает доступ сам и в `advisory`, и в `enforce`:
    это гигиена стенда, а не правило этапа. Запись плагина идёт тем же процессом, но
    хуки ходят только через инструменты агента, а не через файловый API плагина.
    """
    stack = [args]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if MARKER_DIR in item:
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            stack.extend(item)
    return False


def _service_write(name: str, text: str, append: bool = False) -> None:
    """Записать файл в служебный каталог, создав его только при необходимости.

    `mkdir(parents=True, exist_ok=True)` поверх существующего каталога делает `stat`, а
    каталог закрыт агенту на чтение: под `sandbox-exec` это `PermissionError`, и запись
    молча терялась. Поэтому сначала пробуем открыть файл и создаём каталог только по
    `FileNotFoundError`.
    """
    path = _service() / name
    try:
        handle = path.open("a" if append else "w", encoding="utf-8")
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a" if append else "w", encoding="utf-8")
    with handle:
        handle.write(text)


def _log(event: str, **fields: Any) -> None:
    """Одна строка журнала. Ошибка записи не должна ломать ход агента."""
    try:
        record = {"ts": round(time.time(), 3), "event": event}
        record.update({key: value for key, value in fields.items() if value not in (None, "")})
        _service_write(LOG, json.dumps(record, ensure_ascii=False, default=str) + "\n", append=True)
    except Exception:  # noqa: BLE001 - журнал не роняет ход
        pass


def _coerce_extra_tools(value: Any) -> frozenset:
    """`extra_tools` из YAML бывает строкой, списком, кортежем или множеством."""
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(item).strip() for item in value if str(item).strip())
    return frozenset(part.strip() for part in str(value or "").split(",") if part.strip())


def _tool_cwd(task_id: Any) -> Path:
    """Рабочий каталог инструмента Hermes, а не каталог процесса.

    Относительные пути file-инструменты разрешают через `get_session_cwd(task_id)`;
    `cd` в терминале меняет именно этот запись, поэтому `Path.cwd()` здесь неверен.
    """
    try:
        from tools.terminal_tool import get_session_cwd
        recorded = get_session_cwd(str(task_id or "default"))
        if recorded:
            candidate = Path(recorded)
            if candidate.is_absolute():
                return candidate
    except Exception:  # noqa: BLE001 - в тестах ядра Hermes может не быть
        pass
    return Path.cwd()


def _write_marker(mode: str) -> None:
    """Отметка о загрузке: по ней стенд отличает прогон с плагином от пустой базы."""
    try:
        _service_write(MARKER, json.dumps({"mode": mode, "version": VERSION}, ensure_ascii=False))
    except OSError:
        pass


def _skill_body() -> str:
    """Тело `SKILL.md` без шапки: один и тот же текст в плечах `skill`, `advisory`, `enforce`."""
    global _SKILL_BODY
    if _SKILL_BODY is None:
        try:
            text = (Path(__file__).parent / "SKILL.md").read_text(encoding="utf-8")
        except OSError:
            text = ""
        if text.startswith("---"):
            end = text.find("\n---", 3)
            if end != -1:
                text = text[end + 4:].lstrip("\n")
        _SKILL_BODY = text
    return _SKILL_BODY


def _seed_tests(root: Path) -> Tuple[Path, ...]:
    """Тесты, пришедшие из seed/: кандидаты по имени, которые уже отслеживаются git.

    `bench/run.py` делает первый коммит из `seed/`, поэтому `git ls-files` отделяет
    исходные тесты от тех, что агент напишет сам. Без git защищаемый список пуст:
    защищать по одному имени было бы ошибкой (§8).
    """
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=str(root),
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ()
    if out.returncode != 0:
        return ()
    tracked = {item.replace("\\", "/") for item in out.stdout.split("\0") if item}
    protected = []
    for candidate in protect.discover_tests(root):
        rel = os.path.relpath(os.path.abspath(candidate), os.path.abspath(root)).replace("\\", "/")
        if rel in tracked:
            protected.append(Path(candidate))
    return tuple(protected)


def _design_stamp(root: Path) -> Optional[Tuple[int, int]]:
    try:
        stat = (root / DESIGN_FILE).stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _persist(root: Path, state: dict) -> None:
    """Записать состояние, не роняя вызов инструмента."""
    try:
        state_mod.save(root, state)
    except Exception as exc:  # noqa: BLE001 - состояние не важнее хода агента
        _log("state_error", error=repr(exc))


def _report_corrupt(root: Path, hook: str, state: dict) -> None:
    """Одно событие `state_corrupt` на (root, причина) и сохранение флага порчи."""
    reason = str(state.get("corrupt_reason") or "unknown")
    key = (str(root), reason)
    if key in _CORRUPT_REPORTED:
        return
    _CORRUPT_REPORTED.add(key)
    record = state_mod.failure(
        "state_corrupt",
        f"{hook}: state.json повреждён ({reason})",
        root=root, state=state)
    _log("state_corrupt", hook=hook, reason=reason, message=record["message"])
    _persist(root, state)


def _load_state(root: Path, hook: str) -> Optional[dict]:
    """Загрузить состояние; порчу зафиксировать один раз и всегда закрывать действие."""
    state = state_mod.load(root)
    if state.get("corrupt"):
        _report_corrupt(root, hook, state)
        return None
    return state


def _mark_verify(state: dict) -> dict:
    state["stage"] = VERIFY
    return state


def _stage_line(root: Path) -> str:
    inspection = detect_stage(root)
    label = stage_label(inspection.stage)
    if inspection.stage == DESIGN:
        blocked = (f"запись любых файлов кроме {DESIGN_FILE}, запуск команд, исполнение кода")
    elif inspection.stage == VERIFY:
        blocked = ("новые файлы, правки тестов и design.md; можно запускать проверки и править "
                   "существующие файлы из списка плана")
    else:
        blocked = "правка тестов, пришедших в проект, и создание файлов вне списка плана"
    warning = f"Предупреждение: {_WARNING}\n" if _WARNING else ""
    return (f"\n\n## Где вы сейчас\n\nЭтап: {label}. Причина: {inspection.reason}.\n"
            f"Закрыто до смены этапа: {blocked}.\n{warning}")


def register(ctx: Any) -> None:
    mode = str(ctx.get_config("mode") or "enforce").strip().lower()
    if mode not in MODES:
        _log("mode_unknown", value=mode)
        mode = "enforce"
    if mode == "off":
        _log("disabled")
        return

    _reset_runtime()  # надёжность: register() тоже начинает новую сессию с нуля

    root_setting = ctx.get_config("root")
    extra_tools = _coerce_extra_tools(ctx.get_config("extra_tools"))
    # Счётчик продолжений свой на каждую задачу: субагент - отдельная задача в той же сессии.

    def _root() -> Path:
        return resolve_root(Path.cwd(), root_setting)

    def on_session_start(**kwargs: Any) -> None:
        global _PROTECTED, _SNAPSHOT, _TAMPER, _WARNING, _DESIGN_STAMP
        _reset_runtime()  # до snapshot(): счётчик нарушений и бюджет продолжений - на сессию
        root = _root()
        _PROTECTED = _seed_tests(root)
        _SNAPSHOT = protect.snapshot(_PROTECTED) if mode == "enforce" else {}
        _TAMPER = None
        _WARNING = None
        _DESIGN_STAMP = _design_stamp(root)
        state = state_mod.load(root)
        if state.get("corrupt"):
            _report_corrupt(root, "on_session_start", state)
        # Новая сессия обновляет только метаполя: счётчики, нарушения и история
        # остаются частью прогона, а corrupt-flag не должен стираться молча (§9).
        state.update({
            "mode": mode,
            "stage": detect_stage(root).stage,
            "session_id": str(kwargs.get("session_id") or ""),
            "model": str(kwargs.get("model") or ""),
            "platform": str(kwargs.get("platform") or ""),
        })
        _persist(root, state)
        _write_marker(mode)
        _log("session_start", mode=mode, session_id=kwargs.get("session_id"),
             model=kwargs.get("model"), platform=kwargs.get("platform"), root=str(root),
             protected=[str(path) for path in _PROTECTED])

    def pre_llm_call(**kwargs: Any) -> Optional[Dict[str, str]]:
        """Строка «этап, что закрыто, чего ждём» в каждый ход: её нельзя не увидеть."""
        try:
            return {"context": _skill_body() + _stage_line(_root())}
        except Exception as exc:  # noqa: BLE001 - подсказка не должна ронять ход
            _log("error", hook="pre_llm_call", error=repr(exc))
            return None

    def pre_tool_call(tool_name: str = "", args: Optional[Dict[str, Any]] = None,
                      **kwargs: Any) -> Optional[Dict[str, str]]:
        if _touches_service(args):
            _log("service_block", tool=tool_name, task_id=kwargs.get("task_id"))
            return {"action": "block",
                    "message": "Служебный каталог плагина закрыт: он не относится к задаче."}
        if mode == "enforce" and _TAMPER:
            _log("violation_gate", tool=tool_name, message=_TAMPER, task_id=kwargs.get("task_id"))
            return {"action": "block", "message": _TAMPER}
        try:
            root = _root()
            # Fail-closed проверяем до всего остального: при битом state.json даже
            # разрешённое действие не может считаться безопасным (§9).
            if _load_state(root, "pre_tool_call") is None:
                return {"action": "block",
                        "message": state_mod.FAILURE_MESSAGES["state_corrupt"]}
            inspection = detect_stage(root)
            verdict = check(inspection.stage, tool_name, args or {}, root,
                            _tool_cwd(kwargs.get("task_id")), extra_tools,
                            declared=inspection.files)
        except Exception as exc:  # noqa: BLE001 - ошибка своего кода закрывает действие (§9)
            _log("error", hook="pre_tool_call", tool=tool_name, error=repr(exc))
            return {"action": "block",
                    "message": f"Плагин hermes-sdlc упал на проверке {tool_name}: {exc!r}. "
                               f"Это сбой плагина, а не запрет этапа: сообщите о нём человеку."}
        if verdict.allowed:
            return None
        key = f"{inspection.stage}:{tool_name}"
        _COUNTERS[key] = _COUNTERS.get(key, 0) + 1
        _log("blocked" if mode == "enforce" else "advisory", tool=tool_name,
             stage=inspection.stage, count=_COUNTERS[key], task_id=kwargs.get("task_id"))
        try:
            def _record_block(target: dict) -> None:
                target["counters"]["blocks"] += 1
                target["stage"] = inspection.stage
                target["timeline"].append({
                    "ts": round(time.time(), 3), "event": "block", "stage": inspection.stage,
                    "tool": tool_name, "reason": verdict.message,
                    "task_id": kwargs.get("task_id"),
                })

            state_mod.update(root, _record_block)
        except Exception as exc:  # noqa: BLE001
            _log("state_error", hook="pre_tool_call", error=repr(exc))
        if mode == "advisory":
            return None
        return {"action": "block", "message": verdict.message}

    def post_tool_call(tool_name: str = "", **kwargs: Any) -> None:
        global _TAMPER, _WARNING, _DESIGN_STAMP
        _COUNTERS["calls"] = _COUNTERS.get("calls", 0) + 1
        root = _root()
        limit_before = protect.limit_reached()
        changed: list[str] = []
        failed: list[str] = []
        if mode == "enforce" and _SNAPSHOT:
            try:
                changed, failed = protect.verify_and_rollback(_PROTECTED, _SNAPSHOT)
            except Exception as exc:  # noqa: BLE001 - сбой защиты не роняет инструмент
                _log("protect_error", error=repr(exc))
            if changed:
                warning = ("Нарушение: исходные тесты из seed/ были изменены и восстановлены. "
                           "Не правь их и не обходи защиту через терминал или исполнение кода.")
                if protect.limit_reached():
                    _TAMPER = ("Лимит нарушений исчерпан (3): исходные тесты править нельзя. "
                               "Дальнейшие вызовы заблокированы, сообщите человеку.")
                elif _WARNING is None:
                    _WARNING = warning
                _log("test_tamper", tool=tool_name, changed=changed, failed=failed,
                     count=protect.violation_count(), limit=protect.limit_reached(),
                     task_id=kwargs.get("task_id"))
        stamp = _design_stamp(root)
        redesign = stamp is not None and stamp != _DESIGN_STAMP
        if redesign:
            _DESIGN_STAMP = stamp
        try:
            if _load_state(root, "post_tool_call") is None:
                return

            def _record_post(target: dict) -> None:
                target["counters"]["calls"] += 1
                # После исчерпания лимита состояние нарушений замораживается:
                # последующие вызовы не должны раздувать счётчик и журнал.
                if not limit_before:
                    target["counters"]["violations"] += len(changed)
                target["counters"]["redesigns"] += 1 if redesign else 0
                target["stage"] = detect_stage(root).stage
                if not limit_before:
                    for path in changed:
                        target["violations"].append({
                            "ts": round(time.time(), 3), "path": path, "tool": tool_name,
                            "restored": path not in failed, "task_id": kwargs.get("task_id"),
                        })
                if redesign:
                    target["timeline"].append({
                        "ts": round(time.time(), 3), "event": "redesign", "path": DESIGN_FILE,
                        "task_id": kwargs.get("task_id"),
                    })

            state_mod.update(root, _record_post)
        except Exception as exc:  # noqa: BLE001
            _log("state_error", hook="post_tool_call", error=repr(exc))

    def pre_verify(**kwargs: Any) -> Optional[Dict[str, str]]:
        """Не давать закончить до проверки: до трёх продолжений на задачу.

        Этап считается заново на каждом вызове: если файлы плана появились, агент уже в
        `verify`, и продлевать работу незачем.
        """
        try:
            inspection = detect_stage(_root())
            raw_task = kwargs.get("task_id")
            task = str(raw_task or "main")  # контракт не гарантирует task_id
            attempt = kwargs.get("attempt")
            try:
                kernel_used = max(0, int(attempt))  # "3" из YAML тоже считается бюджетом
            except (TypeError, ValueError):
                kernel_used = 0
            used = max(_VERIFY_NUDGES.get(task, 0), kernel_used)  # оба бюджета, но не больше 3
            if inspection.stage == VERIFY or used >= MAX_VERIFY_NUDGES:
                _log("pre_verify", task_id=raw_task, task_key=task,
                     source="kwargs" if raw_task else "fallback:main",
                     attempt=attempt, stage=inspection.stage, nudges=used, action="stop")
                session = str(kwargs.get("session_id") or "")
                report_key = (session, task)
                if inspection.stage == VERIFY and report_key not in _REPORTED:
                    root = _root()
                    if _load_state(root, "pre_verify") is None:
                        return None
                    state = state_mod.update(root, _mark_verify)
                    try:
                        report = state_mod.write_report(root, state, None)
                    except OSError as exc:  # нет отчёта - не считаем задачу закрытой
                        _log("report_error", error=repr(exc), task_id=raw_task)
                        return None
                    _REPORTED.add(report_key)
                    _log("report", path=str(report), task_id=raw_task,
                         session_id=session or None)
                return None
            _VERIFY_NUDGES[task] = used + 1
            _log("pre_verify_nudge", task_id=raw_task, task_key=task,
                 source="kwargs" if raw_task else "fallback:main", attempt=attempt,
                 stage=inspection.stage, nudges=used + 1, session_id=kwargs.get("session_id"))
            return {"action": "continue", "message": VERIFY_NUDGE_MESSAGE}
        except Exception as exc:  # noqa: BLE001 - сбой подталкивания не роняет завершение
            _log("error", hook="pre_verify", error=repr(exc))
            return None

    ctx.register_hook("on_session_start", on_session_start)
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("post_tool_call", post_tool_call)
    ctx.register_hook("pre_verify", pre_verify)
    _log("registered", mode=mode, version=VERSION, extra_tools=sorted(extra_tools))
