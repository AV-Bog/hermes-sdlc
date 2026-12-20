#!/usr/bin/env python3
"""Сводка прогонов стенда по профилю модели. Ничего не меняет, только читает.

Пример:
    python3 bench/aggregate.py --profile deepseek
    python3 bench/aggregate.py --profile deepseek --task schedule-sync --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
RUNS = Path(os.environ.get("BENCH_RUNS_DIR", str(BENCH / "runs")))
PROFILES = BENCH / "model-profiles"
STATE_ROOT = Path(os.environ.get("BENCH_STATE_ROOT", str(Path.home() / ".hermes" / "bench")))
TASKS = ("schedule-sync", "spbu-timetable-bot")
ARMS = ("off", "skill", "advisory", "enforce")
EMPTY = "—"

if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
from bench_hash import bench_hash_drift as _hash_drift  # noqa: E402
from bench_hash import bench_hash_problems as _hash_problems  # noqa: E402
from bench_hash import resolve_expected  # noqa: E402


def read_json(path: Path) -> dict | None:
    """Вернуть dict из файла или None, если файла нет/он не читается."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def find_runs(profile: str, task: str, arm: str | None = None) -> dict[str, list[str]]:
    """Каталоги <task>/<profile>-<arm>-<NN>/, сгруппированные по плечу."""
    found: dict[str, list[str]] = {a: [] for a in ARMS}
    task_dir = RUNS / task
    if not task_dir.is_dir():
        return found
    pattern = re.compile(
        rf"^{re.escape(profile)}-(?P<arm>{'|'.join(ARMS)})-(?P<rep>\d+)$"
    )
    for path in sorted(task_dir.iterdir()):
        match = pattern.match(path.name)
        if path.is_dir() and match and (arm is None or match.group("arm") == arm):
            found[match.group("arm")].append(path.name)
    return found


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def numeric_stats(values: list[float], digits: int | None = None) -> dict[str, float | int | None]:
    """Медиана и размах (min–max) с округлением по заданной точности."""
    if not values:
        return {"median": None, "min": None, "max": None}
    stats = {
        "median": statistics.median(values),
        "min": min(values),
        "max": max(values),
    }
    if digits is None:
        return {key: round(value) for key, value in stats.items()}
    return {key: round(value, digits) for key, value in stats.items()}


def fmt_stats(stats: dict[str, float | int | None], digits: int = 0) -> str:
    if stats["median"] is None:
        return EMPTY
    if digits:
        return f"{stats['median']:.{digits}f} / {stats['min']:.{digits}f}–{stats['max']:.{digits}f}"
    return f"{stats['median']} / {stats['min']}–{stats['max']}"


def has_design_md(changed: Any) -> bool:
    """design.md считается и как ./design.md, и как project/design.md, и после R."""
    if not isinstance(changed, list):
        return False
    for item in changed:
        if not isinstance(item, str):
            continue
        path = item.strip().strip('"').strip("'")
        if " -> " in path:
            path = path.rsplit(" -> ", 1)[1].strip()
        path = path.replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        if path == "design.md" or path.endswith("/design.md"):
            return True
    return False


def plugin_mismatch(meta: dict) -> bool:
    """Маркер плеча есть, но его mode не совпадает с заявленным плечом."""
    marker = meta.get("plugin")
    arm = meta.get("arm")
    if not isinstance(marker, dict) or not isinstance(arm, str):
        return False
    mode = marker.get("mode")
    return mode is not None and mode != arm


def invalid_label(meta: dict) -> str:
    reason = meta.get("invalid_reason")
    if isinstance(reason, str) and reason.strip():
        label = reason.strip()
    elif meta.get("dry_run"):
        label = "dry-run (valid=null)"
    else:
        label = f"причина не указана (valid={meta.get('valid')!r})"

    details: list[str] = []
    if "agent_exit" in meta and meta.get("agent_exit") is not None and meta["agent_exit"] != 0:
        details.append(f"agent_exit != 0 ({meta['agent_exit']!r})")
    if meta.get("timed_out"):
        details.append("timeout")
    if "grader_exit" in meta and meta.get("grader_exit") not in (0, None):
        details.append(f"grader_exit != 0 ({meta['grader_exit']!r})")
    if plugin_mismatch(meta):
        details.append("plugin mode mismatch")
    return f"{label} [{'; '.join(details)}]" if details else label


