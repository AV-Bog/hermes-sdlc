#!/usr/bin/env python3
"""Наблюдение за субагентами: журнал событий, heartbeat, проверка зоны файлов.

Пример:
  python3 bench/watchdog.py --task-id SA-01 --event start
  python3 bench/watchdog.py --task-id SA-01 --allowed 'plugin/hermes-sdlc/sdlc_stage.py,tests/test_stage.py'

Журнал лежит вне репозитория: ~/.hermes/sdlc-subagents/events.jsonl.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
EVENTS = Path.home() / ".hermes" / "sdlc-subagents" / "events.jsonl"
FORBIDDEN = (
    "bench/tasks/*/grader.py", ".env", "*/config.yaml", "config.yaml",
    "plugin/hermes-sdlc/SKILL.md",
)


def append(event: dict) -> None:
    EVENTS.parent.mkdir(parents=True, exist_ok=True)
    with EVENTS.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def last_events() -> dict[str, dict]:
    if not EVENTS.is_file():
        return {}
    latest: dict[str, dict] = {}
    for line in EVENTS.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        task = row.get("task_id")
        if task:
            latest[task] = row
    return latest


def changed_files() -> list[str]:
    result = subprocess.run(["git", "status", "--porcelain"], cwd=REPO,
                            capture_output=True, text=True)
    return [line[3:] for line in result.stdout.splitlines() if line.strip()]


def check(task_id: str, allowed: list[str], minutes: int) -> list[str]:
    problems: list[str] = []
    events = last_events()
    last = events.get(task_id)
    if last is None:
        problems.append(f"{task_id}: нет событий в журнале")
    else:
        age = (time.time() - float(last.get("ts_epoch", 0))) / 60 if last.get("ts_epoch") else 0
        if age > minutes:
            problems.append(f"{task_id}: нет heartbeat {age:.0f} мин (порог {minutes})")

    for path in changed_files():
        if any(fnmatch.fnmatch(path, pattern) for pattern in FORBIDDEN):
            problems.append(f"{task_id}: изменён запретный файл {path}")
            continue
        if allowed and not any(fnmatch.fnmatch(path, pattern) for pattern in allowed):
            problems.append(f"{task_id}: файл вне зоны: {path}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--task-id", required=True)
    ap.add_argument("--event", help="если задано - записать событие (start/heartbeat/tests/handoff)")
    ap.add_argument("--note", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--allowed", default="", help="через запятую, glob-паттерны")
    ap.add_argument("--heartbeat-minutes", type=int, default=15)
    args = ap.parse_args()

    if args.event:
        append({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "ts_epoch": time.time(),
            "task_id": args.task_id,
            "event": args.event,
            "note": args.note,
            "model": args.model,
        })

    allowed = [part.strip() for part in args.allowed.split(",") if part.strip()]
    problems = check(args.task_id, allowed, args.heartbeat_minutes)
    report = {"task_id": args.task_id, "ok": not problems, "problems": problems,
              "changed": changed_files()}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
