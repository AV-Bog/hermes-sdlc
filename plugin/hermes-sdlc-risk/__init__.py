"""Плагин hermes-sdlc-risk: этапы разработки + риск-гейт по `risks.md`.

Артефакты проекта: `design.md` + `risks.md`. Служебное состояние: `.sdlc-risk/`.
Режимы: `off / advisory / enforce`.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import sdlc_protect as protect
from . import sdlc_risk as risk_mod
from . import sdlc_state as state_mod
from . import sdlc_stage as stage
from .sdlc_guard import Verdict, check, stage_label
from .sdlc_root import resolve_root
from .sdlc_stage import DESIGN, DESIGN_FILE, RISKS_FILE, VERIFY, detect_stage

VERSION = "0.4.0"
MARKER = "".join(("sdlc-", "risk-", "loaded.json"))
LOG = "sdlc-risk-log.jsonl"
MARKER_DIR = ".sdlc-risk-service"
MODES = ("off", "advisory", "enforce")
MAX_VERIFY_NUDGES = 3
MAX_REPEAT_IN_VERIFY = 3
VERIFY_NUDGE_MESSAGE = ("Проверка ещё не пройдена: продолжите работу, пока все файлы "
                        "из плана не появятся на диске и риски не будут закрыты.")
PLANNING_NUDGE_MESSAGE = ("План/риски ещё не готовы: продолжите работу, пока risks.md и "
                          "design.md не станут валидными и не появятся все файлы из плана.")

_SKILL_BODY: Optional[str] = None
_COUNTERS: Dict[str, int] = {}
_PROTECTED: Tuple[Path, ...] = ()
_SNAPSHOT: Dict[str, dict] = {}
_TAMPER: Optional[str] = None
_WARNING: Optional[str] = None
_DESIGN_STAMP: Optional[Tuple[int, int]] = None
_RISKS_STAMP: Optional[Tuple[int, int]] = None
_REPORTED: set = set()
_VERIFY_NUDGES: Dict[str, int] = {}
_REPEAT_COUNTS: Dict[Tuple[str, str, str, str], int] = {}
_CORRUPT_REPORTED: set = set()
_INCOMPLETE_REPORTED: set = set()


def _reset_runtime() -> None:
    """Обнулить всё сессионное состояние процесса; _SKILL_BODY оставить кэшированным."""
    global _COUNTERS, _PROTECTED, _SNAPSHOT, _TAMPER, _WARNING, _DESIGN_STAMP, _RISKS_STAMP
    global _REPORTED, _INCOMPLETE_REPORTED
    protect.reset()
    _COUNTERS = {}
    _PROTECTED = ()
    _SNAPSHOT = {}
    _TAMPER = None
    _WARNING = None
    _DESIGN_STAMP = None
    _RISKS_STAMP = None
    _REPORTED = set()
    _INCOMPLETE_REPORTED = set()
    _CORRUPT_REPORTED.clear()
    _VERIFY_NUDGES.clear()
    _REPEAT_COUNTS.clear()
    stage._CACHE.clear()


def _home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes"))


def _service() -> Path:
    return _home() / MARKER_DIR


def _touches_service(args: Any) -> bool:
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
    path = _service() / name
    try:
        handle = path.open("a" if append else "w", encoding="utf-8")
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a" if append else "w", encoding="utf-8")
    with handle:
        handle.write(text)


def _log(event: str, **fields: Any) -> None:
    try:
        record = {"ts": round(time.time(), 3), "event": event}
        record.update({key: value for key, value in fields.items() if value not in (None, "")})
        _service_write(LOG, json.dumps(record, ensure_ascii=False, default=str) + "\n", append=True)
    except Exception:  # noqa: BLE001
        pass


def _coerce_extra_tools(value: Any) -> frozenset:
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(item).strip() for item in value if str(item).strip())
    return frozenset(part.strip() for part in str(value or "").split(",") if part.strip())


def _tool_cwd(task_id: Any) -> Path:
    try:
        from tools.terminal_tool import get_session_cwd
        recorded = get_session_cwd(str(task_id or "default"))
        if recorded:
            candidate = Path(recorded)
            if candidate.is_absolute():
                return candidate
    except Exception:  # noqa: BLE001
        pass
    return Path.cwd()


def _write_marker(mode: str) -> None:
    try:
        _service_write(MARKER, json.dumps({"mode": mode, "version": VERSION}, ensure_ascii=False))
    except OSError:
        pass


def _skill_body() -> str:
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


def _stamp(path: Path) -> Optional[Tuple[int, int]]:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _design_stamp(root: Path) -> Optional[Tuple[int, int]]:
    return _stamp(root / DESIGN_FILE)


def _risks_stamp(root: Path) -> Optional[Tuple[int, int]]:
    return _stamp(root / RISKS_FILE)


def _normalize_command_text(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return " ".join(value.strip().split())
    if isinstance(value, (list, tuple)) and all(isinstance(item, (str, int, float)) for item in value):
        joined = " ".join(str(item) for item in value)
        return " ".join(joined.strip().split())
    return None


def _raw_command_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    return repr(value)


def _extract_command(tool_name: str, args: Optional[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str], str]:
    """Возвращает (normalized_command, reason_if_unscored, raw_command)."""
    args = args or {}
    if tool_name == "terminal":
        value = args.get("command")
        if value is None:
            value = args.get("cmd")
        raw = _raw_command_text(value) if value is not None else ""
        cmd = _normalize_command_text(value)
        if cmd:
            return cmd, None, raw
        return None, "terminal_without_command", raw
    if tool_name == "execute_code":
        value = args.get("code")
        if value is None:
            value = args.get("command")
            source = "command"
        else:
            source = "code"
        raw = value if isinstance(value, str) else repr(value)
        if isinstance(value, str):
            cmd = " ".join(value.strip().split())
            if cmd:
                return cmd, None, raw
            return None, "execute_code_empty", raw
        return None, f"unscored_execute_code:{source}:{type(value).__name__ if value is not None else 'missing'}", raw
    return None, None, ""


def _is_command_tool(tool_name: str) -> bool:
    return tool_name in {"terminal", "execute_code"}


def _run_key(task_id: str, command: str, code_hash: str) -> str:
    return f"{task_id}\n{command}\n{code_hash}"


def _safe_declared(root: Path, declared: Tuple[str, ...]) -> Tuple[str, ...]:
    safe = []
    for relative in declared:
        rel = str(relative)
        if rel in {DESIGN_FILE, RISKS_FILE}:
            continue
        if rel.startswith(".sdlc-risk/") or rel.startswith(".sdlc-risk\\"):
            continue
        safe.append(rel)
    # stable order
    return tuple(sorted(dict.fromkeys(safe)))


def compute_code_hash(root: Path, declared: Tuple[str, ...]) -> Tuple[str, Tuple[str, ...]]:
    """sha256 по отсортированным объявленным путям; включает только существующие regular non-symlink файлы внутри root."""
    root_real = Path(root).resolve()
    included: list[str] = []
    chunks: list[str] = []
    for relative in _safe_declared(root, declared):
        path = Path(root) / relative
        try:
            info = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            continue
        try:
            path.resolve().relative_to(root_real)
        except (OSError, ValueError, RuntimeError):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        digest = hashlib.sha256(data).hexdigest()
        chunks.append(f"{relative}\0{digest}\0")
        included.append(relative)
    payload = "".join(chunks).encode("utf-8")
    return hashlib.sha256(payload).hexdigest(), tuple(included)


def _refresh_code_hash(root: Path, inspection: Optional[stage.Inspection] = None) -> Tuple[str, Tuple[str, ...], bool]:
    """Пересчитать code_hash; вернуть (hash, files, changed). Не пишет при corrupt state."""
    if inspection is None:
        inspection = detect_stage(root)
    code_hash, files = compute_code_hash(root, inspection.files)
    changed = False
    try:
        state = state_mod.load(root)
        if state.get("corrupt"):
            old = str(state.get("code_hash") or "")
            old_files = tuple(state.get("code_hash_files") or [])
            return code_hash, files, (old != code_hash or old_files != files)
        old = str(state.get("code_hash") or "")
        old_files = tuple(state.get("code_hash_files") or [])
        changed = old != code_hash or old_files != files
        if changed:
            def _mutate(target: dict) -> None:
                if target.get("corrupt"):
                    return
                target["code_hash"] = code_hash
                target["code_hash_files"] = list(files)
            state_mod.update(root, _mutate)
    except Exception as exc:  # noqa: BLE001
        _log("state_error", hook="code_hash", error=repr(exc))
    return code_hash, files, changed


def _load_state(root: Path, hook: str) -> Optional[dict]:
    state = state_mod.load(root)
    if state.get("corrupt"):
        _report_corrupt(root, hook, state)
        return None
    return state


def _report_corrupt(root: Path, hook: str, state: dict) -> None:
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
    try:
        state_mod.save(root, state)
    except Exception:  # noqa: BLE001
        pass


def _persist(root: Path, state: dict) -> None:
    try:
        state_mod.save(root, state)
    except Exception as exc:  # noqa: BLE001
        _log("state_error", error=repr(exc))


def _risk_summary(root: Path, inspection: Optional[stage.Inspection] = None) -> Tuple[risk_mod.RisksDoc, risk_mod.Gate, str]:
    if inspection is None:
        inspection = detect_stage(root)
    doc = stage.load_risks(root)
    if inspection.stage == VERIFY:
        state = state_mod.load(root)
        gate = risk_mod.inspect_completion(doc, str(state.get("code_hash") or ""),
                                           state.get("command_runs") or {})
    else:
        plan_gate = risk_mod.inspect_plan(doc)
        gate = plan_gate if not plan_gate.ok else risk_mod.inspect_code(doc)
    gate.stage = inspection.stage
    return doc, gate, risk_mod.summary(gate, RISKS_FILE)


def _stage_line(root: Path) -> str:
    inspection = detect_stage(root)
    doc, gate, summary = _risk_summary(root, inspection)
    label = stage_label(inspection.stage)
    if inspection.stage == DESIGN:
        if not inspection.plan_ok:
            blocked = (f"запись любых файлов кроме {RISKS_FILE} (и {DESIGN_FILE} только после "
                       f"базовой фиксации рисков), запуск команд, исполнение кода")
        else:
            blocked = (f"запись любых файлов кроме {RISKS_FILE} и {DESIGN_FILE}, запуск команд, "
                       f"исполнение кода (до code-gate)")
    elif inspection.stage == VERIFY:
        blocked = (f"новые файлы, правки тестов и {DESIGN_FILE}; можно запускать проверки, "
                   f"править существующие файлы из плана и дописывать {RISKS_FILE}")
    else:
        blocked = (f"правка тестов из seed и создание файлов вне списка плана; "
                   f"{RISKS_FILE}/{DESIGN_FILE} можно править (redesign логируется)")
    warning = f"Предупреждение: {_WARNING}\n" if _WARNING else ""
    return (f"\n\n## Где вы сейчас\n\nЭтап: {label}. Причина: {inspection.reason}.\n"
            f"Закрыто до смены этапа: {blocked}.\n"
            f"{warning}\n## Риски\n{summary}\n")


def _record_event(root: Path, hook: str, mutate) -> None:
    try:
        state_mod.update(root, mutate)
    except Exception as exc:  # noqa: BLE001
        _log("state_error", hook=hook, error=repr(exc))


def _mark_verify(state: dict) -> dict:
    state["stage"] = VERIFY
    return state


def _store_risk_summary(root: Path, summary: str, stage_name: str) -> None:
    def _mutate(target: dict) -> None:
        target["risk_summary"] = summary
        target["stage"] = stage_name
    _record_event(root, "risk_summary", _mutate)


def _bump_block(target: dict, stage_name: str, tool_name: str, reason: str, task_id: Any) -> None:
    target["counters"]["blocks"] += 1
    target["stage"] = stage_name
    target["timeline"].append({
        "ts": round(time.time(), 3), "event": "block", "stage": stage_name,
        "tool": tool_name, "reason": reason, "task_id": task_id,
    })


def register(ctx: Any) -> None:
    mode = str(ctx.get_config("mode") or "enforce").strip().lower()
    if mode not in MODES:
        _log("mode_unknown", value=mode)
        mode = "enforce"
    if mode == "off":
        _log("disabled")
        return

    _reset_runtime()

    root_setting = ctx.get_config("root")
    extra_tools = _coerce_extra_tools(ctx.get_config("extra_tools"))

    def _root() -> Path:
        return resolve_root(Path.cwd(), root_setting)

    def _current_inspection() -> stage.Inspection:
        return detect_stage(_root())

    def on_session_start(**kwargs: Any) -> None:
        global _PROTECTED, _SNAPSHOT, _TAMPER, _WARNING, _DESIGN_STAMP, _RISKS_STAMP
        _reset_runtime()
        root = _root()
        _PROTECTED = _seed_tests(root)
        _SNAPSHOT = protect.snapshot(_PROTECTED) if mode == "enforce" else {}
        _TAMPER = None
        _WARNING = None
        _DESIGN_STAMP = _design_stamp(root)
        _RISKS_STAMP = _risks_stamp(root)
        inspection = detect_stage(root)
        state = state_mod.load(root)
        if state.get("corrupt"):
            _report_corrupt(root, "on_session_start", state)
        code_hash, code_files = compute_code_hash(root, inspection.files)
        _, _, summary = _risk_summary(root, inspection)
        state.update({
            "mode": mode,
            "stage": inspection.stage,
            "session_id": str(kwargs.get("session_id") or ""),
            "model": str(kwargs.get("model") or ""),
            "platform": str(kwargs.get("platform") or ""),
            "code_hash": code_hash,
            "code_hash_files": list(code_files),
            "risk_summary": summary,
        })
        _persist(root, state)
        _write_marker(mode)
        _log("session_start", mode=mode, session_id=kwargs.get("session_id"),
             model=kwargs.get("model"), platform=kwargs.get("platform"), root=str(root),
             protected=[str(path) for path in _PROTECTED], code_hash=code_hash)

    def pre_llm_call(**kwargs: Any) -> Optional[Dict[str, str]]:
        try:
            root = _root()
            state = state_mod.load(root)
            if not state.get("corrupt"):
                _refresh_code_hash(root)
            context = _skill_body() + _stage_line(root)
            if _WARNING:
                context += f"\n\n## Предупреждение\n{_WARNING}\n"
            return {"context": context}
        except Exception as exc:  # noqa: BLE001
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
            if _load_state(root, "pre_tool_call") is None:
                msg = state_mod.FAILURE_MESSAGES["state_corrupt"]
                if mode == "enforce":
                    return {"action": "block", "message": msg}
                _log("state_corrupt_advisory", hook="pre_tool_call", tool=tool_name)
                return None
            inspection = detect_stage(root)
            code_hash_now, _, _ = _refresh_code_hash(root, inspection)
            verdict = check(inspection.stage, tool_name, args or {}, root,
                            _tool_cwd(kwargs.get("task_id")), extra_tools,
                            declared=inspection.files, plan_ok=inspection.plan_ok)
        except Exception as exc:  # noqa: BLE001
            _log("error", hook="pre_tool_call", tool=tool_name, error=repr(exc))
            return {"action": "block",
                    "message": f"Плагин hermes-sdlc-risk упал на проверке {tool_name}: {exc!r}. "
                               f"Это сбой плагина, а не запрет этапа: сообщите о нём человеку."}

        # Repeat limit for command tools
        repeat_block = None
        command, unscored, raw_cmd = _extract_command(tool_name, args)
        if command is not None:
            state = state_mod.load(root)
            code_hash = str(state.get("code_hash") or code_hash_now or "")
            task_id = str(kwargs.get("task_id") or "main")
            run_key = _run_key(task_id, command, code_hash)
            runs = state.get("command_runs") or {}
            prev = runs.get(run_key) if isinstance(runs, dict) and isinstance(runs.get(run_key), dict) else {}
            count = int(prev.get("count", 0) or 0)
            if inspection.stage == "code":
                _log("command_repeat_code", tool=tool_name, command=command, raw=raw_cmd,
                     count=count, code_hash=code_hash, task_id=task_id)
            elif inspection.stage == VERIFY and count >= MAX_REPEAT_IN_VERIFY:
                msg = (f"Этап \"проверка\": команда уже запускалась {count} раз(а) после "
                       f"текущего code_hash. Повтор той же команды на том же hash ограничен: "
                       f"обновите код/проверку или объясните результат в {RISKS_FILE}.")
                _log("command_repeat_limit", tool=tool_name, command=command, raw=raw_cmd,
                     count=count, code_hash=code_hash, task_id=task_id, mode=mode)
                if mode == "enforce":
                    repeat_block = {"action": "block", "message": msg}
                else:
                    global _WARNING
                    if _WARNING is None:
                        _WARNING = msg
        elif unscored:
            _log("unscored_command", tool=tool_name, reason=unscored, raw=raw_cmd, task_id=kwargs.get("task_id"))

        if repeat_block is not None:
            _record_event(root, "pre_tool_call", lambda target: _bump_block(target, inspection.stage, tool_name, repeat_block["message"], kwargs.get("task_id")))
            return repeat_block

        if verdict.allowed:
            return None

        key = f"{inspection.stage}:{tool_name}"
        _COUNTERS[key] = _COUNTERS.get(key, 0) + 1
        _log("blocked" if mode == "enforce" else "advisory", tool=tool_name,
             stage=inspection.stage, count=_COUNTERS[key], task_id=kwargs.get("task_id"),
             reason=verdict.message)

        message = verdict.message
        # Добавить риск-блокер, если он есть и полезен.
        if inspection.risk_gate is not None and inspection.risk_gate.blockers and inspection.stage == DESIGN:
            first = inspection.risk_gate.blockers[0]
            message = message + f" Блокер рисков: {first.get('rid')} [{first.get('code')}] {first.get('message')}"
            hint = risk_mod._format_hint_for([first])
            if hint:
                message = message + f" {hint}"

        _record_event(root, "pre_tool_call", lambda target: _bump_block(target, inspection.stage, tool_name, message, kwargs.get("task_id")))
        if mode == "advisory":
            return None
        return {"action": "block", "message": message}

    def post_tool_call(tool_name: str = "", args: Optional[Dict[str, Any]] = None, **kwargs: Any) -> None:
        global _TAMPER, _WARNING, _DESIGN_STAMP, _RISKS_STAMP
        _COUNTERS["calls"] = _COUNTERS.get("calls", 0) + 1
        root = _root()
        limit_before = protect.limit_reached()
        changed: list[str] = []
        failed: list[str] = []
        if mode == "enforce" and _SNAPSHOT:
            try:
                changed, failed = protect.verify_and_rollback(_PROTECTED, _SNAPSHOT)
            except Exception as exc:  # noqa: BLE001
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

        stamp_d = _design_stamp(root)
        stamp_r = _risks_stamp(root)
        redesign_design = stamp_d is not None and stamp_d != _DESIGN_STAMP
        redesign_risks = stamp_r is not None and stamp_r != _RISKS_STAMP
        if redesign_design:
            _DESIGN_STAMP = stamp_d
        if redesign_risks:
            _RISKS_STAMP = stamp_r

        inspection = detect_stage(root)
        code_hash, code_files = compute_code_hash(root, inspection.files)

        # Command logging
        command, unscored, raw_cmd = _extract_command(tool_name, args)
        if unscored:
            _log("unscored_command", tool=tool_name, reason=unscored, raw=raw_cmd, task_id=kwargs.get("task_id"))

        try:
            # Политика corrupt: защита seed-тестов (откат/память) остаётся активной как safety-инвариант,
            # но state.json не мутируется (hash/command_runs/timeline/счётчики не записываются).
            if _load_state(root, "post_tool_call") is None:
                return

            def _record_post(target: dict) -> None:
                target["counters"]["calls"] += 1
                if not limit_before:
                    target["counters"]["violations"] += len(changed)
                if redesign_design:
                    target["counters"]["redesigns"] += 1
                target["stage"] = inspection.stage
                if not limit_before:
                    for path in changed:
                        target["violations"].append({
                            "ts": round(time.time(), 3), "path": path, "tool": tool_name,
                            "restored": path not in failed, "task_id": kwargs.get("task_id"),
                        })
                if redesign_design:
                    target["timeline"].append({
                        "ts": round(time.time(), 3), "event": "redesign", "path": DESIGN_FILE,
                        "task_id": kwargs.get("task_id"),
                    })
                if redesign_risks:
                    target["timeline"].append({
                        "ts": round(time.time(), 3), "event": "redesign", "path": RISKS_FILE,
                        "task_id": kwargs.get("task_id"),
                    })
                old_hash = str(target.get("code_hash") or "")
                old_files = tuple(target.get("code_hash_files") or [])
                hash_changed = old_hash != code_hash or old_files != tuple(code_files)
                target["code_hash"] = code_hash
                target["code_hash_files"] = list(code_files)
                if hash_changed:
                    target["timeline"].append({
                        "ts": round(time.time(), 3), "event": "code_hash_changed",
                        "code_hash": code_hash, "task_id": kwargs.get("task_id"),
                    })
                if command is not None:
                    runs = target.setdefault("command_runs", {})
                    if not isinstance(runs, dict):
                        runs = {}
                        target["command_runs"] = runs
                    task_id = str(kwargs.get("task_id") or "main")
                    run_key = _run_key(task_id, command, code_hash)
                    prev = runs.get(run_key) if isinstance(runs.get(run_key), dict) else {}
                    exit_status = kwargs.get("exit_code")
                    if exit_status is None:
                        exit_status = kwargs.get("exit_status")
                    if exit_status is None:
                        result = kwargs.get("result")
                        if isinstance(result, dict):
                            exit_status = result.get("exit_code", result.get("exit_status"))
                    runs[run_key] = {
                        "hash": code_hash,
                        "ts": round(time.time(), 3),
                        "count": int(prev.get("count", 0) or 0) + 1,
                        "tool": tool_name,
                        "task_id": task_id,
                        "command": command,
                        "raw_command": raw_cmd,
                        "exit_status": exit_status,
                    }
                    _log("command_run", tool=tool_name, command=command, raw=raw_cmd,
                         code_hash=code_hash, task_id=task_id, exit_status=exit_status)
                # refresh risk summary
                doc = risk_mod.load_doc(root)
                if inspection.stage == VERIFY:
                    gate = risk_mod.inspect_completion(doc, str(target.get("code_hash") or code_hash),
                                                       target.get("command_runs") or {})
                else:
                    plan_gate = risk_mod.inspect_plan(doc)
                    gate = plan_gate if not plan_gate.ok else risk_mod.inspect_code(doc)
                gate.stage = inspection.stage
                target["risk_summary"] = risk_mod.summary(gate, RISKS_FILE)
                target["risk_rows"] = risk_mod.rows(doc)

            state_mod.update(root, _record_post)
        except Exception as exc:  # noqa: BLE001
            _log("state_error", hook="post_tool_call", error=repr(exc))

        # Предупреждение агенту: команда запущена, но не совпадает ни с одной командой рисков.
        if command is not None and inspection.stage == VERIFY and mode in ("advisory", "enforce"):
            try:
                state_after = state_mod.load(root)
                if not state_after.get("corrupt"):
                    doc = risk_mod.load_doc(root)
                    current_hash = str(state_after.get("code_hash") or code_hash or "")
                    risk_commands = [item.command for item in doc.items if item.command]
                    matched = any(risk_mod.canonical_command(command) == risk_mod.canonical_command(rc)
                                  for rc in risk_commands)
                    credited = risk_mod._credited_commands_for_hash(state_after.get("command_runs") or {}, current_hash)
                    if risk_commands and not matched:
                        _WARNING = (
                            f"Команда запущена, но не совпала ни с одной Командой в {RISKS_FILE}: {command!r}. "
                            f"Скопируйте команду из risks.md буквально (или эквивалент python/python3 -m pytest). "
                            f"Засчитаны после hash: {', '.join(credited[:3]) if credited else '(нет)'}."
                        )
                        _log("command_mismatch_warning", command=command, code_hash=current_hash,
                             risk_commands=risk_commands[:5], credited=credited[:5])
                    elif matched and _WARNING and _WARNING.startswith("Команда запущена, но не совпала"):
                        _WARNING = None
            except Exception as exc:  # noqa: BLE001
                _log("warning_error", hook="post_tool_call", error=repr(exc))

    def pre_verify(**kwargs: Any) -> Optional[Dict[str, str]]:
        """Не давать закончить до проверки/закрытия рисков: до трёх продолжений на задачу."""
        try:
            root = _root()
            inspection = detect_stage(root)
            raw_task = kwargs.get("task_id")
            task = str(raw_task or "main")
            attempt = kwargs.get("attempt")
            try:
                kernel_used = max(0, int(attempt))
            except (TypeError, ValueError):
                kernel_used = 0
            used = max(_VERIFY_NUDGES.get(task, 0), kernel_used)

            if inspection.stage != VERIFY:
                # Not in verify yet: nudge unless budget exhausted.
                if used >= MAX_VERIFY_NUDGES:
                    _log("pre_verify", task_id=raw_task, task_key=task, stage=inspection.stage,
                         nudges=used, action="stop_not_verify")
                    session = str(kwargs.get("session_id") or "")
                    report_key = (session, task, "not_verify")
                    if report_key not in _INCOMPLETE_REPORTED:
                        try:
                            state = state_mod.load(root)
                            doc = None
                            if not state.get("corrupt"):
                                doc, gate, _summary = _risk_summary(root, inspection)
                            else:
                                gate = None
                            def _mark_incomplete(target: dict) -> dict:
                                target["stage"] = inspection.stage
                                if gate is not None and doc is not None:
                                    target["risk_summary"] = risk_mod.summary(gate, RISKS_FILE)
                                    target["risk_rows"] = risk_mod.rows(doc)
                                target["verify_incomplete"] = {
                                    "ts": round(time.time(), 3),
                                    "task_id": task,
                                    "stage": inspection.stage,
                                    "reason": inspection.reason,
                                    "nudges": used,
                                }
                                target["timeline"].append({
                                    "ts": round(time.time(), 3),
                                    "event": "verify_incomplete",
                                    "stage": inspection.stage,
                                    "task_id": task,
                                    "reason": inspection.reason,
                                })
                                return target
                            final_state = state_mod.update(root, _mark_incomplete)
                            try:
                                state_mod.write_report(root, final_state, {"status": "incomplete", "reason": "not_verify_budget_exhausted"})
                            except OSError as exc:
                                _log("report_error", error=repr(exc), task_id=raw_task)
                        except Exception as exc:  # noqa: BLE001
                            _log("state_error", hook="pre_verify_incomplete", error=repr(exc))
                        _INCOMPLETE_REPORTED.add(report_key)
                    return None
                _VERIFY_NUDGES[task] = used + 1
                _log("pre_verify_nudge", task_id=raw_task, task_key=task, stage=inspection.stage,
                     nudges=used + 1, reason=inspection.reason)
                state = state_mod.load(root)
                if state.get("corrupt"):
                    _report_corrupt(root, "pre_verify", state)
                    if mode == "enforce":
                        return {"action": "continue", "message": state_mod.FAILURE_MESSAGES["state_corrupt"]}
                    return None
                _refresh_code_hash(root, inspection)
                _, gate, summary = _risk_summary(root, inspection)
                msg = PLANNING_NUDGE_MESSAGE
                if gate.blockers:
                    b = gate.blockers[0]
                    hint = risk_mod._format_hint_for([b])
                    msg += f" Первый блокер: {b.get('rid')} [{b.get('code')}] {b.get('message')}. Файл: {RISKS_FILE}."
                    if hint:
                        msg += f" {hint}"
                return {"action": "continue", "message": msg}

            # In verify stage: check completion gate
            if _load_state(root, "pre_verify") is None:
                if mode == "enforce":
                    return {"action": "continue", "message": state_mod.FAILURE_MESSAGES["state_corrupt"]}
                return None
            code_hash_now, _, _ = _refresh_code_hash(root, inspection)
            state = state_mod.load(root)
            doc = risk_mod.load_doc(root)
            gate = risk_mod.inspect_completion(doc, str(state.get("code_hash") or code_hash_now or ""),
                                               state.get("command_runs") or {})
            gate.stage = VERIFY
            if gate.ok:
                session = str(kwargs.get("session_id") or "")
                report_key = (session, task)
                if report_key not in _REPORTED:
                    def _mark(target: dict) -> dict:
                        target["stage"] = VERIFY
                        target["risk_summary"] = risk_mod.summary(gate, RISKS_FILE)
                        target["risk_rows"] = risk_mod.rows(doc)
                        return target
                    final_state = state_mod.update(root, _mark)
                    try:
                        report = state_mod.write_report(root, final_state, None)
                    except OSError as exc:
                        _log("report_error", error=repr(exc), task_id=raw_task)
                        return None
                    _REPORTED.add(report_key)
                    _log("report", path=str(report), task_id=raw_task, session_id=session or None)
                return None

            # Completion not ok -> nudge
            if used >= MAX_VERIFY_NUDGES:
                _log("pre_verify", task_id=raw_task, task_key=task, stage=inspection.stage,
                     nudges=used, action="stop_incomplete")
                session = str(kwargs.get("session_id") or "")
                report_key = (session, task, "incomplete")
                if report_key not in _INCOMPLETE_REPORTED:
                    try:
                        def _mark_incomplete(target: dict) -> dict:
                            target["stage"] = VERIFY
                            target["risk_summary"] = risk_mod.summary(gate, RISKS_FILE)
                            target["risk_rows"] = risk_mod.rows(doc)
                            target["verify_incomplete"] = {
                                "ts": round(time.time(), 3),
                                "task_id": task,
                                "stage": VERIFY,
                                "reason": (gate.blockers[0].get("message") if gate.blockers else "риски не закрыты"),
                                "blocker": (gate.blockers[0] if gate.blockers else None),
                                "nudges": used,
                            }
                            target["timeline"].append({
                                "ts": round(time.time(), 3),
                                "event": "verify_incomplete",
                                "stage": VERIFY,
                                "task_id": task,
                                "reason": (gate.blockers[0].get("message") if gate.blockers else "риски не закрыты"),
                            })
                            return target
                        final_state = state_mod.update(root, _mark_incomplete)
                        # Пишем отчёт с пометкой incomplete, чтобы прогон был машинно-различим.
                        try:
                            state_mod.write_report(root, final_state, {"status": "incomplete", "reason": "verify_budget_exhausted"})
                        except OSError as exc:
                            _log("report_error", error=repr(exc), task_id=raw_task)
                    except Exception as exc:  # noqa: BLE001
                        _log("state_error", hook="pre_verify_incomplete", error=repr(exc))
                    _INCOMPLETE_REPORTED.add(report_key)
                return None
            _VERIFY_NUDGES[task] = used + 1
            first = gate.blockers[0] if gate.blockers else {"rid": "risks", "code": "blocked", "message": "риски не закрыты"}
            hint = risk_mod._format_hint_for([first]) if first else ""
            message = (VERIFY_NUDGE_MESSAGE +
                       f" Первый блокер: {first.get('rid')} [{first.get('code')}] {first.get('message')}. "
                       f"Файл: {RISKS_FILE}.")
            if hint:
                message += f" {hint}"
            _log("pre_verify_nudge", task_id=raw_task, task_key=task, stage=inspection.stage,
                 nudges=used + 1, reason=first.get("message"))
            _store_risk_summary(root, risk_mod.summary(gate, RISKS_FILE), VERIFY)
            return {"action": "continue", "message": message}
        except Exception as exc:  # noqa: BLE001
            _log("error", hook="pre_verify", error=repr(exc))
            return None

    ctx.register_hook("on_session_start", on_session_start)
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("post_tool_call", post_tool_call)
    ctx.register_hook("pre_verify", pre_verify)
    _log("registered", mode=mode, version=VERSION, extra_tools=sorted(extra_tools))