def diagnostic_record(task: str, arm: str, name: str, meta: dict | None,
                      expected_hashes: dict[str, Any] | None = None) -> dict[str, Any]:
    """Одна строка диагностики прогона; все поля есть и без meta.json."""
    if meta is None:
        return {
            "run": name,
            "task": task,
            "arm": arm,
            "meta": False,
            "valid": None,
            "grader_exit": None,
            "agent_exit": None,
            "leaks": None,
            "skill_reads": None,
            "plugin_marker": None,
            "dry_run": None,
            "invalid_reason": None,
            "timeout": None,
            "bench_hash_problems": [],
        }
    return {
        "run": name,
        "task": task,
        "arm": arm,
        "meta": True,
        "valid": meta.get("valid"),
        "grader_exit": meta.get("grader_exit"),
        "agent_exit": meta.get("agent_exit"),
        "leaks": meta.get("leaks"),
        "skill_reads": meta.get("skill_reads"),
        "plugin_marker": meta.get("plugin"),
        "dry_run": meta.get("dry_run"),
        "invalid_reason": meta.get("invalid_reason"),
        "timeout": meta.get("timed_out"),
        "bench_hash_problems": _hash_problems(meta.get("bench_hashes"), expected_hashes),
    }


def diagnostic_flags(records: list[dict[str, Any]]) -> dict[str, int | None]:
    """Счётчики ненулевой/подозрительной диагностики по набору прогонов."""
    leaks = [r["leaks"] for r in records if is_number(r["leaks"]) and r["leaks"] > 0]
    return {
        "grader_exit_nonzero": sum(
            is_number(r["grader_exit"]) and r["grader_exit"] != 0 for r in records
        ),
        "agent_exit_nonzero": sum(
            r["agent_exit"] is not None and is_number(r["agent_exit"]) and r["agent_exit"] != 0
            for r in records
        ),
        "leaks_positive": len(leaks),
        "leaks_max": max(leaks) if leaks else None,
        "skill_reads_zero": sum(r["skill_reads"] == 0 for r in records),
        "skill_reads_null": sum(r["skill_reads"] is None and r["meta"] for r in records),
        "plugin_marker_present": sum(isinstance(r["plugin_marker"], dict) for r in records),
        "plugin_mode_mismatch": sum(
            isinstance(r["plugin_marker"], dict)
            and r["plugin_marker"].get("mode") is not None
            and r["plugin_marker"].get("mode") != r["arm"]
            for r in records
        ),
        "dry_run": sum(r["dry_run"] is True for r in records),
        "invalid_reason_present": sum(
            isinstance(r["invalid_reason"], str) and bool(r["invalid_reason"].strip())
            for r in records
        ),
        "timeout": sum(r["timeout"] is True for r in records),
        "bench_hash_mismatch": sum(bool(r.get("bench_hash_problems")) for r in records),
    }


def fmt_diagnostics(flags: dict[str, int | None]) -> str | None:
    """Короткая строка под таблицей: только то, что реально ненулевое."""
    parts: list[str] = []
    for key, label in (
        ("grader_exit_nonzero", "grader_exit != 0"),
        ("agent_exit_nonzero", "agent_exit != 0"),
        ("leaks_positive", "leaks > 0"),
        ("timeout", "timeout"),
        ("plugin_mode_mismatch", "plugin mode mismatch"),
        ("bench_hash_mismatch", "bench_hash mismatch"),
        ("dry_run", "dry-run"),
    ):
        if flags.get(key):
            parts.append(f"{label}: {flags[key]}")
    if flags.get("leaks_max"):
        parts.append(f"макс leaks: {flags['leaks_max']}")
    return "диагностика: " + ", ".join(parts) if parts else None


def judge_observation(task: str, name: str) -> dict[str, Any]:
    """Вердикт одного прогона; пустой summary заменяем числом, прогон не теряем."""
    verdict = read_json(RUNS / task / name / "verdict.json")
    if verdict is None:
        return {"summary": "нет verdict.json", "passed": None, "total": None, "score": None}

    raw = verdict.get("summary")
    summary = raw.strip() if isinstance(raw, str) else ""
    passed_value, total_value = verdict.get("passed"), verdict.get("total")
    passed = passed_value if isinstance(passed_value, int) and not isinstance(passed_value, bool) else None
    total = total_value if isinstance(total_value, int) and not isinstance(total_value, bool) else None
    score = verdict.get("score") if is_number(verdict.get("score")) else None
    if not summary:
        if score is not None:
            summary = f"score={score:g}"
        elif passed is not None and total is not None:
            summary = f"{passed}/{total} проверок"
        else:
            summary = "пустой summary"
    return {"summary": summary, "passed": passed, "total": total, "score": score}


