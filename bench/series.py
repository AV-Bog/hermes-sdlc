#!/usr/bin/env python3
"""Серия прогонов матрицы: задачи × плечи × повторы, с ограничением параллелизма.

Запускает `run.py` для каждой недостающей ячейки и складывает логи в
`bench/runs/series/`. Переиспользуется только прогон с `valid=true` и
хешами стенда, совпадающими с манифестом серии (`bench/bench_hash.py`).
Невалидный, недоделанный или сделанный на другом стенде каталог серию
прерывает (`resume.py` уберёт его с учётом попыток), а не пропускается молча:
иначе серия собиралась «полной» с дырами и чужими вердиктами.

Пример:
    python3 bench/series.py --profile deepseek --jobs 4
    python3 bench/series.py --profile deepseek --tasks schedule-sync --repeats 1-2 --dry-run
"""

from __future__ import annotations

import argparse
import os
import json
import random
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BENCH = Path(__file__).resolve().parent
REPO = BENCH.parent
RUNS = Path(os.environ.get("BENCH_RUNS_DIR", str(BENCH / "runs")))
STATE_ROOT = Path(os.environ.get("BENCH_STATE_ROOT", str(Path.home() / ".hermes" / "bench")))
TASKS = ("schedule-sync", "spbu-timetable-bot")
PROFILES = BENCH / "model-profiles"
ARMS = ("off", "skill", "advisory", "enforce")
PRINT_LOCK = threading.Lock()


def load_fixed_env() -> None:
    """Подхватить зафиксированную среду образа из bench/docker/image-digest.

    Файл не называется .env: он не секрет, а фиксированный digest образа. Compose
    читает его через --env-file, а хостовые `series.py`/`resume.py` — напрямую,
    чтобы видеть тот же BENCH_IMAGE_DIGEST при создании манифеста серии.
    """
    env_file = BENCH / "docker" / "image-digest"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key == "BENCH_IMAGE_DIGEST" and not os.environ.get(key):
            os.environ[key] = value.strip().strip("\"'")


if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
from bench_hash import (  # noqa: E402
    bench_hash_problems,
    resolve_expected,
    write_manifest,
)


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


def classify_run(task: str, run_name: str, expected: dict | None) -> tuple[str, str]:
    """Статус ячейки: `missing`, `reusable` или причина, почему переиспользовать нельзя."""
    meta_path = STATE_ROOT / task / run_name / "meta.json"
    run_dir = RUNS / task / run_name
    home = STATE_ROOT / "homes" / task / run_name
    if not (run_dir.exists() or meta_path.parent.exists() or home.exists()):
        return "missing", ""
    # В docker-режиме state/meta живут в volume, а run_dir примонтирован на хост:
    # run.py дублирует meta.json в run_dir для host-оркестрации.
    if not meta_path.is_file():
        fallback = run_dir / "meta.json"
        if fallback.is_file():
            meta_path = fallback
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "no-meta", "каталог есть, meta.json нет или не читается (прогон идёт или недоделан)"
    if meta.get("valid") is not True:
        reason = meta.get("invalid_reason") or f"valid={meta.get('valid')!r}"
        return "invalid", str(reason)
    problems = bench_hash_problems(meta.get("bench_hashes"), expected)
    if problems:
        return "stale", "; ".join(problems)
    return "reusable", ""


def existing(task: str, run_name: str, expected: dict | None = None) -> tuple[bool, bool | None]:
    """Совместимый вид прежнего `existing()`: есть ли прогон и валиден ли по хешам стенда."""
    status, _reason = classify_run(task, run_name, expected)
    if status == "missing":
        return False, None
    return True, status == "reusable"


