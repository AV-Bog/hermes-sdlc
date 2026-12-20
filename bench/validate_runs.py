#!/usr/bin/env python3
"""Проверка полноты прогонов стенда перед агрегацией. Только читает файлы.

Пример:
    python3 bench/validate_runs.py --profile deepseek
    python3 bench/validate_runs.py --profile deepseek --task schedule-sync --json

Как и в `run.py`/`aggregate.py`, `meta.json` лежит в STATE_ROOT, а `verdict.json` —
в `bench/runs/<task>/<run>/`. Каталог без `meta.json`, созданный меньше 20 минут
назад, считается идущим прогоном (`in_progress`), а не ошибкой.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
RUNS = Path(os.environ.get("BENCH_RUNS_DIR", str(BENCH / "runs")))
PROFILES = BENCH / "model-profiles"
STATE_ROOT = Path(os.environ.get("BENCH_STATE_ROOT", str(Path.home() / ".hermes" / "bench")))
TASKS = ("schedule-sync", "spbu-timetable-bot")
ARMS = ("off", "skill", "advisory", "enforce")
EXPECTED_PER_ARM = 10
IN_PROGRESS_MINUTES = 20
VERDICT_FIELDS = ("score", "passed", "total", "summary")

if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
from bench_hash import bench_hash_problems, resolve_expected  # noqa: E402


def load_json(path: Path) -> tuple[str, dict | None]:
    """Прочитать объект JSON. Возврат: ('ok', dict) или причина, почему не вышло."""
    if not path.is_file():
        return "missing", None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return f"не читается ({type(exc).__name__})", None
    if not isinstance(data, dict):
        return "не объект JSON", None
    return "ok", data


def read_json(path: Path) -> dict | None:
    return load_json(path)[1]


def find_runs(profile: str, task: str) -> list[dict[str, Any]]:
    """Каталоги <task>/<profile>-<arm>-<NN>/ с разобранным плечом и повтором."""
    task_dir = RUNS / task
    if not task_dir.is_dir():
        return []
    pattern = re.compile(rf"^{re.escape(profile)}-(?P<arm>{'|'.join(ARMS)})-(?P<rep>\d+)$")
    found: list[dict[str, Any]] = []
    for path in sorted(task_dir.iterdir()):
        match = pattern.match(path.name)
        if not path.is_dir() or not match:
            continue
        found.append({
            "task": task,
            "run": path.name,
            "arm": match.group("arm"),
            "repeat": int(match.group("rep")),
            "path": path,
        })
    return found


def profile_expectations(profile: str) -> dict[str, Any]:
    """Ожидаемая модель и признак предварительности из профиля стенда."""
    data = read_json(PROFILES / f"{profile}.json") or {}
    model = data.get("model")
    reason = data.get("reason")
    return {
        "model": model.get("default") if isinstance(model, dict) else None,
        "provisional": isinstance(reason, str) and bool(reason.strip()),
    }


def age_minutes(path: Path) -> float:
    """Возраст каталога в минутах; на macOS есть время рождения, иначе ctime."""
    try:
        stat = path.stat()
    except OSError:
        return float("inf")
    created = getattr(stat, "st_birthtime", None)
    if created is None:
        created = stat.st_ctime
    return (time.time() - created) / 60


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_empty(value: Any) -> bool:
    """Пустой leaks: 0, None, пустая строка/контейнер или False."""
    if value is None or value is False:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return not value
    if is_number(value):
        return value == 0
    return False


def invalid_reason(meta: dict) -> str:
    """Причина невалидности в порядке приоритета из контракта прогона."""
    parts: list[str] = []
    reason = meta.get("invalid_reason")
    if isinstance(reason, str) and reason.strip():
        parts.append(f"invalid_reason: {reason.strip()}")
    elif reason is not None:
        parts.append(f"invalid_reason: {reason!r}")
    if meta.get("dry_run") is True:
        parts.append("dry_run=true")
    for key in ("timed_out", "timeout"):  # run.py пишет timed_out
        if meta.get(key) is True:
            parts.append(f"{key}=true")
    if "agent_exit" in meta:
        parts.append(f"agent_exit={meta.get('agent_exit')!r}")
    if not parts:
        parts.append(f"valid={meta.get('valid')!r}")
    return "; ".join(parts)


def check_meta(meta: dict, arm: str, repeat: int, task: str, profile: str,
               expectations: dict[str, Any],
               expected_hashes: dict[str, Any] | None = None) -> list[str]:
    """Проверки meta.json: личность прогона, режим, внутренние поля и метрики."""
    problems: list[str] = []

    # Имя каталога и meta не должны расходиться: иначе серию можно собрать из чужого профиля.
    for key, expected in (("task", task), ("arm", arm), ("repeat", repeat),
                          ("model_profile", profile)):
        if key not in meta:
            problems.append(f"нет meta.{key}")
        elif meta[key] != expected:
            problems.append(f"meta.{key}={meta[key]!r}, ожидалось {expected!r}")

    expected_model = expectations.get("model")
    if expected_model:
        if "model" not in meta:
            problems.append("нет meta.model")
        elif meta["model"] != expected_model:
            problems.append(f"meta.model={meta['model']!r}, ожидалось {expected_model!r}")
    expected_provisional = expectations.get("provisional", False)
    if "provisional" not in meta:
        problems.append("нет meta.provisional")
    elif meta["provisional"] is not expected_provisional:
        problems.append(
            f"meta.provisional={meta['provisional']!r}, ожидалось {expected_provisional!r}")

    valid = meta.get("valid") is True
    if not valid:
        problems.append("meta.valid != true: " + invalid_reason(meta))

    # При невалидном прогоне причина уже в invalid_reason; дубли не нужны.
    if valid:
        if "agent_exit" in meta and meta["agent_exit"] != 0:
            problems.append(f"agent_exit={meta.get('agent_exit')!r} (ожидается 0)")
        for key in ("timed_out", "timeout"):
            if key in meta and meta[key] is True:
                problems.append(f"{key}=true (прогон прерван)")
        if "grader_exit" in meta and meta["grader_exit"] != 0:
            problems.append(f"grader_exit={meta.get('grader_exit')!r} (ожидается 0)")

    if arm == "off":
        if "plugin" not in meta or meta["plugin"] is not None:
            problems.append(f"meta.plugin={meta.get('plugin')!r} в плече off (ожидается null)")
    elif arm == "skill":
        if meta.get("skill_installed") is not True:
            problems.append("плечо skill: нет meta.skill_installed=true")
        if not isinstance(meta.get("skill_sha256"), str) or not meta["skill_sha256"].strip():
            problems.append("плечо skill: нет meta.skill_sha256")
    else:
        if "plugin" not in meta:
            problems.append("нет meta.plugin: маркер загрузки плагина отсутствует")
        else:
            marker = meta["plugin"]
            if not isinstance(marker, dict):
                problems.append(f"meta.plugin={marker!r} (ожидается dict)")
            elif "error" in marker:
                problems.append(f"meta.plugin повреждён: {marker['error']}")
            elif not marker or marker.get("mode") != arm:
                problems.append(
                    f"plugin.mode={marker.get('mode')!r}, ожидалось {arm!r}")

    if "skill_reads" in meta:
        reads = meta["skill_reads"]
        # Плечо skill теперь лечится принудительным прелоадом (--skills): агент может ни разу
        # не вызвать skill_view, но текст скила уже в контексте. Засчитываем preload или чтение.
        if arm == "skill":
            preloaded = meta.get("skill_preloaded") is True
            if not preloaded and not (is_number(reads) and reads > 0):
                problems.append(
                    f"skill не применён: skill_preloaded={meta.get('skill_preloaded')!r}, "
                    f"skill_reads={reads!r} (ожидается прелоад или > 0)")
        elif arm == "off" and not (is_number(reads) and reads == 0):
            problems.append(f"skill_reads={reads!r} в плече off (ожидается 0)")

    if "leaks" in meta and not is_empty(meta["leaks"]):
        problems.append(f"leaks={meta['leaks']!r} (ожидается пусто)")

    if "duration_s" in meta:
        duration = meta["duration_s"]
        if not is_number(duration) or duration <= 0:
            problems.append(f"duration_s={duration!r} (ожидается > 0)")

    if "usage_db" in meta:
        usage = meta["usage_db"]
        if not isinstance(usage, dict):
            problems.append(f"usage_db={usage!r}: метрики выпадут из агрегации")
        else:
            for key in ("api_calls", "cost_usd"):
                if key not in usage:
                    problems.append(f"нет usage_db.{key}")
            main_calls = usage.get("api_calls", 0)
            aux_calls = usage.get("api_calls_aux", 0)
            if not is_number(main_calls) or not is_number(aux_calls) \
                    or main_calls + aux_calls <= 0:
                problems.append(
                    f"usage_db.api_calls+api_calls_aux={main_calls!r}+{aux_calls!r} "
                    "(ожидается > 0)")
            if "cost_usd" in usage:
                cost = usage["cost_usd"]
                if not is_number(cost) or cost < 0:
                    problems.append(f"usage_db.cost_usd={cost!r} (ожидается >= 0)")

    if "changed_files" not in meta:
        problems.append("нет changed_files")
    elif not isinstance(meta["changed_files"], list):
        problems.append(f"changed_files={meta['changed_files']!r} (ожидается список)")

    # Хеши стенда: прогон на другом стенде (старая фикстура, другой судья/плагин)
    # неотличим по личности и valid, но несравним с соседями по серии.
    if expected_hashes is not None:
        problems.extend(bench_hash_problems(meta.get("bench_hashes"), expected_hashes))

    return problems


def check_verdict(path: Path) -> list[str]:
    state, verdict = load_json(path)
    if state != "ok":
        if state == "missing":
            return ["нет verdict.json"]
        return [f"verdict.json: {state}"]
    missing = [field for field in VERDICT_FIELDS if field not in verdict]
    if missing:
        return ["verdict.json без полей: " + ", ".join(missing)]
    return []


def validate_run(entry: dict[str, Any], profile: str,
                 expectations: dict[str, Any],
                 expected_hashes: dict[str, Any] | None = None) -> dict[str, Any]:
    task, name, arm = entry["task"], entry["run"], entry["arm"]
    result: dict[str, Any] = {
        "task": task,
        "run": name,
        "arm": arm,
        "repeat": entry["repeat"],
        "status": "ok",
        "problems": [],
    }

    meta_path = STATE_ROOT / task / name / "meta.json"
    state, meta = load_json(meta_path)
    if state == "missing" and (entry["path"] / "meta.json").is_file():
        # На случай стенда, где meta.json лежит рядом с verdict.json.
        meta_path = entry["path"] / "meta.json"
        state, meta = load_json(meta_path)

    if state != "ok":
        if state == "missing" and age_minutes(entry["path"]) < IN_PROGRESS_MINUTES:
            result["status"] = "in_progress"
            return result
        result["status"] = "error"
        result["problems"].append("нет meta.json" if state == "missing" else f"meta.json: {state}")
        return result

    problems = check_meta(meta, arm, entry["repeat"], task, profile, expectations, expected_hashes)
    problems.extend(check_verdict(RUNS / task / name / "verdict.json"))
    result["problems"] = problems
    result["status"] = "error" if problems else "ok"
    return result


def md_cell(value: Any) -> str:
    return str(value).replace("|", r"\|").replace("\n", " ")


def render_markdown(profile: str, rows: list[dict[str, Any]],
                    completeness: dict[str, Any] | None = None) -> str:
    lines = [
        f"# Валидация прогонов: {profile}",
        "",
        "| прогон | статус | проблемы |",
        "|---|---|---|",
    ]
    for row in rows:
        issues = md_cell("; ".join(row["problems"])) or "—"
        lines.append(f"| {row['task']}/{row['run']} | {row['status']} | {issues} |")
    ready = sum(row["status"] == "ok" for row in rows)
    lines += ["", f"готово к агрегации: {ready}/{len(rows)}"]
    if completeness:
        lines.append(
            f"полнота серии: {completeness['complete_pairs']}/{completeness['total_pairs']} "
            f"пар задача/плечо по {completeness['expected_per_arm']} прогонов")
        for problem in completeness.get("problems", []):
            lines.append(f"- {problem}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="deepseek",
                    help="профиль модели из имени каталога (по умолчанию deepseek)")
    ap.add_argument("--task", choices=TASKS, help="ограничиться одной задачей")
    ap.add_argument("--expected-per-arm", type=int, default=EXPECTED_PER_ARM,
                    help=f"сколько прогонов ждать на пару задача/плечо (по умолчанию {EXPECTED_PER_ARM})")
    ap.add_argument("--json", action="store_true", help="вывести те же данные в JSON")
    args = ap.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.profile):
        ap.error("некорректное имя профиля")
    if args.expected_per_arm < 1:
        ap.error("--expected-per-arm должно быть положительным")

    expectations = profile_expectations(args.profile)
    tasks = [args.task] if args.task else list(TASKS)
    resolved = resolve_expected(args.profile, tasks)
    expected_by_task = resolved["expected"]
    pairs = {(task, arm): [] for task in tasks for arm in ARMS}
    rows: list[dict[str, Any]] = []
    for task in tasks:
        for entry in find_runs(args.profile, task):
            pairs[(task, entry["arm"])].append(entry)
            rows.append(validate_run(entry, args.profile, expectations,
                                     expected_by_task.get(task)))

    # Полнота - это не только количество: повторы обязаны быть ровно 1..N. Иначе серия
    # из десяти прогонов с номерами 11..20 считалась бы готовой, хотя это другие повторы.
    expected_repeats = set(range(1, args.expected_per_arm + 1))
    series_problems = []
    for (task, arm), entries in pairs.items():
        actual_repeats = {entry["repeat"] for entry in entries}
        if len(entries) != args.expected_per_arm or actual_repeats != expected_repeats:
            series_problems.append(
                f"{task}/{arm}: {len(entries)} прогонов, повторы "
                f"{sorted(actual_repeats)}, ожидалось 1..{args.expected_per_arm}")
    manifest_info = None
    if resolved["manifest_error"]:
        series_problems.append(f"манифест серии: {resolved['manifest_error']}")
    elif resolved["manifest"] is not None:
        manifest_info = {
            "created_at": resolved["manifest"].get("created_at"),
            "git_commit": resolved["manifest"].get("git_commit"),
            "drift_tasks": resolved["drift_tasks"],
        }
    if resolved["drift_tasks"]:
        series_problems.append(
            "стенд изменился с начала серии (манифест): " + ", ".join(resolved["drift_tasks"])
            + "; прогоны серии сравнимы только с манифестом, не с текущим стендом")
    complete = not series_problems
    completeness = {
        "expected_per_arm": args.expected_per_arm,
        "expected_repeats": sorted(expected_repeats),
        "total_pairs": len(pairs),
        "complete_pairs": len(pairs) - len(series_problems),
        "complete": complete,
        "problems": series_problems,
    }
    ready = sum(row["status"] == "ok" for row in rows)
    errors = sum(row["status"] == "error" for row in rows)
    in_progress = sum(row["status"] == "in_progress" for row in rows)
    report = {
        "profile": args.profile,
        "expectations": expectations,
        "manifest": manifest_info,
        "runs": rows,
        "completeness": completeness,
        "totals": {
            "ready": ready,
            "total": len(rows),
            "errors": errors,
            "in_progress": in_progress,
        },
        "summary": f"готово к агрегации: {ready}/{len(rows)}",
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(render_markdown(args.profile, rows, completeness))
    if errors or in_progress or not rows or not complete:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