def aggregate_arm(task: str, arm: str, entries: list[tuple[str, dict | None]],
                  expected_hashes: dict[str, Any] | None = None) -> dict[str, Any]:
    calls: list[float] = []
    aux_calls: list[float] = []
    costs: list[float] = []
    durations: list[float] = []
    scores: list[float] = []
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    design_count = 0
    valid_count = 0

    for name, meta in entries:
        if meta is None or meta.get("valid") is not True:
            continue
        # Прогон на другом стенде не попадает в медианы: его вердикт несравним с соседями.
        if _hash_problems(meta.get("bench_hashes"), expected_hashes):
            continue
        valid_count += 1

        usage = meta.get("usage_db")
        if isinstance(usage, dict):
            for key, bucket in (("api_calls", calls), ("api_calls_aux", aux_calls),
                                ("cost_usd", costs)):
                value = usage.get(key)
                if is_number(value):
                    bucket.append(float(value))
        duration = meta.get("duration_s")
        if is_number(duration):
            durations.append(float(duration))

        row = judge_observation(task, name)
        key = (row["summary"], row["passed"], row["total"])
        grouped = groups.setdefault(
            key,
            {
                "summary": row["summary"],
                "passed": row["passed"],
                "total": row["total"],
                "count": 0,
                "values": [],
            },
        )
        grouped["count"] += 1
        if row["score"] is not None:
            grouped["values"].append(float(row["score"]))
            scores.append(float(row["score"]))

        if has_design_md(meta.get("changed_files")):
            design_count += 1

    judge = []
    for grouped in groups.values():
        judge.append(
            {
                "summary": grouped["summary"],
                "passed": grouped["passed"],
                "total": grouped["total"],
                "count": grouped["count"],
                "score": numeric_stats(grouped["values"], 3),
            }
        )
    judge.sort(key=lambda row: (-row["count"], row["summary"], -int(row["total"] or 0)))

    return {
        "arm": arm,
        "valid_runs": valid_count,
        "judge": judge,
        "judge_score": numeric_stats(scores, 3),
        "api_calls": numeric_stats(calls),
        "api_calls_aux": numeric_stats(aux_calls),
        "cost_usd": numeric_stats(costs, 4),
        "duration_s": numeric_stats(durations),
        "design_md": {"count": design_count, "total": valid_count},
    }


def read_meta(task: str, name: str) -> dict | None:
    """meta.json из STATE_ROOT; при отсутствии — fallback в каталог прогона (docker host-режим)."""
    meta = read_json(STATE_ROOT / task / name / "meta.json")
    if meta is None:
        meta = read_json(RUNS / task / name / "meta.json")
    return meta


def aggregate_task(profile: str, task: str, arm: str | None = None) -> dict[str, Any]:
    expected_hashes = resolve_expected(profile, [task])["expected"].get(task)
    runs = find_runs(profile, task, arm)
    entries_by_arm: dict[str, list[tuple[str, dict | None]]] = {}
    for arm_name, names in runs.items():
        if arm is not None and arm_name != arm:
            continue
        entries_by_arm[arm_name] = []
        for name in names:
            meta = read_meta(task, name)
            entries_by_arm[arm_name].append((name, meta))

    arms = [aggregate_arm(task, name, entries_by_arm[name], expected_hashes)
            for name in ARMS if name in entries_by_arm]

    records: list[dict[str, Any]] = []
    invalid: Counter[str] = Counter()
    missing_meta: list[str] = []
    for arm_name, entries in entries_by_arm.items():
        for name, meta in entries:
            records.append(diagnostic_record(task, arm_name, name, meta, expected_hashes))
            if meta is None:
                missing_meta.append(name)
            elif meta.get("valid") is not True:
                invalid[invalid_label(meta)] += 1
            elif _hash_problems(meta.get("bench_hashes"), expected_hashes):
                drift = ", ".join(_hash_drift(meta.get("bench_hashes"), expected_hashes))
                invalid[f"bench_hash mismatch: {drift}"] += 1

    flags = diagnostic_flags(records)
    for row in arms:
        arm_records = [r for r in records if r["arm"] == row["arm"]]
        row["diagnostics"] = {"flags": diagnostic_flags(arm_records)}

    reasons = dict(sorted(invalid.items(), key=lambda row: (-row[1], row[0])))
    provisional = any(meta is not None and meta.get("provisional") is True
                      for _, entries in entries_by_arm.items() for _, meta in entries)
    return {
        "task": task,
        "provisional": provisional,
        "arms": arms,
        "runs": records,
        "diagnostics": {"flags": flags},
        "invalid": {"count": sum(invalid.values()), "reasons": reasons},
        "missing_meta": sorted(missing_meta),
    }