def launch(task: str, arm: str, repeat: int, profile: str, timeout: int,
           isolation: str = "auto", agent_user: str = "", grader_app_user: str = "",
           grader_app_group: str = "", grader_user: str = "",
           docker_compose: str = "", plugin: str = "hermes-sdlc") -> tuple[str, int]:
    run_name = f"{profile}-{arm}-{repeat:02d}"
    log_dir = RUNS / "series"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{task}-{run_name}.log"
    run_py = str(BENCH / "run.py")
    py = sys.executable
    if docker_compose:
        run_py = "bench/run.py"
        py = "python3"
        if isolation == "auto":
            isolation = "container"
        if not agent_user:
            agent_user = "agent"
        if not grader_app_user:
            grader_app_user = "app"
        # grader запускается root'ом: он должен делать setpriv для app_user.
        # (запуск grader'а как non-root ломает drop to app_user: setresuid EPERM).
    run_cmd = [py, run_py, "--task", task, "--arm", arm,
               "--n", str(repeat), "--profile", profile, "--timeout", str(timeout),
               "--plugin", plugin]
    if isolation and isolation != "auto":
        run_cmd += ["--isolation", isolation]
    if agent_user:
        run_cmd += ["--agent-user", agent_user]
    if grader_app_user:
        run_cmd += ["--grader-app-user", grader_app_user]
    if grader_app_group:
        run_cmd += ["--grader-app-group", grader_app_group]
    if grader_user:
        run_cmd += ["--grader-user", grader_user]
    if docker_compose:
        cmd = ["docker", "compose", "-f", docker_compose, "run", "--rm", "--no-deps",
               "runner"] + run_cmd
    else:
        cmd = run_cmd
    with log_path.open("w", encoding="utf-8") as log:
        log.write("$ " + " ".join(cmd) + "\n\n")
        log.flush()
        proc = subprocess.run(cmd, cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT)
    return f"{task}/{run_name}", proc.returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="deepseek")
    ap.add_argument("--plugin", default="hermes-sdlc", choices=["hermes-sdlc", "hermes-sdlc-risk"],
                    help="плагин/скилл-пакет стенда (по умолчанию hermes-sdlc)")
    ap.add_argument("--tasks", default=",".join(TASKS), help="через запятую")
    ap.add_argument("--arms", default=",".join(ARMS), help="через запятую")
    ap.add_argument("--repeats", type=repeats, default=repeats("1-10"))
    ap.add_argument("--jobs", type=int, default=4, help="сколько прогонов одновременно")
    ap.add_argument("--seed", type=int, default=0,
                    help="сид перемешивания ячеек (по умолчанию 0, воспроизводимо)")
    ap.add_argument("--timeout", type=int, default=1800, help="предел на прогон агента, с")
    ap.add_argument("--isolation", choices=["auto", "sandbox-exec", "container", "none"], default="auto")
    ap.add_argument("--agent-user", default="")
    ap.add_argument("--grader-app-user", default="")
    ap.add_argument("--grader-app-group", default="")
    ap.add_argument("--grader-user", default="")
    ap.add_argument("--docker-compose", default="", help="путь к compose.yaml: один прогон = один docker compose run с хоста")
    ap.add_argument("--dry-run", action="store_true", help="только показать план")
    args = ap.parse_args(argv)
    # image-digest фиксирует digest образа для container-серий; для host/sandbox
    # прогонов он не должен попадать в expected-хеши и делать старые валидные
    # прогоны "stale" по image_digest.
    if args.docker_compose or args.isolation == "container":
        load_fixed_env()

    tasks = [task for task in args.tasks.split(",") if task]
    arms = [arm for arm in args.arms.split(",") if arm]
    unknown = set(tasks) - set(TASKS) | set(arms) - set(ARMS)
    if unknown:
        ap.error(f"неизвестные задачи или плечи: {sorted(unknown)}")
    if args.jobs < 1:
        ap.error("--jobs должно быть положительным")
    if args.plugin == "hermes-sdlc":
        profile_path = PROFILES / f"{args.profile}.json"
        try:
            pdata = json.loads(profile_path.read_text(encoding="utf-8"))
            if isinstance(pdata.get("plugin"), str) and pdata["plugin"]:
                args.plugin = pdata["plugin"]
        except Exception:
            pass

    manifest_isolation = "container" if args.docker_compose else (args.isolation if args.isolation != "auto" else None)
    if manifest_isolation:
        os.environ.setdefault("BENCH_ISOLATION", manifest_isolation)
    if args.docker_compose:
        # Образ сам несёт HERMES_REF (Dockerfile ENV), но манифест пишется на хосте:
        # подхватываем ref из Dockerfile, чтобы манифест фиксировал ту же среду.
        if not os.environ.get("BENCH_HERMES_REF") and not os.environ.get("HERMES_REF"):
            dockerfile = BENCH / "docker" / "Dockerfile"
            try:
                for line in dockerfile.read_text(encoding="utf-8").splitlines():
                    if line.startswith("ARG HERMES_REF="):
                        os.environ.setdefault("BENCH_HERMES_REF", line.split("=", 1)[1].strip())
                        break
            except OSError:
                pass
    resolved = resolve_expected(args.profile, tasks, isolation=manifest_isolation)
    if resolved["manifest_error"]:
        print(resolved["manifest_error"])
        return 2
    if resolved["drift_tasks"]:
        print("стенд изменился с начала серии: " + ", ".join(resolved["drift_tasks"]))
        print("серия прервана: манифест и прогоны старой серии нельзя смешивать "
              "с новым стендом; заархивируйте их и начните серию заново")
        return 2
    expected = resolved["expected"]

    planned = [(task, arm, repeat) for task in tasks for arm in arms for repeat in args.repeats]
    missing: list[tuple[str, str, int]] = []
    blocked: list[tuple[str, str, str]] = []
    skipped = 0
    for task, arm, repeat in planned:
        run_name = f"{args.profile}-{arm}-{repeat:02d}"
        status, reason = classify_run(task, run_name, expected.get(task))
        if status == "reusable":
            skipped += 1
            print(f"пропуск {task}/{run_name}: уже есть, валиден")
        elif status == "missing":
            missing.append((task, arm, repeat))
        else:
            blocked.append((f"{task}/{run_name}", status, reason))
            print(f"блок {task}/{run_name}: уже есть, переиспользовать нельзя ({reason})")

    print(f"план: {len(planned)}, пропущено: {skipped}, "
          f"запустить: {0 if blocked else len(missing)}"
          + (f", заблокировано: {len(blocked)}" if blocked else ""))
    if blocked:
        print("серия прервана: блокированные ячейки уберите resume.py или вручную "
              "(невалидные — с учётом попыток, устаревшие по стенду — переименовав в архив)")
        return 1

    order = list(missing)
    if order:
        random.Random(args.seed).shuffle(order)
        print("порядок запуска (seed=%d): %s" % (
            args.seed,
            ", ".join(f"{task}/{args.profile}-{arm}-{repeat:02d}"
                      for task, arm, repeat in order)))
    if args.dry_run or not missing:
        if args.dry_run and resolved["manifest"] is None and missing:
            print("dry-run: манифест серии будет создан при первом настоящем запуске")
        return 0

    if resolved["manifest"] is None:
        manifest = write_manifest(args.profile, isolation=manifest_isolation)
        print(f"манифест серии: {manifest}")

    failed: list[str] = []
    total = len(missing)
    done = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(launch, task, arm, repeat, args.profile, args.timeout,
                               args.isolation, args.agent_user, args.grader_app_user,
                               args.grader_app_group, args.grader_user, args.docker_compose,
                               args.plugin):
                   (task, arm, repeat) for task, arm, repeat in order}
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
