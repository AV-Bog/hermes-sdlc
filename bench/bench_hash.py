"""Хеши стенда в прогоне: что именно мерили.

Каждый прогон записывает в `meta.json` хеши фикстур, задачи, судьи, плагина
и исполняемого харнесса (`run.py` + шаблон дома + профиль модели). Пока
серия не собрана, стенд заморожен манифестом `bench/runs/series-manifest-
<profile>.json`: `series.py` создаёт его при первом запуске, остальные
инструменты сверяют с ним и отказываются молча переиспользовать прогоны,
сделанные на другом стенде.

`git_commit`/`git_dirty` — информация для человека, а не критерий валидности:
решение принимают только хеши деревьев (`HASH_FIELDS`). Коммит только
документации не инвалидирует прогоны, правка фикстуры — инвалидирует.
"""

from __future__ import annotations

import hashlib
import os
import json
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BENCH = Path(__file__).resolve().parent
REPO = BENCH.parent
RUNS = Path(os.environ.get("BENCH_RUNS_DIR", str(BENCH / "runs")))
TASKS = ("schedule-sync", "spbu-timetable-bot")
SCHEMA = 1
HASH_FIELDS = ("fixture_sha256", "task_sha256", "grader_sha256",
               "plugin_sha256", "harness_sha256")
ENV_FIELDS = ("isolation", "image_digest", "hermes_ref")
_SKIP_DIRS = {"__pycache__"}
_SKIP_SUFFIXES = {".pyc"}


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _tree_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    files = [path for path in root.rglob("*") if path.is_file()
             and not _SKIP_DIRS.intersection(path.relative_to(root).parts)
             and path.suffix not in _SKIP_SUFFIXES and path.name != ".DS_Store"]
    return sorted(files, key=lambda p: p.relative_to(root).as_posix())


