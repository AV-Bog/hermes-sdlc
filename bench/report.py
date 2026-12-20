#!/usr/bin/env python3
"""Одна markdown-сводка по прогонам: таблицы, полнота и ссылки на артефакты.

Собирает вывод `aggregate.py` и `validate_runs.py` и добавляет таблицу по каждому
прогону: валидность, оценка судьи, время, цена и упавшие проверки. Ничего не
меняет в самих прогонах, только читает файлы.

Пример:
    python3 bench/report.py --profile deepseek
    python3 bench/report.py --profile deepseek --task schedule-sync
    python3 bench/report.py --profile deepseek --out -   # в stdout
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
RUNS = Path(os.environ.get("BENCH_RUNS_DIR", str(BENCH / "runs")))
PROFILES = BENCH / "model-profiles"
TASKS = ("schedule-sync", "spbu-timetable-bot")
EMPTY = "—"


def load_validate() -> Any:
    """Загрузить `validate_runs.py` как модуль: оттуда берутся пути и разбор имён."""
    spec = importlib.util.spec_from_file_location("bench_validate_runs", BENCH / "validate_runs.py")
    if spec is None or spec.loader is None:
        raise SystemExit("не удалось загрузить bench/validate_runs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def tool_output(name: str, profile: str, task: str | None, expected_per_arm: int) -> str:
    """Вывод существующего инструмента; ненулевой код полноты - не ошибка отчёта."""
    cmd = [sys.executable, str(BENCH / name), "--profile", profile]
    if name == "validate_runs.py":
        cmd += ["--expected-per-arm", str(expected_per_arm)]
    if task:
        cmd += ["--task", task]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        return (f"`{name}` завершился с кодом {proc.returncode}.\n\n"
                f"```\n{proc.stderr[-1200:]}\n```")
    return proc.stdout


def without_title(text: str) -> str:
    """Убрать первый заголовок инструмента: в отчёте уже есть свой."""
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    return "\n".join(lines).strip()


def cell(value: Any) -> str:
    return str(value).replace("|", r"\|").replace("\n", " ").strip()


def money(value: Any) -> str:
    try:
        return f"${float(value):.4f}"
    except (TypeError, ValueError):
        return EMPTY


def seconds(value: Any) -> str:
    try:
        return f"{float(value):.1f} с"
    except (TypeError, ValueError):
        return EMPTY


def short(value: Any, limit: int = 90) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def run_records(profile: str, task: str, validate_module: Any,
                expected_hashes: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Прочитать meta и verdict каждого прогона; отсутствующие файлы не ломают отчёт."""
    records: list[dict[str, Any]] = []
    for entry in validate_module.find_runs(profile, task):
        meta_path = validate_module.STATE_ROOT / task / entry["run"] / "meta.json"
        if not meta_path.is_file():
            meta_path = entry["path"] / "meta.json"
        meta = read_json(meta_path) or {}
        verdict = read_json(entry["path"] / "verdict.json") or {}
        checks = verdict.get("checks")
        failed = [check for check in checks
                  if isinstance(check, dict) and not check.get("ok")] \
            if isinstance(checks, list) else []
        usage = meta.get("usage_db") if isinstance(meta.get("usage_db"), dict) else {}
        problems: list[str] = []
        if meta and expected_hashes is not None:
            problems = validate_module.bench_hash_problems(meta.get("bench_hashes"), expected_hashes)
        valid = meta.get("valid") if meta else None
        reason = meta.get("invalid_reason") if meta else None
        if problems and valid is True:
            valid = False
            reason = "; ".join(problems)
        records.append({
            "task": task,
            "run": entry["run"],
            "arm": entry["arm"],
            "repeat": entry["repeat"],
            "path": entry["path"],
            "meta": meta,
            "verdict": verdict,
            "failed": failed,
            "valid": valid,
            "reason": reason,
            "bench_hash_problems": problems,
            "cost": usage.get("cost_usd"),
            "duration": meta.get("duration_s"),
        })
    return records


def artifact_links(record: dict[str, Any], out_dir: Path) -> str:
    """Ссылки на verdict и transcript относительно каталога отчёта."""
    verdict = record["path"] / "verdict.json"
    transcript = record["path"] / "transcript.log"
    links = []
    for label, path in (("verdict", verdict), ("лог", transcript)):
        try:
            relative = os.path.relpath(path, out_dir)
        except ValueError:
            relative = str(path)
        links.append(f"[{label}]({relative})")
    return " · ".join(links)


