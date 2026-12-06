#!/usr/bin/env python3
"""Серия прогонов матрицы: задачи × плечи × повторы, с ограничением параллелизма.

Запускает `run.py` для каждой недостающей ячейки и складывает логи в
`bench/runs/series/`. Уже существующие каталоги прогонов не трогает: серию можно
прервать и продолжить, а неудачные прогоны удалить вручную и повторить.

Пример:
    python3 bench/series.py --profile deepseek --jobs 4
    python3 bench/series.py --profile deepseek --tasks schedule-sync --repeats 1-2 --dry-run
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BENCH = Path(__file__).resolve().parent
REPO = BENCH.parent
RUNS = BENCH / "runs"
STATE_ROOT = Path.home() / ".hermes" / "bench"
TASKS = ("schedule-sync", "spbu-timetable-bot")
ARMS = ("off", "skill", "advisory", "enforce")
PRINT_LOCK = threading.Lock()


def repeats(value: str) -> list[int]:
    """`1-10` или `1,3,5` -> список повторов."""
    result: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            result.extend(range(int(start), int(end) + 1))
        else:
            result.append(int(part))
    if not result or any(not 1 <= n <= 10 for n in result):
        raise argparse.ArgumentTypeError("повторы должны быть в диапазоне 1..10")
    return sorted(set(result))


def existing(task: str, run_name: str) -> tuple[bool, bool | None]:
    """Есть ли прогон и валиден ли он; `None` - каталог есть, а meta.json ещё нет."""
    meta_path = STATE_ROOT / task / run_name / "meta.json"
    run_dir = RUNS / task / run_name
    if not (run_dir.exists() or meta_path.parent.exists()
            or (STATE_ROOT / "homes" / task / run_name).exists()):
        return False, None
    try:
        return True, json.loads(meta_path.read_text(encoding="utf-8")).get("valid")
    except (OSError, json.JSONDecodeError):
        return True, None


def launch(task: str, arm: str, repeat: int, profile: str, timeout: int) -> tuple[str, int]:
    run_name = f"{profile}-{arm}-{repeat:02d}"
    log_dir = RUNS / "series"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{task}-{run_name}.log"
    cmd = [sys.executable, str(BENCH / "run.py"), "--task", task, "--arm", arm,
           "--n", str(repeat), "--profile", profile, "--timeout", str(timeout)]
    with log_path.open("w", encoding="utf-8") as log:
        log.write("$ " + " ".join(cmd) + "\n\n")
        log.flush()
        proc = subprocess.run(cmd, cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT)
    return f"{task}/{run_name}", proc.returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="deepseek")
    ap.add_argument("--tasks", default=",".join(TASKS), help="через запятую")
    ap.add_argument("--arms", default=",".join(ARMS), help="через запятую")
    ap.add_argument("--repeats", type=repeats, default=repeats("1-10"))
    ap.add_argument("--jobs", type=int, default=4, help="сколько прогонов одновременно")
    ap.add_argument("--timeout", type=int, default=3600, help="предел на прогон агента, с")
    ap.add_argument("--dry-run", action="store_true", help="только показать план")
    args = ap.parse_args(argv)

    tasks = [task for task in args.tasks.split(",") if task]
    arms = [arm for arm in args.arms.split(",") if arm]
    unknown = set(tasks) - set(TASKS) | set(arms) - set(ARMS)
    if unknown:
        ap.error(f"неизвестные задачи или плечи: {sorted(unknown)}")
    if args.jobs < 1:
        ap.error("--jobs должно быть положительным")

    planned = [(task, arm, repeat) for task in tasks for arm in arms for repeat in args.repeats]
    missing: list[tuple[str, str, int]] = []
    skipped = 0
    for task, arm, repeat in planned:
        run_name = f"{args.profile}-{arm}-{repeat:02d}"
        present, valid = existing(task, run_name)
        if present:
            skipped += 1
            state = "валиден" if valid else ("невалиден" if valid is False else "без meta")
            print(f"пропуск {task}/{run_name}: уже есть, {state}")
        else:
            missing.append((task, arm, repeat))

    print(f"план: {len(planned)}, пропущено: {skipped}, запустить: {len(missing)}")
    if args.dry_run or not missing:
        return 0

    failed: list[str] = []
    total = len(missing)
    done = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(launch, task, arm, repeat, args.profile, args.timeout):
                   (task, arm, repeat) for task, arm, repeat in missing}
        for future in as_completed(futures):
            task, arm, repeat = futures[future]
            done += 1
            try:
                label, code = future.result()
            except Exception as exc:  # noqa: BLE001 - один сбой не должен отменять серию
                label, code = f"{task}/{args.profile}-{arm}-{repeat:02d}", repr(exc)
            with PRINT_LOCK:
                print(f"[{done}/{total}] {label}: {code}")
            if not isinstance(code, int) or code not in (0, 1):
                failed.append(label)
    if failed:
        print("не запустились: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
