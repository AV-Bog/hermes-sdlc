#!/usr/bin/env python3
"""Супервизор серии: поднимает остаток после обрыва, лимитов или перезагрузки.

Запускается по расписанию. Если драйвер `series.py` жив, ничего не делает. Иначе убирает
недоделанные прогоны (нет `meta.json`), невалидные и устаревшие по хешам стенда — с
ограничением числа попыток на ячейку, — затем запускает `series.py` в отдельной сессии и
пишет pid. Модель для этого не нужна: супервизор работает, даже когда кончились лимиты
у ассистента. Если стенд разошёлся с манифестом серии, супервизор ничего не удаляет и не
запускает: старую серию архивируют и начинают заново.

Отказ провайдера по балансу (`HTTP 402`) попыткой не считается: супервизор проверяет
`/user/balance` до любых удалений и, если баланса нет, держит все неполные ячейки — и
невалидные, и ещё не созданные, — не тратя попытки. Иначе за три цикла закончились бы
попытки, а пустая матрица не стартовала бы вовсе.

Дома уже зачтённых прогонов удаляются при каждом запуске (100–300 МБ на прогон), а
`meta.json`, `verdict.json` и `transcript.log` остаются — их хватает для отчёта.

Пример:
    python3 bench/resume.py
    python3 bench/resume.py --max-retries 5
    python3 bench/resume.py --report   # когда серия полная, собрать markdown
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BENCH = Path(__file__).resolve().parent
REPO = BENCH.parent
RUNS = Path(os.environ.get("BENCH_RUNS_DIR", str(BENCH / "runs")))
STATE_ROOT = Path(os.environ.get("BENCH_STATE_ROOT", str(Path.home() / ".hermes" / "bench")))
TASKS = ("schedule-sync", "spbu-timetable-bot")
ARMS = ("off", "skill", "advisory", "enforce")
REPEATS = range(1, 11)
PID = RUNS / "series-driver.pid"
LOG = RUNS / "series-driver.log"
RETRIES = RUNS / ".retries.json"
BALANCE_URL = "https://api.deepseek.com/user/balance"
MAIN_ENV = Path.home() / ".hermes" / ".env"

if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
from bench_hash import bench_hash_problems, resolve_expected  # noqa: E402


def _read_api_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    env_file = Path(os.environ.get("BENCH_ENV_FILE", str(MAIN_ENV)))
    try:
        text = env_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        if line.startswith("DEEPSEEK_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def billing_available() -> bool | None:
    """Есть ли баланс у провайдера: `False` - явный отказ, `None` - проверить не удалось.

    Ключ читается из env/секрета и в вывод не попадает. Если проверить нельзя
    (нет ключа, сеть), супервизор поступает по-старому: повторяет ячейку и тратит попытку.
    """
    key = _read_api_key()
    if not key:
        return None
    request = urllib.request.Request(BALANCE_URL, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            data = json.load(response)
    except Exception:  # noqa: BLE001 - сеть и разбор ответа не должны ронять супервизор
        return None
    if data.get("is_available") is True:
        return True
    if data.get("is_available") is False:
        return False
    return None


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def driver() -> int | None:
    """PID живого драйвера из pid-файла; старый номер мог достаться другому процессу."""
    try:
        pid = int(PID.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if not alive(pid):
        return None
    try:
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return pid
    return pid if "bench/series.py" in out else None


def series_running() -> bool:
    """Драйвер мог быть запущен без pid-файла: второй экземпляр не нужен."""
    try:
        return subprocess.run(["pgrep", "-f", "bench/series.py"],
                              capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def load_retries() -> dict[str, int]:
    try:
        data = json.loads(RETRIES.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def remove(task: str, name: str) -> None:
    for path in (RUNS / task / name, STATE_ROOT / task / name,
                 STATE_ROOT / "homes" / task / name):
        shutil.rmtree(path, ignore_errors=True)


def run_names(task: str) -> set[str]:
    names: set[str] = set()
    for base in (RUNS / task, STATE_ROOT / task, STATE_ROOT / "homes" / task):
        if base.is_dir():
            names |= {entry.name for entry in base.iterdir() if entry.is_dir()}
    return names


def planned_names(profile: str = "deepseek") -> list[str]:
    return [f"{task}/{profile}-{arm}-{repeat:02d}"
            for task in TASKS for arm in ARMS for repeat in REPEATS]


def cell_present(key: str) -> bool:
    task, name = key.split("/", 1)
    return any((base / task / name).exists()
               for base in (RUNS, STATE_ROOT, STATE_ROOT / "homes"))


def incomplete_cells(profile: str = "deepseek", expected: dict | None = None) -> list[str]:
    """Ячейки матрицы, которых нет или которые не зачтены на текущем стенде."""
    result: list[str] = []
    for key in planned_names(profile):
        task, name = key.split("/", 1)
        try:
            data = json.loads((STATE_ROOT / task / name / "meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            result.append(key)
            continue
        if data.get("valid") is not True:
            result.append(key)
        elif expected is not None and bench_hash_problems(data.get("bench_hashes"), expected.get(task)):
            result.append(key)
    return result


def provider_exhausted() -> bool:
    """В логах уже есть отказ по балансу: без подтверждения баланса повторять нельзя."""
    for task in TASKS:
        for name in run_names(task):
            try:
                text = (RUNS / task / name / "transcript.log").read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "Insufficient Balance" in text or "HTTP 402" in text:
                return True
    return False


def complete(profile: str = "deepseek", expected: dict | None = None) -> bool:
    """Все ячейки матрицы на месте, валидны и сделаны на этом стенде."""
    return not incomplete_cells(profile, expected)


def prune_homes(min_age_s: int = 300, dry_run: bool = False, expected: dict | None = None) -> list[str]:
    """Удалить дома уже зачтённых прогонов: `meta.json`, `verdict.json` и лог остаются.

    Дом занимает 100–300 МБ (проект агента и `state.db`), а для отчёта не нужен: утечки
    посчитаны в `meta.json` в конце прогона. Без уборки 80 прогонов не влезают на диск.
    Свежие дома не трогаем: прогон мог записать `meta.json`, но ещё гасить процессы.
    """
    removed: list[str] = []
    now = time.time()
    for task in TASKS:
        homes = STATE_ROOT / "homes" / task
        if not homes.is_dir():
            continue
        for home in homes.iterdir():
            try:
                meta = json.loads((STATE_ROOT / task / home.name / "meta.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if meta.get("valid") is not True:
                continue
            if expected is not None and bench_hash_problems(meta.get("bench_hashes"), expected.get(task)):
                continue
            try:
                if now - home.stat().st_mtime < min_age_s:
                    continue
            except OSError:
                continue
            if not dry_run:
                shutil.rmtree(home, ignore_errors=True)
            removed.append(f"{task}/{home.name}")
    return removed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="deepseek")
    ap.add_argument("--plugin", default="hermes-sdlc", choices=["hermes-sdlc", "hermes-sdlc-risk"],
                    help="плагин/скилл-пакет стенда (по умолчанию hermes-sdlc)")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--max-retries", type=int, default=3,
                    help="сколько раз повторять невалидную ячейку (по умолчанию 3)")
    ap.add_argument("--dry-run", action="store_true", help="только показать, что будет убрано")
    ap.add_argument("--no-prune", action="store_true", help="не удалять дома зачтённых прогонов")
    ap.add_argument("--report", action="store_true",
                    help="собрать markdown-сводку, когда серия станет полной")
    args = ap.parse_args(argv)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    if args.plugin == "hermes-sdlc":
        profile_path = BENCH / "model-profiles" / f"{args.profile}.json"
        try:
            pdata = json.loads(profile_path.read_text(encoding="utf-8"))
            if isinstance(pdata.get("plugin"), str) and pdata["plugin"]:
                args.plugin = pdata["plugin"]
        except Exception:
            pass

    resolved = resolve_expected(args.profile, list(TASKS))
    if resolved["manifest_error"]:
        print(stamp, resolved["manifest_error"])
        return 2
    if resolved["drift_tasks"]:
        print(stamp, "стенд изменился с начала серии: " + ", ".join(resolved["drift_tasks"]))
        print(stamp, "ничего не удаляю и не запускаю: заархивируйте старую серию "
                     "с манифестом и начните серию заново")
        return 2
    expected = resolved["expected"]

    if not args.no_prune:
        removed_homes = prune_homes(dry_run=args.dry_run, expected=expected)
        if removed_homes:
            print(stamp, f"убрано домов зачтённых прогонов: {len(removed_homes)}")

    if driver() or series_running():
        print(stamp, "серия идёт, ничего не делаю")
        return 0
    if complete(args.profile, expected):
        print(stamp, "серия полная, останавливаюсь")
        if args.report:
            subprocess.run([sys.executable, str(BENCH / "report.py"),
                            "--profile", args.profile], cwd=str(REPO))
        return 0

    balance = billing_available()
    unknown_but_exhausted = balance is None and provider_exhausted()
    if balance is False or unknown_but_exhausted:
        waiting = incomplete_cells(args.profile, expected)
        reason = "баланс провайдера исчерпан" if balance is False \
            else "баланс не подтверждён, в логах HTTP 402"
        print(stamp, f"{reason}: {len(waiting)} ячеек ждут пополнения, "
                     f"попытки не тратятся")
        return 0

    retries = load_retries()
    removed: list[str] = []
    own_run = re.compile(rf"^{re.escape(args.profile)}-(?:{'|'.join(ARMS)})-\d+$")
    for task in TASKS:
        for name in sorted(run_names(task)):
            if not own_run.match(name):
                continue
            meta = STATE_ROOT / task / name / "meta.json"
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                state = "partial"
            else:
                if data.get("valid") is not True:
                    state = "invalid"
                elif bench_hash_problems(data.get("bench_hashes"), expected.get(task)):
                    state = "stale"
                else:
                    state = "valid"
            if state == "valid":
                continue
            key = f"{task}/{name}"
            used = retries.get(key, 0)
            if used >= args.max_retries:
                continue
            retries[key] = used + 1
            if not args.dry_run:
                remove(task, name)
            removed.append(f"{key} ({state}, попытка {used + 2})")

    if args.dry_run:
        for item in removed:
            print(stamp, "будет убрано", item)
        print(stamp, "dry-run, драйвер не запускаю")
        return 0
    RUNS.mkdir(parents=True, exist_ok=True)
    RETRIES.write_text(json.dumps(retries, ensure_ascii=False, indent=2), encoding="utf-8")
    for item in removed:
        print(stamp, "убрано", item)
    absent = [key for key in planned_names(args.profile) if not cell_present(key)]
    if not removed and not absent:
        print(stamp, "нечего запускать")
        return 0

    with LOG.open("a", encoding="utf-8") as log:
        log.write(f"\n=== {stamp} supervisor start ===\n")
        log.flush()
        proc = subprocess.Popen(
            [sys.executable, "-u", str(BENCH / "series.py"),
             "--profile", args.profile, "--plugin", args.plugin, "--jobs", str(args.jobs)],
            cwd=str(REPO), stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    PID.write_text(str(proc.pid), encoding="utf-8")
    print(stamp, f"запущен драйвер {proc.pid}, убрано {len(removed)}, "
                 f"пустых ячеек {len(absent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