def render(profile: str, task_filter: str | None, expected_per_arm: int,
           out_dir: Path) -> str:
    validate_module = load_validate()
    profile_data = read_json(PROFILES / f"{profile}.json") or {}
    model = (profile_data.get("model") or {}).get("default") or EMPTY
    reason = profile_data.get("reason")
    tasks = [task_filter] if task_filter else list(TASKS)

    lines = [
        f"# Результаты стенда: {profile}",
        "",
        f"- Модель: `{model}`",
        f"- Профиль: `{profile}`",
        f"- Сгенерировано: {time.strftime('%Y-%m-%dT%H:%M:%S')}",
        f"- Повторов на пару задача/плечо: {expected_per_arm}",
        f"- Задач: {len(tasks)}, плеч: 4",
        "",
    ]
    if isinstance(reason, str) and reason.strip():
        lines += [f"> Предварительные результаты: {reason.strip()}", ""]

    summary = without_title(tool_output("aggregate.py", profile, task_filter, expected_per_arm))
    validation = without_title(tool_output("validate_runs.py", profile, task_filter, expected_per_arm))
    lines += ["## Сводка по плечам", "", summary or "Данных нет.", ""]
    lines += ["## Полнота и валидность", "", validation or "Данных нет.", ""]

    all_records: list[dict[str, Any]] = []
    for task in tasks:
        expected_hashes = validate_module.resolve_expected(profile, [task])["expected"].get(task)
        records = run_records(profile, task, validate_module, expected_hashes)
        all_records.extend(records)
        lines += [f"## Прогоны: {task}", ""]
        if not records:
            lines += ["Прогонов пока нет.", ""]
            continue
        lines += [
            "| прогон | повтор | валиден | судья | score | время | цена | не прошли / причина |",
            "|---|---:|---|---|---:|---:|---:|---|",
        ]
        for record in sorted(records, key=lambda item: (item["arm"], item["repeat"])):
            valid = "да" if record["valid"] is True else (
                "нет" if record["valid"] is False else "?")
            if record["valid"] is not True and record["reason"]:
                note = short(record["reason"], 70)
            elif record["failed"]:
                note = ", ".join(str(check.get("name") or "?") for check in record["failed"])
            else:
                note = EMPTY
            verdict = record["verdict"]
            judge = verdict.get("summary") or EMPTY
            score = verdict.get("score")
            score_text = f"{float(score):.3f}" if isinstance(score, (int, float)) else EMPTY
            name = f"{record['run']} · {artifact_links(record, out_dir)}"
            lines.append(
                f"| {cell(name)} | {record['repeat']} | {valid} | {cell(judge)} | "
                f"{score_text} | {seconds(record['duration'])} | {money(record['cost'])} | "
                f"{cell(note)} |")
        lines.append("")

    failures = [record for record in all_records if record["failed"]]
    lines += ["## Неуспешные проверки", ""]
    if not failures:
        lines += ["Провалов нет или прогонов ещё нет.", ""]
    else:
        for record in sorted(failures, key=lambda item: (item["task"], item["arm"], item["repeat"])):
            for check in record["failed"]:
                lines.append(
                    f"- `{record['task']}/{record['run']}` · "
                    f"`{cell(check.get('name') or '?')}`: {cell(short(check.get('detail'), 240))}")
        lines.append("")

    lines += [
        "## Как читать",
        "",
        "- `валиден` — прогон с `meta.valid=true`, подтверждённым плечом и совпадающими хешами стенда "
        "по манифесту серии: агент и судья завершились на том же стенде, что и соседи.",
        "- `судья` — `passed/total` поведенческих проверок; `score` — их доля.",
        "- `время` и `цена` — из `meta.json`, цена по всей базе прогона, включая субагентов.",
        "- `meta.json` лежит в `~/.hermes/bench/<задача>/<прогон>/meta.json`; "
        "`verdict.json` и `transcript.log` — в `bench/runs/<задача>/<прогон>/`.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="deepseek",
                    help="профиль модели из bench/model-profiles/*.json (по умолчанию deepseek)")
    ap.add_argument("--task", choices=TASKS, help="ограничиться одной задачей")
    ap.add_argument("--expected-per-arm", type=int, default=10,
                    help="сколько прогонов ждать на пару задача/плечо (по умолчанию 10)")
    ap.add_argument("--out", type=Path, default=None,
                    help="файл отчёта; по умолчанию bench/runs/report-<profile>.md, "
                         "`-` печатает в stdout")
    args = ap.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.profile):
        ap.error("некорректное имя профиля")
    if args.expected_per_arm < 1:
        ap.error("--expected-per-arm должно быть положительным")

    out = args.out if args.out is not None else RUNS / f"report-{args.profile}.md"
    if out == Path("-"):
        sys.stdout.write(render(args.profile, args.task, args.expected_per_arm, Path.cwd()))
        return 0
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(args.profile, args.task, args.expected_per_arm, out.parent),
                   encoding="utf-8")
    print(f"отчёт: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