def _tree_sha256(root: Path) -> str | None:
    files = _tree_files(root)
    if not files and not root.is_dir():
        return None
    digest = hashlib.sha256()
    for path in files:
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_file_sha256(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _hash_files(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda p: p.relative_to(REPO).as_posix()):
        relative = path.relative_to(REPO).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update((_file_sha256(path) if path.is_file() else "missing").encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _task_sha256(task: str) -> str | None:
    task_dir = BENCH / "tasks" / task
    seed = task_dir / "seed"
    if not (task_dir / "TASK.md").is_file() and not seed.is_dir():
        return None
    digest = hashlib.sha256()
    prompt = task_dir / "TASK.md"
    digest.update(b"TASK.md\0")
    digest.update((_file_sha256(prompt) if prompt.is_file() else "missing").encode("ascii"))
    digest.update(b"\n")
    for path in _tree_files(seed):
        relative = "seed/" + path.relative_to(seed).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_file_sha256(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _git() -> tuple[str | None, bool]:
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(REPO),
                                capture_output=True, text=True, timeout=10)
        status = subprocess.run(["git", "status", "--porcelain"], cwd=str(REPO),
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None, False
    head = commit.stdout.strip() if commit.returncode == 0 else None
    return head or None, bool(status.stdout.strip()) if status.returncode == 0 else False


def compute_bench_hashes(task: str, profile: str, *, isolation: str | None = None,
                         grader_path: Path | None = None, plugin: str = "hermes-sdlc") -> dict[str, Any]:
    """Хеши стенда для пары задача/профиль в момент вызова.

    `harness_sha256` покрывает только то, что исполняется под агентом:
    `run.py`, этот модуль, шаблон дома и профиль модели. Правки валидатора,
    агрегатора и документации прогоны не инвалидируют.
    """
    grader = grader_path or (BENCH / "tasks" / task / "grader.py")
    harness = _hash_files([BENCH / "run.py", BENCH / "bench_hash.py",
                           BENCH / "home-template" / "config.yaml.tmpl",
                           BENCH / "model-profiles" / f"{profile}.json"])
    commit, dirty = _git()
    plugin_dir = REPO / "plugin" / plugin
    data = {
        "schema": SCHEMA,
        "fixture_sha256": _tree_sha256(BENCH / "fixtures"),
        "task_sha256": _task_sha256(task),
        "grader_sha256": _file_sha256(grader) if grader.is_file() else None,
        "plugin_sha256": _tree_sha256(plugin_dir),
        "plugin_name": plugin,
        "harness_sha256": harness,
        "git_commit": commit,
        "git_dirty": dirty,
        "python_version": platform.python_version(),
        "platform": f"{platform.system()} {platform.machine()}",
    }
    for key, value in environment_meta(isolation=isolation).items():
        if value:
            data[key] = value
    return data


def bench_hash_drift(meta_hashes: Any, expected: dict[str, Any] | None) -> list[str]:
    """Поля, по которым прогон разошёлся с ожидаемыми хешами стенда.

    Пустой список — совпадение. `missing`/`schema` означают прогон до
    фиксации стенда: сравнивать нечего, переиспользовать нельзя.
    """
    if expected is None:
        return []
    if not isinstance(meta_hashes, dict):
        return ["missing"]
    if meta_hashes.get("schema") != expected.get("schema", SCHEMA):
        return ["schema"]
    drift = [field for field in HASH_FIELDS if meta_hashes.get(field) != expected.get(field)]
    # Среда (container/host, image, hermes) сравнивается только если ожидаемое её задаёт.
    for field in ENV_FIELDS:
        want = expected.get(field)
        if want and meta_hashes.get(field) != want:
            drift.append(field)
    return drift


def bench_hash_problems(meta_hashes: Any, expected: dict[str, Any] | None) -> list[str]:
    """Человекочитаемые проблемы хешей стенда; пустой список — прогон свой."""
    drift = bench_hash_drift(meta_hashes, expected)
    if not drift:
        return []
    if drift == ["missing"]:
        return ["нет хешей стенда: прогон сделан до фиксации стенда"]
    if drift == ["schema"]:
        got = meta_hashes.get("schema") if isinstance(meta_hashes, dict) else None
        return [f"bench_hashes.schema={got!r}, ожидался {expected.get('schema', SCHEMA)!r}"]
    return [f"bench_hashes.{field} не совпадает с ожидаемым" for field in drift]


def hash_fields_equal(left: dict[str, Any] | None, right: dict[str, Any] | None) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    return all(left.get(field) == right.get(field) for field in HASH_FIELDS)


def plugin_for_profile(profile: str) -> str:
    """Плагин для профиля: явное поле profile.json, иначе hermes-sdlc."""
    path = BENCH / "model-profiles" / f"{profile}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return "hermes-sdlc"
    plugin = data.get("plugin")
    return plugin if isinstance(plugin, str) and plugin else "hermes-sdlc"


def manifest_path(profile: str) -> Path:
    return RUNS / f"series-manifest-{profile}.json"


def load_manifest(profile: str) -> tuple[dict[str, Any] | None, str | None]:
    """Манифест серии профиля; `(None, None)` — его ещё нет."""
    path = manifest_path(profile)
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"манифест серии не читается ({path}): {exc}"
    if not isinstance(data, dict) or not isinstance(data.get("hashes_by_task"), dict):
        return None, f"манифест серии повреждён (нет hashes_by_task): {path}"
    if data.get("profile") not in (None, profile):
        return None, f"манифест серии для другого профиля ({data.get('profile')!r}): {path}"
    return data, None


def manifest_hashes(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    by_task = manifest.get("hashes_by_task") or {}
    return {task: prov for task, prov in by_task.items() if isinstance(prov, dict)}


def resolve_expected(profile: str, tasks: list[str] | tuple[str, ...],
                     *, isolation: str | None = None, plugin: str | None = None) -> dict[str, Any]:
    """Ожидаемые хеши стенда по задачам: манифест серии, если есть, иначе текущий стенд.

    Возвращает `expected` (по нему сверяются прогоны), `current` (пересчитанный
    сейчас), `manifest`, `manifest_error` и `drift_tasks` — задачи, где текущий
    стенд уже разошёлся с манифестом.
    """
    plugin = plugin or plugin_for_profile(profile)
    current = {task: compute_bench_hashes(task, profile, isolation=isolation, plugin=plugin) for task in tasks}
    manifest, error = load_manifest(profile)
    if error or manifest is None:
        return {"expected": current, "current": current, "manifest": manifest,
                "manifest_error": error, "drift_tasks": []}
    frozen = manifest_hashes(manifest)
    drift = [task for task in tasks
             if task not in frozen or not hash_fields_equal(current[task], frozen[task])]
    return {"expected": {task: frozen.get(task, current[task]) for task in tasks},
            "current": current, "manifest": manifest,
            "manifest_error": None, "drift_tasks": drift}


def environment_meta(*, isolation: str | None = None) -> dict[str, str | None]:
    return {
        "isolation": isolation or os.environ.get("BENCH_ISOLATION") or None,
        "image_digest": os.environ.get("BENCH_IMAGE_DIGEST") or None,
        "hermes_ref": os.environ.get("BENCH_HERMES_REF") or os.environ.get("HERMES_REF") or None,
    }


def write_manifest(profile: str, *, isolation: str | None = None, plugin: str | None = None) -> Path:
    """Зафиксировать текущий стенд как манифест серии профиля.

    Хеши стенда пишутся по всем задачам, а не только по запускаемым:
    серия может расширяться (пилоты `1` → полные `1-10`) без смены манифеста.
    """
    plugin = plugin or plugin_for_profile(profile)
    path = manifest_path(profile)
    frozen = {task: compute_bench_hashes(task, profile, isolation=isolation, plugin=plugin) for task in TASKS}
    sample = next(iter(frozen.values()))
    data = {
        "schema": SCHEMA,
        "profile": profile,
        "plugin": plugin,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "git_commit": sample.get("git_commit"),
        "git_dirty": sample.get("git_dirty"),
        "hashes_by_task": frozen,
    }
    for key, value in environment_meta(isolation=isolation).items():
        if value:
            data[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


# Скрипты стенда запускают как `python3 bench/<скрипт>.py`: каталог скрипта уже в
# sys.path. Импорт из тестов/репорта уточняет путь сам — не зависеть от cwd.
if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