def fmt_judge(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return EMPTY
    parts = []
    for row in rows:
        label = row["summary"]
        if row["passed"] is not None and row["total"] is not None:
            label += f" ({row['passed']}/{row['total']})"
        score = fmt_stats(row["score"], 3)
        if score != EMPTY:
            label += f", score {score}"
        if row["count"] > 1:
            label += f" ×{row['count']}"
        parts.append(label)
    return "; ".join(parts)


def fmt_design(data: dict[str, int]) -> str:
    if not data["total"]:
        return EMPTY
    return f"{data['count']}/{data['total']}"


def render_markdown(profile: str, report: dict[str, Any]) -> str:
    lines = [f"# Агрегат прогонов: {profile}", ""]
    if report.get("provisional"):
        lines += [
            "> Предварительные результаты: модель временная. Финальная серия — на DeepSeek, "
            "смешивать результаты нельзя.",
            "",
        ]

    header = (
        "| плечо | валидных | судья (summary; passed/total; score медиана/размах) | "
        "вызовы медиана/размах | вызовы субагентов | цена медиана/размах | "
        "время медиана/размах | design.md |"
    )
    delimiter = "|---|---:|---|---|---|---|---|---|"
    for task in report["tasks"]:
        lines += [f"## {task['task']}", "", header, delimiter]
        for row in task["arms"]:
            lines.append(
                f"| {row['arm']} | {row['valid_runs']} | {fmt_judge(row['judge'])} | "
                f"{fmt_stats(row['api_calls'])} | {fmt_stats(row['api_calls_aux'])} | "
                f"{fmt_stats(row['cost_usd'], 4)} | {fmt_stats(row['duration_s'])} | "
                f"{fmt_design(row['design_md'])} |"
            )
        lines.append("")
        diagnostic_line = fmt_diagnostics(task["diagnostics"]["flags"])
        if diagnostic_line:
            lines.append(diagnostic_line)
        invalid = task["invalid"]
        reasons = ", ".join(f"{text}: {count}" for text, count in invalid["reasons"].items())
        lines.append(f"невалидные: {invalid['count']} ({reasons})" if reasons
                     else f"невалидные: {invalid['count']}")
        if task["missing_meta"]:
            lines.append("нет meta.json: " + ", ".join(task["missing_meta"]))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="deepseek",
                    help="профиль модели из имени каталога (по умолчанию deepseek)")
    ap.add_argument("--task", choices=TASKS, help="ограничиться одной задачей")
    ap.add_argument("--json", action="store_true", help="вывести те же данные в JSON")
    args = ap.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.profile):
        ap.error("некорректное имя профиля")

    tasks = [args.task] if args.task else list(TASKS)
    profile_data = read_json(PROFILES / f"{args.profile}.json") or {}
    reason = profile_data.get("reason")
    profile_provisional = isinstance(reason, str) and bool(reason.strip())
    report = {
        "profile": args.profile,
        "provisional": None,
        "note": None,
        "tasks": [aggregate_task(args.profile, task) for task in tasks],
    }
    provisional = profile_provisional or any(task["provisional"] for task in report["tasks"])
    report["provisional"] = provisional
    report["note"] = ("предварительные результаты: модель временная, серии нельзя смешивать"
                      if provisional else None)
    report["totals"] = {
        "invalid": sum(task["invalid"]["count"] for task in report["tasks"]),
        "missing_meta": sum(len(task["missing_meta"]) for task in report["tasks"]),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(render_markdown(args.profile, report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
