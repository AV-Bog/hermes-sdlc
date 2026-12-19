"""Парсинг и гейты `risks.md` для hermes-sdlc-risk.

Канон формата (блоки, не таблица):

    ## R1 — Короткое имя
    - Категория: Рестарт/состояние
    - Неопределённость: ...
    - Статус: допущение            # ответ|найдено|допущение|N/A|открыто (пусто=открыто)
    - Источник/допущение: ...
    - Решение: ...
    - Проверка/критерий: ...       # наблюдаемый эффект
    - Covers: R1,R2                # по умолчанию свой R#
    - Команда: python3 -m pytest -q
    - Результат:                   # pass|fail|infra|N/A|пусто
    - Причина: ...

Правила: один блок = `## R<id>`; ключи case-insensitive, `ё=е`; одно поле = одна строка;
неизвестные ключи игнорируются; дубли `R#` = ошибка парсинга. `Covers` = CSV ID,
пробелы игнорируются, только существующие `R#`.

Гейты:
- inspect_plan(doc): можно писать design.md. Нужны R#, Неопределённость, Источник/допущение,
  валидный Статус. Решение/Проверка/Команда/Результат могут быть пустыми.
- inspect_code(doc): можно писать код. Нужны Решение и Проверка/критерий, Статус != открыто,
  N/A в статусе требует Причину, 6 базовых категорий покрыты (не-N/A или N/A+причина).
  Результат может быть пустым.
- inspect_completion(doc, code_hash, command_runs): можно завершать. Результат непустой у каждого R#.
  pass — команда непуста и нормализованная команда есть в command_runs с run.hash == current code_hash.
  fail/infra — то же + Причина; блокируют завершение. N/A — Причина; команда не требуется.

Ограничение: проверяется факт запуска после code_hash, не успех команды.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

RISKS_FILE = "risks.md"

HEADER_RE = re.compile(r"^\s{0,3}##\s+(R\d+)\b(?:\s*[-—:]\s*(.*))?\s*$", re.IGNORECASE)
FIELD_RE = re.compile(r"^\s*-\s*([^:]+?)\s*:\s*(.*?)\s*$")

STATUS_OPEN = "открыто"
STATUS_ANSWER = "ответ"
STATUS_FOUND = "найдено"
STATUS_ASSUMPTION = "допущение"
STATUS_NA = "n/a"
PLANNING_STATUSES = {STATUS_OPEN, STATUS_ANSWER, STATUS_FOUND, STATUS_ASSUMPTION, STATUS_NA}

RESULT_PASS = "pass"
RESULT_FAIL = "fail"
RESULT_INFRA = "infra"
RESULT_NA = "n/a"
RESULT_EMPTY = ""
RESULTS = {RESULT_PASS, RESULT_FAIL, RESULT_INFRA, RESULT_NA, RESULT_EMPTY}

REQUIRED_PLAN_FIELDS = (
    "uncertainty",
    "status",
    "source",
)

REQUIRED_CODE_FIELDS = (
    "uncertainty",
    "status",
    "source",
    "decision",
    "check",
)

# Backward-compatible name
REQUIRED_PLANNING_FIELDS = REQUIRED_CODE_FIELDS

FIELD_ALIASES = {
    "категория": "category",
    "неопределенность": "uncertainty",
    "статус": "status",
    "источник/допущение": "source",
    "источник": "source",
    "допущение": "source",
    "решение": "decision",
    "проверка/критерий": "check",
    "проверка": "check",
    "критерий": "check",
    "covers": "covers",
    "команда": "command",
    "результат": "result",
    "причина": "reason",
}

FIELD_LABELS = {
    "category": "Категория",
    "uncertainty": "Неопределённость",
    "status": "Статус",
    "source": "Источник/допущение",
    "decision": "Решение",
    "check": "Проверка/критерий",
    "covers": "Covers",
    "command": "Команда",
    "result": "Результат",
    "reason": "Причина",
}

BASE_CATEGORIES = (
    "время/догон",
    "рестарт/состояние",
    "идемпотентность",
    "частичный сбой/таймаут",
    "чужие данные",
    "no-op",
)


def _norm(text: str) -> str:
    return " ".join((text or "").replace("ё", "е").replace("Ё", "Е").strip().lower().split())


def normalize_command(text: Any) -> str:
    """Нормализация команды для кредитования: только trim + collapse whitespace."""
    if not isinstance(text, str):
        return ""
    return " ".join(text.strip().split())


_PYTHON_EXE = re.compile(r"^(?:python(?:3(?:\.\d+)?)?|py)$")
_PYTEST_EXE = re.compile(r"^(?:pytest(?:\.py)?)$")


def canonical_command(text: Any) -> str:
    """Канонизация для сопоставления команд зачёта.

    Сверх whitespace-нормализации выравнивает только безопасные эквиваленты
    запуска pytest: `python3 -m pytest ...` / `python -m pytest ...` / `pytest ...`.
    Не угадывает семантику произвольных shell-команд.
    """
    cmd = normalize_command(text) if isinstance(text, str) else (text if isinstance(text, str) else "")
    if not isinstance(text, str):
        # допускаем уже нормализованные строки из state
        cmd = " ".join(str(text).strip().split()) if text is not None else ""
    else:
        cmd = normalize_command(text)
    if not cmd:
        return ""
    parts = cmd.split()
    if len(parts) >= 3 and _PYTHON_EXE.match(parts[0]) and parts[1] == "-m" and _PYTEST_EXE.match(parts[2]):
        parts = ["pytest", *parts[3:]]
    elif parts and _PYTEST_EXE.match(parts[0]):
        parts = ["pytest", *parts[1:]]
    if parts and parts[0].startswith("./") and len(parts[0]) > 2:
        parts[0] = parts[0][2:]
    return " ".join(parts)


def normalize_status(value: str) -> str:
    raw = _norm(value)
    if not raw:
        return STATUS_OPEN
    if raw in {"n/a", "na"}:
        return STATUS_NA
    return raw


def normalize_result(value: str) -> str:
    raw = _norm(value)
    if not raw:
        return RESULT_EMPTY
    if raw in {"n/a", "na"}:
        return RESULT_NA
    return raw


def _canonical_id(rid: str) -> str:
    match = re.fullmatch(r"R(\d+)", rid.strip(), re.IGNORECASE)
    if not match:
        return rid.strip().upper()
    return f"R{int(match.group(1))}"


def _category_key(value: str) -> str:
    return _norm(value)


@dataclass
class RiskItem:
    rid: str
    title: str
    fields: Dict[str, str] = field(default_factory=dict)
    line: int = 0

    def get(self, name: str) -> str:
        return str(self.fields.get(name, "")).strip()

    @property
    def status(self) -> str:
        return normalize_status(self.get("status"))

    @property
    def result(self) -> str:
        return normalize_result(self.get("result"))

    @property
    def command(self) -> str:
        return normalize_command(self.get("command"))

    @property
    def covers(self) -> Tuple[str, ...]:
        raw = self.get("covers")
        if not raw:
            return (_canonical_id(self.rid),)
        parts = [part.strip() for part in raw.split(",")]
        items = []
        for part in parts:
            if not part:
                continue
            items.append(_canonical_id(part))
        return tuple(dict.fromkeys(items)) or (_canonical_id(self.rid),)


@dataclass
class RisksDoc:
    items: List[RiskItem] = field(default_factory=list)
    errors: List[Dict[str, str]] = field(default_factory=list)
    source: str = RISKS_FILE

    @property
    def ok(self) -> bool:
        return not self.errors

    def by_id(self) -> Dict[str, RiskItem]:
        return {_canonical_id(item.rid): item for item in self.items}


@dataclass
class Gate:
    ok: bool
    blockers: List[Dict[str, str]] = field(default_factory=list)
    counters: Dict[str, int] = field(default_factory=dict)
    next_step: str = ""
    stage: str = "design"

    @property
    def reason(self) -> str:
        if self.ok:
            return self.next_step or "ok"
        if self.blockers:
            first = self.blockers[0]
            rid = first.get("rid") or "risks"
            return f"{rid}: {first.get('message', 'блокер')}"
        return "риски не закрыты"


def _blocker(rid: str, field_name: str, code: str, message: str) -> Dict[str, str]:
    return {"rid": rid, "field": field_name, "code": code, "message": message}


def parse_risks(text: Optional[str], source: str = RISKS_FILE) -> RisksDoc:
    """Распарсить risks.md. `None`/пустой текст -> пустой doc без блоков."""
    doc = RisksDoc(source=source)
    if text is None:
        doc.errors.append(_blocker("risks", "file", "missing", f"нет {source}"))
        return doc
    current: Optional[RiskItem] = None
    seen: Dict[str, int] = {}
    for index, raw in enumerate(text.splitlines(), start=1):
        header = HEADER_RE.match(raw)
        if header:
            rid = _canonical_id(header.group(1))
            if rid in seen:
                doc.errors.append(_blocker(rid, "header", "duplicate_risk",
                                           f"дублируется блок {rid} (строки {seen[rid]} и {index})"))
            title = (header.group(2) or "").strip()
            current = RiskItem(rid=rid, title=title, line=index)
            doc.items.append(current)
            seen[rid] = index
            continue
        if current is None:
            continue
        field_match = FIELD_RE.match(raw)
        if not field_match:
            continue
        key = _norm(field_match.group(1))
        canonical = FIELD_ALIASES.get(key)
        if canonical is None:
            continue
        # Одно поле = одна строка; повтор ключа - ошибка.
        if canonical in current.fields:
            doc.errors.append(_blocker(current.rid, FIELD_LABELS.get(canonical, canonical),
                                       "duplicate_field",
                                       f"{current.rid}: поле «{FIELD_LABELS.get(canonical, canonical)}» задано повторно"))
            continue
        current.fields[canonical] = field_match.group(2).strip()

    known_ids = {_canonical_id(item.rid) for item in doc.items}
    for item in doc.items:
        rid = _canonical_id(item.rid)
        for covered in item.covers:
            if not re.fullmatch(r"R\d+", covered):
                doc.errors.append(_blocker(rid, "Covers", "bad_cover",
                                           f"{rid}: неверный id в Covers: {covered}"))
            elif covered not in known_ids:
                doc.errors.append(_blocker(rid, "Covers", "unknown_cover",
                                           f"{rid}: Covers ссылается на неизвестный риск {covered}"))
        if item.status not in PLANNING_STATUSES:
            doc.errors.append(_blocker(rid, "Статус", "bad_status",
                                       f"{rid}: недопустимый статус «{item.get('status') or '(пусто)'}»"))
        if item.result not in RESULTS:
            doc.errors.append(_blocker(rid, "Результат", "bad_result",
                                       f"{rid}: недопустимый результат «{item.get('result')}»"))
    return doc


def _base_blockers(doc: RisksDoc, required_fields: Tuple[str, ...], *, require_code_fields: bool) -> List[Dict[str, str]]:
    blockers: List[Dict[str, str]] = []
    if doc.errors:
        blockers.extend(doc.errors)
    if not doc.items and not any(err.get("code") == "missing" for err in doc.errors):
        blockers.append(_blocker("risks", "file", "empty", "в risks.md нет ни одного блока R#"))
    if any(err.get("code") == "missing" for err in doc.errors):
        return blockers

    seen_categories: Dict[str, str] = {}
    for item in doc.items:
        rid = _canonical_id(item.rid)
        for name in required_fields:
            value = item.get(name)
            if not value:
                blockers.append(_blocker(rid, FIELD_LABELS[name], "missing_field",
                                         f"{rid}: не заполнено поле «{FIELD_LABELS[name]}»"))
        status = item.status
        if status not in PLANNING_STATUSES:
            blockers.append(_blocker(rid, "Статус", "bad_status",
                                     f"{rid}: недопустимый статус «{item.get('status') or '(пусто)'}»"))
        if require_code_fields and status == STATUS_OPEN:
            blockers.append(_blocker(rid, "Статус", "status_open",
                                     f"{rid}: статус «{item.get('status') or 'открыто'}» не закрыт для перехода к коду"))
        if status == STATUS_NA and not item.get("reason"):
            blockers.append(_blocker(rid, "Причина", "na_without_reason",
                                     f"{rid}: статус N/A требует причину"))
        if item.result not in RESULTS:
            blockers.append(_blocker(rid, "Результат", "bad_result",
                                     f"{rid}: недопустимый результат «{item.get('result')}»"))

        cat = _category_key(item.get("category"))
        if cat:
            covered = status != STATUS_NA or bool(item.get("reason"))
            if covered:
                seen_categories.setdefault(cat, rid)

    if require_code_fields:
        present = set(seen_categories)
        for base in BASE_CATEGORIES:
            key = _category_key(base)
            if key not in present:
                blockers.append(_blocker("risks", "Категория", "missing_category",
                                         f"не покрыта базовая категория «{base}» (нужна строка не-N/A или N/A с причиной)"))
    return blockers


def _plan_blockers(doc: RisksDoc) -> List[Dict[str, str]]:
    # Можно писать design.md: базовая фиксация R#/неопределённость/источник/статус.
    # Решение/Проверка/Команда/Результат могут быть пустыми.
    return _base_blockers(doc, REQUIRED_PLAN_FIELDS, require_code_fields=False)


def _code_blockers(doc: RisksDoc) -> List[Dict[str, str]]:
    # Можно писать код: решение+проверка есть, категории покрыты, статусы не открыты.
    # Результат может быть пустым.
    return _base_blockers(doc, REQUIRED_CODE_FIELDS, require_code_fields=True)


def _credited_run(runs: Mapping[str, Any], command: str, code_hash: str) -> Optional[Mapping[str, Any]]:
    if not command or not code_hash:
        return None
    expected = canonical_command(command)
    for value in runs.values():
        if not isinstance(value, Mapping):
            continue
        cmd = str(value.get("command") or "")
        same_hash = str(value.get("hash") or "") == code_hash
        if not same_hash:
            continue
        if cmd == command or (expected and canonical_command(cmd) == expected):
            return value
    # backward compat: old key was the command itself
    value = runs.get(command)
    if isinstance(value, Mapping) and str(value.get("hash") or "") == code_hash:
        return value
    return None


def _credited_commands_for_hash(runs: Mapping[str, Any], code_hash: str) -> list[str]:
    out: list[str] = []
    if not code_hash or not isinstance(runs, Mapping):
        return out
    for value in runs.values():
        if not isinstance(value, Mapping):
            continue
        if str(value.get("hash") or "") != code_hash:
            continue
        cmd = str(value.get("command") or "").strip()
        if cmd and cmd not in out:
            out.append(cmd)
    return out


def _completion_blockers(doc: RisksDoc, code_hash: str, command_runs: Mapping[str, Any]) -> List[Dict[str, str]]:
    blockers = _code_blockers(doc)
    if blockers:
        return blockers
    runs = command_runs if isinstance(command_runs, Mapping) else {}
    current_hash = str(code_hash or "")

    # Структурная проверка covers: если строка ссылается на другой R#, команды должны совпасть.
    by_id = {_canonical_id(item.rid): item for item in doc.items}
    for item in doc.items:
        rid = _canonical_id(item.rid)
        cmd = item.command
        for covered in item.covers:
            if covered == rid:
                continue
            other = by_id.get(covered)
            if other is None:
                continue
            other_cmd = other.command
            if cmd and other_cmd and canonical_command(cmd) != canonical_command(other_cmd):
                blockers.append(_blocker(rid, "Covers", "covers_command_mismatch",
                                         f"{rid}: команда не совпадает с {covered} при covers ({cmd!r} != {other_cmd!r})"))

    for item in doc.items:
        rid = _canonical_id(item.rid)
        result = item.result
        reason = item.get("reason")
        command = item.command
        if result == RESULT_EMPTY:
            blockers.append(_blocker(rid, "Результат", "result_empty",
                                     f"{rid}: результат не заполнен (нужен pass/fail/infra/N/A)"))
            continue
        if result == STATUS_OPEN:
            blockers.append(_blocker(rid, "Результат", "result_open",
                                     f"{rid}: результат «открыто» не закрывает проверку"))
            continue
        if result == RESULT_NA:
            if not reason:
                blockers.append(_blocker(rid, "Причина", "na_without_reason",
                                         f"{rid}: результат N/A требует причину"))
            continue
        if result in {RESULT_PASS, RESULT_FAIL, RESULT_INFRA}:
            if not command:
                blockers.append(_blocker(rid, "Команда", "missing_command",
                                         f"{rid}: для результата {result} нужна команда"))
                continue
            run = _credited_run(runs, command, current_hash)
            if run is None:
                credited = _credited_commands_for_hash(runs, current_hash)
                seen = ", ".join(credited[:3]) if credited else "(нет)"
                more = "" if len(credited) <= 3 else f" (+ещё {len(credited) - 3})"
                blockers.append(_blocker(rid, "Команда", "command_not_credited",
                                         f"{rid}: команда не запускалась после текущего code_hash ({current_hash or 'нет hash'}). "
                                         f"Ожидалась команда: {command!r}. Засчитаны после hash: {seen}{more}. "
                                         f"Скопируйте команду из risks.md и запустите её после последней правки кода."))
                continue
            if result in {RESULT_FAIL, RESULT_INFRA}:
                if not reason:
                    blockers.append(_blocker(rid, "Причина", "missing_reason",
                                             f"{rid}: результат {result} требует причину"))
                blockers.append(_blocker(rid, "Результат", f"result_{result}",
                                         f"{rid}: результат {result} блокирует завершение"
                                         + (f" ({reason})" if reason else "")))
            continue
        blockers.append(_blocker(rid, "Результат", "bad_result",
                                 f"{rid}: недопустимый результат «{item.get('result')}»"))
    return blockers


def _counters(doc: RisksDoc, blockers: List[Dict[str, str]], code_hash: str = "",
              command_runs: Mapping[str, Any] | None = None) -> Dict[str, int]:
    runs = command_runs if isinstance(command_runs, Mapping) else {}
    current_hash = str(code_hash or "")
    total = len(doc.items)
    open_count = 0
    unclosed = 0
    no_run = 0
    for item in doc.items:
        if item.status == STATUS_OPEN:
            open_count += 1
        result = item.result
        if result == RESULT_EMPTY or item.status == STATUS_OPEN:
            unclosed += 1
        if result in {RESULT_PASS, RESULT_FAIL, RESULT_INFRA}:
            command = item.command
            if not command or _credited_run(runs, command, current_hash) is None:
                no_run += 1
    return {
        "total": total,
        "open": open_count,
        "unclosed": unclosed,
        "no_run_after_hash": no_run,
        "blockers": len(blockers),
    }


def inspect_plan(doc: RisksDoc) -> Gate:
    blockers = _plan_blockers(doc)
    counters = _counters(doc, blockers)
    next_step = "можно писать design.md" if not blockers else "зафиксируй базовые риски в risks.md"
    return Gate(ok=not blockers, blockers=blockers, counters=counters, next_step=next_step, stage="design")


def inspect_design(doc: RisksDoc) -> Gate:
    # Backward-compatible alias: old name meant "can write design".
    return inspect_plan(doc)


def inspect_code(doc: RisksDoc) -> Gate:
    blockers = _code_blockers(doc)
    counters = _counters(doc, blockers)
    next_step = "можно переходить к коду" if not blockers else "закрой первый блокер в risks.md"
    return Gate(ok=not blockers, blockers=blockers, counters=counters, next_step=next_step, stage="design")


def inspect_completion(doc: RisksDoc, code_hash: str, command_runs: Mapping[str, Any]) -> Gate:
    blockers = _completion_blockers(doc, code_hash, command_runs)
    counters = _counters(doc, blockers, code_hash=code_hash, command_runs=command_runs)
    next_step = "риски закрыты, можно завершать" if not blockers else "закрой первый блокер в risks.md"
    return Gate(ok=not blockers, blockers=blockers, counters=counters, next_step=next_step, stage="verify")


FORMAT_HINT = (
    "Формат risks.md: `## R1 — имя` + поля "
    "`Категория/Неопределённость/Статус/Источник/допущение/Решение/"
    "Проверка/критерий/Covers/Команда/Результат/Причина`."
)


def _format_hint_for(blockers: List[Dict[str, str]]) -> str:
    if not blockers:
        return ""
    codes = {str(b.get("code") or "") for b in blockers}
    structural = {
        "missing", "empty", "missing_header", "unknown_field", "duplicate_field",
        "bad_status", "bad_result", "missing_field", "bad_cover", "unknown_cover",
    }
    if codes & structural:
        return FORMAT_HINT
    return ""


def summary(gate: Gate, path: str = RISKS_FILE) -> str:
    """Короткая сводка для pre_llm_call (<=8 строк)."""
    counters = gate.counters or {}
    first = gate.blockers[0] if gate.blockers else None
    first_text = "-"
    if first:
        rid = first.get("rid") or "risks"
        first_text = f"{rid} [{first.get('code','')}] {first.get('message','')}"
    lines = [
        f"риски: {'ok' if gate.ok else 'блок'} ({gate.stage})",
        f"total={counters.get('total', 0)} open={counters.get('open', 0)} "
        f"unclosed={counters.get('unclosed', 0)} no_run_after_hash={counters.get('no_run_after_hash', 0)}",
        f"первый блокер: {first_text}",
        f"следующий шаг: {gate.next_step or '-'}",
        f"файл: {path}",
    ]
    hint = _format_hint_for(gate.blockers or [])
    if hint:
        lines.append(f"формат: {hint}")
    # гарантируем <=8 строк
    return "\n".join(lines[:8])


def rows(doc: RisksDoc) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for item in doc.items:
        out.append({
            "rid": _canonical_id(item.rid),
            "source": item.get("source"),
            "decision": item.get("decision"),
            "command": item.get("command"),
            "result": item.get("result"),
            "reason": item.get("reason"),
        })
    return out


def load_doc(root: Any) -> RisksDoc:
    from pathlib import Path
    path = Path(root) / RISKS_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return parse_risks(None, source=RISKS_FILE)
    except OSError as exc:
        doc = RisksDoc(source=RISKS_FILE)
        doc.errors.append(_blocker("risks", "file", "unreadable", f"не удалось прочитать {RISKS_FILE}: {exc}"))
        return doc
    return parse_risks(text, source=RISKS_FILE)
