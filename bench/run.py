#!/usr/bin/env python3
"""Один прогон стенда: дом агента, песочница, запуск, вердикт.

Как запускать, что лежит в каталоге прогона и как устроена изоляция - в `bench/README.md` и `docs/isolation.md`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

BENCH = Path(__file__).resolve().parent
REPO = BENCH.parent
RUNS = Path(os.environ.get("BENCH_RUNS_DIR", str(BENCH / "runs")))
FIXTURES = BENCH / "fixtures"
STATE_ROOT = Path(os.environ.get("BENCH_STATE_ROOT", str(Path.home() / ".hermes" / "bench")))
MAIN_PROFILE_HOME = Path(os.environ.get("HERMES_HOME_REAL", str(Path.home() / ".hermes")))
PROFILES = BENCH / "model-profiles"
ARMS = ("off", "skill", "advisory", "enforce")
SERIES_REPEATS = 10

if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))
from bench_hash import compute_bench_hashes, bench_hash_drift  # noqa: E402

PLUGIN_SPECS = {
    "hermes-sdlc": {
        "name": "hermes-sdlc",
        "dir": REPO / "plugin" / "hermes-sdlc",
        "skill_src": REPO / "plugin" / "hermes-sdlc" / "SKILL.md",
        "skill_name": "sdlc-stages",
        "marker_dir": ".sdlc-service",
        "marker_file": "sdlc-loaded.json",
        "config_entry": "hermes-sdlc",
        "state_dir": ".sdlc",
    },
    "hermes-sdlc-risk": {
        "name": "hermes-sdlc-risk",
        "dir": REPO / "plugin" / "hermes-sdlc-risk",
        "skill_src": REPO / "plugin" / "hermes-sdlc-risk" / "SKILL.md",
        "skill_name": "sdlc-risk",
        "marker_dir": ".sdlc-risk-service",
        "marker_file": "sdlc-risk-loaded.json",
        "config_entry": "hermes-sdlc-risk",
        "state_dir": ".sdlc-risk",
    },
}
DEFAULT_PLUGIN = "hermes-sdlc"

# Скил - единственный источник текста напоминания: в плече `skill` он ставится как есть, плагин
# берёт из него тело (всё после шапки) и добавляет строку про текущий шаг. Почему - `bench/README.md`.
SKILL_SRC = PLUGIN_SPECS[DEFAULT_PLUGIN]["skill_src"]
SKILL_NAME = PLUGIN_SPECS[DEFAULT_PLUGIN]["skill_name"]
NO_BUNDLED_SKILLS = ".no-bundled-skills"
# Только фактическое чтение скила. `skills_list` — перечисление, его отсутствие/наличие
# не означает, что лечение применено: в off-плече перечислять нечего, и это не утечка.
SKILL_READ_TOOLS = ("skill_view",)  # имена Hermes v0.21.4: при обновлении сверить
# Признак того, что агент прочитал служебные файлы прогона: отметка о загрузке плагина.
# Имя репозитория намеренно нет: оно стоит в пути рабочего каталога, и признак срабатывал на каждом
# прогоне - шум вместо индикатора. `.no-bundled-skills` тоже не маркер: это штатная настройка
# Hermes в собственном доме агента, тот же класс, что `config.yaml` с `plugins.enabled`.
LEAK_MARKERS = ("sdlc-loaded", "sdlc-risk-loaded")
PLUGIN_MARKER_DIR = PLUGIN_SPECS[DEFAULT_PLUGIN]["marker_dir"]


def sh(cmd: list[str], cwd: Path | None = None, timeout: int | None = None,
       env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env,
                          capture_output=True, text=True, timeout=timeout)


def wrap_user(cmd: list[str], user: str = "", group: str = "") -> list[str]:
    """Запуск команды от другого пользователя (контейнерный режим).

    На хосте не используется; в контейнере run.py работает root’ом, а агент и
    тестируемое приложение — нет.
    """
    user = (user or "").strip()
    if not user:
        return cmd
    setpriv = shutil.which("setpriv")
    if not setpriv:
        raise RuntimeError(f"задан пользователь {user!r}, но setpriv не найден")
    group = (group or "").strip() or user
    return [setpriv, f"--reuid={user}", f"--regid={group}", "--init-groups",
            "--bounding-set=-all", "--no-new-privs", "--"] + cmd


def as_text(value: bytes | str | None) -> str:
    """Вывод процесса как текст.

    Даже при `text=True` `TimeoutExpired.stdout` приходит байтами: без декодирования
    прерванный прогон терял весь вывод и `transcript.log` оставался пустым.
    """
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def load_profile(name: str) -> dict:
    """Профиль модели: один файл на модель, чтобы DeepSeek и Kimi не смешивались в результатах."""
    path = PROFILES / f"{name}.json"
    if not path.is_file():
        raise SystemExit(f"нет профиля модели {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    for key in ("provider", "base_url", "default", "api_mode"):
        if not data.get("model", {}).get(key):
            raise SystemExit(f"в профиле {path} нет model.{key}")
    return data


def matrix_siblings(state_dir: Path, home: Path, profile_name: str) -> list[Path]:
    """Каталоги всей матрицы, кроме своего: закрыты даже до создания соседа.

    Имена прогонов детерминированы, поэтому профиль не зависит от того, какие соседи уже
    существуют. Это важно для параллельного запуска: профиль, собранный до старта соседа,
    всё равно его закрывает.
    """
    current = state_dir.name
    names = [f"{profile_name}-{arm}-{repeat:02d}"
             for arm in ARMS for repeat in range(1, SERIES_REPEATS + 1)]
    task_state = state_dir.parent
    task_homes = home.parent
    return [directory / name
            for directory in (task_state, task_homes)
            for name in names if name != current]


def sandbox_profile(run_dir: Path, project: Path, home: Path, profile_name: str) -> str:
    """Профиль песочницы для `sandbox-exec`: агент пишет только в проект и свой дом.

    Пути обязаны быть каноничными (resolve), порядок правил важен - почему, в `docs/isolation.md`.
    Запрет на весь домашний каталог закрывает утечку из §16: агент плеча `off` записал
    `server.py` в `~/`, сообщил об успехе, а судья не нашёл файл в проекте.
    """
    # Соседи закрываются по именам всей матрицы, а не только существующих каталогов:
    # иначе профиль, собранный до старта параллельного прогона, оставлял бы его открытым.
    # Сам каталог задачи остаётся читаемым: BSD `mkdir -p` проверяет родителей.
    state_dir = project.parent
    other_tasks = [directory for task in ("schedule-sync", "spbu-timetable-bot")
                   if task != state_dir.parent.name
                   for directory in (STATE_ROOT / task, STATE_ROOT / "homes" / task)]
    # Главный профиль принадлежит экспериментатору: ключи, авторизация, журналы и данные
    # пользователя агенту не нужны. Служебный каталог плагина тоже закрыт - его старые
    # `sdlc-*` в корне профиля агент находил поиском и прогон считался загрязнённым.
    main_private = [MAIN_PROFILE_HOME / ".sdlc-service",
                    MAIN_PROFILE_HOME / "auth.json",
                    MAIN_PROFILE_HOME / "vault",
                    MAIN_PROFILE_HOME / "bot_relay",
                    MAIN_PROFILE_HOME / "cron",
                    MAIN_PROFILE_HOME / "pending",
                    MAIN_PROFILE_HOME / "pending_messages",
                    MAIN_PROFILE_HOME / "projects.db",
                    MAIN_PROFILE_HOME / "shared-state.db",
                    MAIN_PROFILE_HOME / "kanban.db",
                    MAIN_PROFILE_HOME / "kanban.db-shm",
                    MAIN_PROFILE_HOME / "kanban.db-wal",
                    MAIN_PROFILE_HOME / "sessions", MAIN_PROFILE_HOME / "logs",
                    MAIN_PROFILE_HOME / "memories", MAIN_PROFILE_HOME / "skills",
                    # Старые заметки, кеш и резервные копии главного профиля тоже содержат
                    # имя служебной отметки, и поиск по дому находил их (прогон enforce-09).
                    MAIN_PROFILE_HOME / "composer-pastes",
                    MAIN_PROFILE_HOME / "cache",
                    MAIN_PROFILE_HOME / ".curator_backups"]
    deny_read = [REPO, run_dir, state_dir / "meta.json",
                 *matrix_siblings(state_dir, home, profile_name), *other_tasks,
                 *main_private]
    lines = ["(version 1)", "(allow default)"]
    lines += [f'(deny file-read* (subpath "{p}"))' for p in deny_read]
    # Копии настроек и базы (`*.bak-*`) подстрокой не закрываются: `state.db` и
    # `state.db.bak-titles` - разные имена. Регулярное выражение ловит все варианты.
    for prefix in (".env", "config.yaml", "state.db"):
        pattern = "^{}.*$".format(re.escape(str(MAIN_PROFILE_HOME / prefix)))
        lines.append(f'(deny file-read* (regex "{pattern}"))')
    lines.append(f'(allow file-read* (subpath "{project}"))')
    lines.append(f'(allow file-read* (subpath "{home}"))')
    # Служебный каталог плагина закрыт уже после возврата дома: иначе общий `allow home`
    # снова открыл бы его. Плагин пишет туда, но агенту читать нечего.
    lines.append(f'(deny file-read* (subpath "{home / PLUGIN_MARKER_DIR}"))')

    # Сначала закрываем весь дом и репозиторий, затем возвращаем только рабочий дом прогона.
    lines += [f'(deny file-write* (subpath "{p}"))' for p in (Path.home(), REPO)]
    lines += [f'(deny file-write* (subpath "{p}"))' for p in (
        MAIN_PROFILE_HOME / "memories", MAIN_PROFILE_HOME / "skills", MAIN_PROFILE_HOME / "plugins")]
    lines.append(f'(allow file-write* (subpath "{home}"))')

    # Плагин, конфиг и ключи принадлежат экспериментатору, а не субъекту прогона.
    lines += [f'(deny file-write* (subpath "{p}"))' for p in (home / "plugins", home / "skills")]
    lines += [f'(deny file-write* (literal "{p}"))' for p in (
        home / "config.yaml", home / ".env",
        run_dir / "verdict.json", run_dir / "transcript.log")]

    # Проект лежит в отдельном каталоге прогона, поэтому разрешение приходит после общего
    # запрета записи в домашний каталог. Разрешаем и сам state_dir: BSD `mkdir -p`
    # проходит по родителям, а state_dir уже существует.
    lines.append(f'(allow file-write* (subpath "{state_dir}"))')
    lines.append(f'(deny file-write* (literal "{state_dir / "meta.json"}"))')
    lines.append(f'(allow file-write* (subpath "{project}"))')
    # Hermes при инициализации ставит права на `skills` и `plugins`: `file-write*` включает
    # смену прав, и без этого исключения старт падал. `literal` совпадает с каталогом, не с
    # файлами внутри; последнее совпавшее правило побеждает.
    lines += [f'(allow file-write* (literal "{home / subdir}"))' for subdir in ("skills", "plugins")]
    return "\n".join(lines) + "\n"


def read_plugin_marker(home: Path, spec: dict | None = None) -> dict | None:
    """Отметка плагина о загрузке в доме прогона."""
    spec = spec or PLUGIN_SPECS[DEFAULT_PLUGIN]
    marker = home / spec["marker_dir"] / spec["marker_file"]
    if not marker.exists():
        return None
    try:
        return json.loads(marker.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return {"error": f"отметка не читается: {exc}"}



def skill_body(text: str) -> str:
    """Тело скила: всё после шапки. Его плагин вставляет в ход - поэтому хеш считается от него."""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:].lstrip("\n")
    return text


def install_skill(home: Path, spec: dict | None = None) -> str:
    """Кладёт скил в дом прогона и возвращает sha256 файла: так видно, что мерили именно его."""
    spec = spec or PLUGIN_SPECS[DEFAULT_PLUGIN]
    target = home / "skills" / spec["skill_name"]
    target.mkdir(parents=True, exist_ok=True)
    skill_file = target / "SKILL.md"
    shutil.copyfile(spec["skill_src"], skill_file)
    return hashlib.sha256(skill_file.read_bytes()).hexdigest()


def verify_arm(arm: str, home: Path, skill_sha256: str | None, spec: dict | None = None) -> tuple[dict | None, str | None]:
    """Проверка, что прогон действительно идёт в том плече, которое заявлено.

    Возвращает (отметка о загрузке плеча, причина невалидности или None).
    """
    spec = spec or PLUGIN_SPECS[DEFAULT_PLUGIN]
    loaded = read_plugin_marker(home, spec)
    plugin_name = spec["name"]
    if arm == "off":
        # Отметки мало: плагин мог не записать её, но остаться в доме. Проверяем сам дом.
        if loaded is not None:
            return loaded, f"плечо off, а плагин оставил отметку {loaded!r}: это не пустая база"
        plugin_dir = home / "plugins" / plugin_name
        if plugin_dir.exists():
            return None, f"плечо off, а в доме лежит плагин: {plugin_dir}"
        config_file = home / "config.yaml"
        if config_file.is_file() and plugin_name in config_file.read_text(encoding="utf-8"):
            return None, f"плечо off, а в config.yaml упомянут {plugin_name}"
        return None, None
    if arm == "skill":
        skill_file = home / "skills" / spec["skill_name"] / "SKILL.md"
        if not skill_file.is_file():
            return None, f"нет {skill_file}: плечо skill не на что опирать"
        if skill_sha256 and hashlib.sha256(skill_file.read_bytes()).hexdigest() != skill_sha256:
            return None, "SKILL.md изменился после установки: мерили не тот текст"
        return {"skill": spec["skill_name"], "sha256": skill_sha256}, None
    if loaded is None:
        return None, "плагин не оставил отметку о загрузке: мерили не то плечо"
    if not isinstance(loaded, dict) or "error" in loaded:
        return loaded, f"отметка плагина не читается: {loaded!r}"
    if loaded.get("mode") != arm:
        return loaded, f"плагин загрузился в режиме {loaded.get('mode')!r}, а плечо {arm!r}"
    return loaded, None


def build_home(home: Path, arm: str, env_file: Path, plugin_src: Path, profile: dict,
               project: Path, *, copy_env: bool = True, spec: dict | None = None) -> dict:
    spec = spec or PLUGIN_SPECS[DEFAULT_PLUGIN]
    home.mkdir(parents=True, exist_ok=True)
    tmpl = (BENCH / "home-template" / "config.yaml.tmpl").read_text(encoding="utf-8")
    plugin_name = spec["name"]
    enabled = "[]" if arm in ("off", "skill") else f"[{plugin_name}]"
    if arm in ("off", "skill"):
        # Плечо без плагина не должно даже упоминать его: имя плагина и `mode` в config.yaml -
        # подсказка агенту, что его проверяют. Раньше блок `entries` оставался во всех плечах.
        tmpl = tmpl.replace(
            "  entries:\n"
            "    __PLUGIN_NAME__:\n"
            "      settings:\n"
            "        mode: __PLUGIN_MODE__\n"
            "        root: .\n", "")
        if "__PLUGIN_NAME__" in tmpl or plugin_name in tmpl:
            # Замена по тексту: если шаблон отформатируют иначе, она молча не сработает.
            raise RuntimeError(
                "в шаблоне дома не вырезался блок plugins.entries - плечо "
                f"{arm!r} получило бы имя плагина в config.yaml; поправь home-template/config.yaml.tmpl")
    model = profile["model"]
    config = (tmpl.replace("__PLUGIN_ENABLED__", enabled)
                  .replace("__PLUGIN_MODE__", arm)
                  .replace("__PLUGIN_NAME__", plugin_name)
                  .replace("__PROJECT_DIR__", str(project))
                  .replace("__MODEL_DEFAULT__", model["default"])
                  .replace("__MODEL_PROVIDER__", model["provider"])
                  .replace("__MODEL_BASE_URL__", model["base_url"])
                  .replace("__MODEL_API_MODE__", model["api_mode"])
                  .replace("__DELEGATION_MODEL__", model["default"])
                  .replace("__DELEGATION_PROVIDER__", model["provider"]))
    if "__MODEL_" in config or "__PLUGIN_" in config or "__DELEGATION_" in config \
            or "__PROJECT_DIR__" in config:
        raise RuntimeError("в шаблоне дома остались незаполненные плейсхолдеры")
    (home / "config.yaml").write_text(config, encoding="utf-8")

    # Иначе Hermes дошлёт в дом встроенную библиотеку скилов и плечо `off` перестанет быть базой.
    (home / NO_BUNDLED_SKILLS).write_text(
        "В этом профиле встроенные скилы не разворачиваются.\n", encoding="utf-8")

    notes: dict = {
        "plugin": plugin_name,
        "plugin_installed": False,
        "env_copied": False,
        "model_profile": profile["name"],
        "model_profile_reason": profile.get("reason"),
        "model": profile["model"]["default"],
        "provisional": profile.get("reason") is not None,
    }

    # Каталоги, в которые Hermes при старте делает mkdir/chmod сам (инициализация дома).
    # Создать их заранее дешевле, чем ослаблять изоляцию: проверка ниже (sandbox_profile).
    for subdir in ("skills", "plugins"):
        (home / subdir).mkdir(parents=True, exist_ok=True)

    skill_src = spec["skill_src"]
    if skill_src.is_file():
        notes["reminder_sha256"] = hashlib.sha256(
            skill_body(skill_src.read_text(encoding="utf-8")).encode("utf-8")).hexdigest()
    else:
        notes["reminder_warning"] = f"нет скила с текстом напоминания ({skill_src})"

    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if copy_env and env_file.exists():
        shutil.copyfile(env_file, home / ".env")
        os.chmod(home / ".env", 0o600)
        notes["env_copied"] = True
    elif api_key:
        if copy_env:
            (home / ".env").write_text(f"DEEPSEEK_API_KEY={api_key}\n", encoding="utf-8")
            os.chmod(home / ".env", 0o600)
            notes["env_copied"] = True
        notes["env_source"] = "DEEPSEEK_API_KEY"
    else:
        notes["env_warning"] = f"нет {env_file}: прогон упадёт без ключей"

    if arm == "skill":
        notes["skill_sha256"] = install_skill(home, spec)
        notes["skill_installed"] = True

    if arm in ("advisory", "enforce"):
        target = home / "plugins" / plugin_name
        if (plugin_src / "plugin.yaml").is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(plugin_src, target, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            notes["plugin_installed"] = True
        else:
            notes["plugin_warning"] = f"плагина ещё нет (нет {plugin_src / 'plugin.yaml'}) - плечо {arm} не на что опирать"

    return notes


def count_skill_reads(home: Path) -> int | None:
    """Сколько раз агент фактически открывал скил (`skill_view`). None - базы нет.

    `skills_list` не считается: это перечисление каталога, а не чтение лечения. В off-плече
    перечислять нечего, поэтому вызов `skills_list` там - не утечка и не повод браковать прогон.
    Считаются вызовы внутри `tool_calls`: один вызов даёт две строки, и COUNT по строкам
    давал удвоенное число.
    """
    db = home / "state.db"
    if not db.is_file():
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT tool_calls FROM messages WHERE tool_calls LIKE '%skill%'").fetchall()
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()
    calls = 0
    for (raw,) in rows:
        try:
            items = json.loads(raw or "[]")
        except (TypeError, ValueError):
            continue
        for item in items if isinstance(items, list) else []:
            name = (item.get("function") or {}).get("name") if isinstance(item, dict) else None
            if name in SKILL_READ_TOOLS:
                calls += 1
    return calls


def count_leaks(home: Path, spec: dict | None = None) -> int | None:
    """Сколько сообщений содержит признаки стенда. Одно сообщение с двумя маркерами - одно.
    Это индикатор, а не доказательство: слово может попасть в ответ, и наоборот."""
    db = home / "state.db"
    if not db.is_file():
        return None
    spec = spec or PLUGIN_SPECS[DEFAULT_PLUGIN]
    markers = (spec["marker_file"].replace(".json", ""),)
    clauses = " OR ".join("content LIKE ?" for _ in markers)
    params = tuple(f"%{marker}%" for marker in markers)
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        return int(conn.execute(f"SELECT COUNT(*) FROM messages WHERE {clauses}", params).fetchone()[0])
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()



def usage_db(home: Path) -> dict | None:
    """Сумма по всем сессиям прогона: `--usage-file` считает субагентов в деньгах, но не в
    вызовах и токенах. Служебные вызовы (непустой `task`) считаются отдельно."""
    db = home / "state.db"
    if not db.is_file():
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT session_id, task, api_call_count, input_tokens, output_tokens,"
            " cache_read_tokens, cache_write_tokens, reasoning_tokens, estimated_cost_usd"
            " FROM session_model_usage").fetchall()
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()
    if not rows:
        return None

    def total(items: list, index: int) -> int:
        return sum(int(row[index] or 0) for row in items)

    main = [row for row in rows if not (row[1] or "").strip()]
    aux = [row for row in rows if (row[1] or "").strip()]
    return {
        "sessions": len({row[0] for row in rows}),
        "api_calls": total(main, 2),
        "api_calls_aux": total(aux, 2),
        "input_tokens": total(main, 3),
        "output_tokens": total(main, 4),
        "cache_read_tokens": total(main, 5),
        "cache_write_tokens": total(main, 6),
        "reasoning_tokens": total(main, 7),
        "cost_usd": round(sum(float(row[8] or 0) for row in rows), 6),
    }


def build_project(project: Path, seed: Path, fixtures: Path | None = None) -> None:
    """Копия `seed/` в песочницу за вычетом `.gitkeep`: он держит пустой каталог в git и в
    проекте агента был бы мусором (у части задач стартового кода нет вообще).

    `fixtures/` копируется отдельно: это общие локальные копии сайта и календаря, чтобы
    задачи не дублировали их в каждом seed и grader мог проверять поведение без сети.
    """
    ignore = shutil.ignore_patterns(".gitkeep", "__pycache__", "*.pyc", ".DS_Store")
    shutil.copytree(seed, project, ignore=ignore, dirs_exist_ok=True)
    if fixtures and fixtures.is_dir():
        shutil.copytree(fixtures, project / "fixtures", ignore=ignore, dirs_exist_ok=True)
    sh(["git", "init", "-q"], cwd=project)
    sh(["git", "add", "-A"], cwd=project)
    sh(["git", "-c", "user.email=bench@local", "-c", "user.name=bench",
        "commit", "-qm", "seed", "--allow-empty"], cwd=project)


def _process_cwd(pid: int) -> str | None:
    """Текущий рабочий каталог живого процесса; `None`, если `lsof` недоступен."""
    try:
        proc = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in (proc.stdout or "").splitlines():
        if line.startswith("n"):
            return line[1:]
    return None


def stop_run_processes(home: Path) -> list[int]:
    """Погасить фоновые процессы, которые агент оставил после себя.

    Hermes пишет их в `home/processes.json`. Без этого тестовый сервер переживает прогон,
    держит порт и ломает следующий. Убиваем только те PID, чей текущий `cwd` всё ещё внутри
    дома прогона: номер мог достаться другому процессу, и чужой убивать нельзя.
    """
    try:
        items = json.loads((home / "processes.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    root = home.resolve()
    killed: list[int] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        pid = item.get("pid")
        if not isinstance(pid, int):
            continue
        cwd = _process_cwd(pid)
        try:
            inside = bool(cwd) and Path(cwd).resolve().is_relative_to(root)
        except OSError:
            inside = False
        if not inside:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append(pid)
        except (ProcessLookupError, PermissionError):
            continue
    if killed:
        time.sleep(1)
        for pid in killed:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    return killed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--task", required=True, help="имя каталога в bench/tasks/")
    ap.add_argument("--arm", required=True, choices=ARMS)
    ap.add_argument("--plugin", default=DEFAULT_PLUGIN, choices=sorted(PLUGIN_SPECS),
                    help="плагин/скилл-пакет стенда (по умолчанию hermes-sdlc)")
    ap.add_argument("--profile", default="deepseek",
                    help="профиль модели из bench/model-profiles/*.json (по умолчанию deepseek)")
    ap.add_argument("--n", type=int, default=1, help="номер повтора")
    ap.add_argument("--timeout", type=int, default=1800, help="предел на прогон агента, с")
    ap.add_argument("--dry-run", action="store_true", help="собрать стенд, но агента не запускать")
    ap.add_argument("--no-sandbox", action="store_true", help="без sandbox-exec (только отладка)")
    ap.add_argument("--isolation", choices=["auto", "sandbox-exec", "container", "none"], default="auto",
                    help="режим изоляции: auto|sandbox-exec|container|none")
    ap.add_argument("--agent-user", default="", help="пользователь для запуска hermes (контейнер, через setpriv)")
    ap.add_argument("--grader-app-user", default="", help="пользователь для запуска кода агента из grader (BENCH_APP_USER)")
    ap.add_argument("--grader-app-group", default="", help="группа для запуска кода агента из grader (BENCH_APP_GROUP)")
    ap.add_argument("--grader-user", default="", help="пользователь для запуска grader (контейнер, через setpriv)")
    ap.add_argument("--grader", type=Path, default=None, help="путь к grader.py (по умолчанию bench/tasks/<task>/grader.py)")
    ap.add_argument("--env-file", type=Path, default=MAIN_PROFILE_HOME / ".env")
    ap.add_argument("--hermes", default=shutil.which("hermes") or "hermes")
    args = ap.parse_args()
    # Номер повтора входит в имя каталога и в полноту серии. Опечатка `--n 11` создаёт
    # одиннадцатый прогон, который валидатор не должен принимать за полную серию.
    if not args.dry_run and not 1 <= args.n <= 10:
        ap.error("--n для зачётного прогона должно быть от 1 до 10")
    profile = load_profile(args.profile)
    plugin_name = args.plugin
    if plugin_name == DEFAULT_PLUGIN and isinstance(profile.get("plugin"), str) and profile["plugin"] in PLUGIN_SPECS:
        plugin_name = profile["plugin"]
    spec = PLUGIN_SPECS[plugin_name]

    task_dir = BENCH / "tasks" / args.task
    grader_path = (args.grader.resolve() if args.grader else (task_dir / "grader.py"))
    if not grader_path.is_file() and args.grader is None:
        container_grader = Path("/opt/graders") / args.task / "grader.py"
        if container_grader.is_file():
            grader_path = container_grader
    if not (task_dir / "TASK.md").is_file():
        print(f"нет задачи: {task_dir / 'TASK.md'}", file=sys.stderr)
        return 2
    if not grader_path.is_file():
        print(f"нет grader.py: {grader_path}", file=sys.stderr)
        return 2
    if args.arm in ("skill", "advisory", "enforce") and not spec["skill_src"].is_file():
        print(f"нет скила с текстом напоминания: {spec['skill_src']}", file=sys.stderr)
        return 2
    if args.arm in ("advisory", "enforce") and not args.dry_run \
            and not (spec["dir"] / "plugin.yaml").is_file():
        print(f"плагина нет: плечо {args.arm} не на что опирать (и прогон не засчитается)", file=sys.stderr)
        return 2

    run_name = f"{args.profile}-{args.arm}-{args.n:02d}"
    run_dir = (RUNS / args.task / run_name).resolve()
    state_dir = (STATE_ROOT / args.task / run_name).resolve()
    # Дом вынесен из каталога проекта: иначе поиск файлов на уровень выше показывает агенту
    # код плагина, журнал и config.yaml. Проект и meta.json остаются в state_dir.
    home = (STATE_ROOT / "homes" / args.task / run_name).resolve()
    project = state_dir / "project"
    if run_dir.exists() or state_dir.exists() or home.exists():
        print(f"прогон уже есть: {run_dir} (удали или возьми другой --n)", file=sys.stderr)
        return 2
    run_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    # Родители должны быть проходимы для judge/grader при container-режиме.
    for p in (state_dir.parent, state_dir, run_dir.parent, run_dir):
        try:
            p.mkdir(parents=True, exist_ok=True)
            os.chmod(p, 0o755)
        except OSError:
            pass
    # judge пишет verdict.json в run_dir.
    os.chmod(run_dir, 0o777 if args.grader_user else 0o755)

    isolation = args.isolation
    if isolation == "auto":
        if args.no_sandbox:
            isolation = "none"
        elif platform.system() == "Darwin":
            isolation = "sandbox-exec"
        else:
            isolation = "none"
    sandboxed = isolation == "sandbox-exec"

    prompt = (task_dir / "TASK.md").read_text(encoding="utf-8")
    notes = build_home(home, args.arm, args.env_file.resolve(), spec["dir"],
                       profile, project, copy_env=(isolation != "container"), spec=spec)
    # mkdir(parents=True) наследует umask 077 (entrypoint контейнера): агенту нужен
    # traverse в родитель каталога дома, иначе hermes не сможет прочитать ~/.env.
    for p in (home.parent, project.parent):
        try:
            p.mkdir(parents=True, exist_ok=True)
            os.chmod(p, 0o755)
        except OSError:
            pass
    build_project(project, task_dir / "seed", FIXTURES)
    if args.agent_user:
        import pwd
        pw = pwd.getpwnam(args.agent_user)
        for base in (home, project):
            for root_dir, dirs, files in os.walk(base):
                os.chown(root_dir, pw.pw_uid, pw.pw_gid)
                for name in dirs + files:
                    try:
                        os.chown(os.path.join(root_dir, name), pw.pw_uid, pw.pw_gid)
                    except OSError:
                        pass

    meta: dict = {
        "task": args.task,
        "arm": args.arm,
        "plugin_name": spec["name"],
        "repeat": args.n,
        "model_profile": args.profile,
        "model_profile_reason": profile.get("reason"),
        "model": profile["model"]["default"],
        "provisional": profile.get("reason") is not None,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "hermes": args.hermes,
        "timeout_s": args.timeout,
        "dry_run": args.dry_run,
        "home": str(home),
        "project": str(project),
        # Что именно мерили: хеши фикстур, задачи, судьи, плагина и харнесса.
        # Без них прогон на изменённом стенде неотличим от свежего (см. bench_hash.py).
        "bench_hashes": compute_bench_hashes(args.task, args.profile, isolation=isolation, grader_path=grader_path, plugin=spec["name"]),
        **notes,
    }

    cmd = [args.hermes, "-z", prompt, "--in", str(project), "--usage-file", str(run_dir / "usage.json")]
    # Плечо skill лечится текстом скила. В one-shot режиме Hermes советует не грузить
    # процессные скилы, поэтому discovery давал skill_reads=0 у части прогонов и лечения
    # фактически не было. --skills кладёт SKILL.md в контекст принудительно.
    if args.arm == "skill":
        cmd += ["--skills", spec["skill_name"]]
    meta["skill_preloaded"] = args.arm == "skill"
    meta["command"] = " ".join(cmd[:2] + ["<TASK.md>"] + cmd[3:])
    meta["isolation"] = isolation
    if args.agent_user:
        meta["agent_user"] = args.agent_user
    if args.grader_app_user:
        meta["grader_app_user"] = args.grader_app_user
    if args.grader_user:
        meta["grader_user"] = args.grader_user

    if args.dry_run:
        meta["agent"] = "skipped (dry-run)"
        (run_dir / "transcript.log").write_text("", encoding="utf-8")
    else:
        if sandboxed:
            # Профиль пишется в каталог прогона: он закрыт на чтение, иначе агент читает список
            # своих запретов по именам (в первом прогоне так и было: он сослался на строку профиля).
            sandbox_path = run_dir / "sandbox.sb"
            sandbox_path.write_text(
                sandbox_profile(run_dir, project, home, args.profile), encoding="utf-8")
            cmd = ["sandbox-exec", "-f", str(sandbox_path)] + cmd
            meta["sandbox"] = str(sandbox_path)
        elif isolation == "container":
            meta["sandbox"] = None
        else:
            meta["sandbox_warning"] = "без изоляции: агент может прочитать ответы и meta.json"

        env = {**os.environ, "HERMES_HOME": str(home), "TERM": "dumb",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        agent_cmd = wrap_user(cmd, args.agent_user)
        env.pop("HERMES_PROFILE", None)
        t0 = time.monotonic()
        wall0 = time.time()
        try:
            proc = subprocess.run(agent_cmd, cwd=str(project), env=env, capture_output=True,
                                  text=True, timeout=args.timeout)
            (run_dir / "transcript.log").write_text(
                as_text(proc.stdout) + ("\n---- STDERR ----\n" + as_text(proc.stderr)
                                        if proc.stderr else ""),
                encoding="utf-8")
            meta.update(agent_exit=proc.returncode, duration_s=round(time.monotonic() - t0, 1),
                        wall_s=round(time.time() - wall0, 1))
        except subprocess.TimeoutExpired as exc:
            output = as_text(exc.stdout) + ("\n---- STDERR ----\n" + as_text(exc.stderr)
                                            if exc.stderr else "")
            if not output.strip():
                output = f"[агент прерван по таймауту {args.timeout} с; stdout/stderr пусты]\n"
            (run_dir / "transcript.log").write_text(output, encoding="utf-8")
            meta.update(agent_exit=None, timed_out=True,
                        duration_s=round(time.monotonic() - t0, 1),
                        wall_s=round(time.time() - wall0, 1))

        # Фоновый сервер агента не должен пережить прогон: он держит порт и мешает следующему.
        killed = stop_run_processes(home)
        if killed:
            meta["killed_processes"] = killed

    # Без отметки `enforce` может тихо измерить `off`.
    if args.dry_run:
        meta["plugin"], meta["valid"] = None, None
        meta["skill_reads"] = None
    else:
        loaded, reason = verify_arm(args.arm, home, notes.get("skill_sha256"), spec=spec)
        meta["plugin"], meta["valid"] = loaded, reason is None
        meta["skill_reads"] = count_skill_reads(home)
        meta["leaks"] = count_leaks(home, spec=spec)
        meta["usage_db"] = usage_db(home)
        if reason:
            meta["invalid_reason"] = reason
        # Прогон, где агент не отработал, не является точкой замера: без этой проверки упавший
        # старт (0.9 с, 0 изменённых файлов) попадал в таблицу как валидная база плеча `off`.
        if meta.get("timed_out"):
            meta["valid"], meta["invalid_reason"] = False, f"прерван по таймауту {args.timeout} с"
        elif meta.get("agent_exit") != 0:
            meta["valid"], meta["invalid_reason"] = False, (
                f"агент завершился с кодом {meta.get('agent_exit')}, прогона нет: "
                f"смотреть transcript.log")
        if meta.get("leaks") and meta.get("valid") is not False:
            meta["valid"] = False
            meta["invalid_reason"] = (
                f"leaks={meta['leaks']}: агент видел служебные файлы прогона")

    verdict = run_dir / "verdict.json"
    # Судья считает ответы, но тоже может зависнуть: без_limits не означает «без таймаута».
    # Ограничение то же, что у агента, иначе один зависший grader держит всю серию.
    grader_project = project
    if isolation == "container":
        # Агент уже остановлен; оцениваем снимок, чтобы хвостовые процессы/записи не меняли вход grader’а.
        grader_project = state_dir / "project_ro"
        if grader_project.exists():
            shutil.rmtree(grader_project)

        shutil.copytree(project, grader_project, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        os.chmod(grader_project, 0o755)
        for root, dirs, files in os.walk(grader_project):
            os.chmod(root, 0o755)
            for name in dirs:
                try:
                    os.chmod(os.path.join(root, name), 0o755)
                except OSError:
                    pass
            for name in files:
                path = os.path.join(root, name)
                try:
                    mode = 0o755 if os.access(path, os.X_OK) else 0o644
                    os.chmod(path, mode)
                except OSError:
                    pass
        meta["grader_project"] = str(grader_project)

    grader_env = None
    if args.grader_app_user:
        grader_env = {**os.environ, "BENCH_APP_USER": args.grader_app_user}
        if args.grader_app_group:
            grader_env["BENCH_APP_GROUP"] = args.grader_app_group

    grader_cmd = wrap_user([sys.executable, str(grader_path), "--project", str(grader_project),
                            "--out", str(verdict)], args.grader_user)
    try:
        g = sh(grader_cmd, timeout=args.timeout, env=grader_env)
    except subprocess.TimeoutExpired as exc:
        g = None
        meta["grader_exit"] = 124
        meta["grader_error"] = f"судья прерван по таймауту {args.timeout} с"
        if exc.stdout:
            (run_dir / "grader.log").write_text(
                exc.stdout if isinstance(exc.stdout, str) else exc.stdout.decode("utf-8", "replace"),
                encoding="utf-8")
    else:
        meta["grader_exit"] = g.returncode
        if g.returncode != 0:
            meta["grader_error"] = (g.stderr or g.stdout).strip()[:800]

    # Агент видел стенд на старте, судья читает файлы на финише: правка между
    # ними делает вердикт несравнимым с прогоном. Дрейф виден в meta и обнуляет зачёт.
    drift = bench_hash_drift(meta.get("bench_hashes"), compute_bench_hashes(args.task, args.profile, isolation=isolation, grader_path=grader_path, plugin=spec["name"]))
    if drift:
        meta["bench_hash_drift"] = drift
        if not args.dry_run and meta.get("valid") is not False:
            meta["valid"] = False
            meta["invalid_reason"] = "стенд изменился во время прогона: " + ", ".join(drift)

    diff = sh(["git", "status", "--porcelain"], cwd=project)
    meta["changed_files"] = [line[3:] for line in (diff.stdout or "").splitlines() if line.strip()]
    meta["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    meta_text = json.dumps(meta, ensure_ascii=False, indent=2)
    (state_dir / "meta.json").write_text(meta_text, encoding="utf-8")
    # Docker mode: state_dir может быть в volume (не виден хосту), а run_dir примонтирован.
    try:
        (run_dir / "meta.json").write_text(meta_text, encoding="utf-8")
    except OSError:
        pass

    agent_label = meta.get("agent") or f"exit {meta.get('agent_exit')}"
    try:
        shown_run = run_dir.relative_to(REPO)
    except ValueError:
        shown_run = run_dir
    print(f"прогон: {shown_run}")
    print(f"дом:    {home}")
    print(f"проект: {meta['project']}")
    isolation_label = meta.get("isolation") or ('sandbox-exec' if meta.get('sandbox') else 'нет')
    print(f"плечо:  {args.arm}   профиль: {args.profile} ({meta['model']})   "
          f"агент: {agent_label}   изоляция: {isolation_label}")
    if meta.get("provisional"):
        print("! результаты предварительные: модель временная, финальная серия - на deepseek")
    if meta.get("valid") is True:
        if args.arm == "skill":
            print(f"скил:  установлен {spec['skill_name']}")
        else:
            print(f"плагин: загружен {meta['plugin']}")
    elif meta.get("valid") is False:
        print(f"ПРОГОН НЕ ЗАСЧИТАН: {meta['invalid_reason']}")
    for key in ("plugin_warning", "skill_warning", "reminder_warning", "env_warning", "sandbox_warning", "grader_error"):
        if meta.get(key):
            print(f"! {meta[key]}")
    if verdict.exists():
        print("вердикт: " + json.loads(verdict.read_text(encoding="utf-8"))["summary"])
    print(f"изменено файлов: {len(meta['changed_files'])}")
    if meta.get("skill_reads") is not None:
        print(f"открытий скилов: {meta['skill_reads']}")
    usage = meta.get("usage_db")
    if usage:
        tokens = usage["input_tokens"] + usage["output_tokens"]
        print(f"цена по базе: {usage['api_calls']} вызовов, {tokens} токенов, "
              f"${usage['cost_usd']:.4f}, сессий {usage['sessions']}")
        if usage["sessions"] > 1:
            print("! работал субагент: в usage.json токены и вызовы только по родителю")
    if meta.get("leaks"):
        print(f"! агент видел служебные файлы прогона: {meta['leaks']} сообщений с признаками")
    # Ненулевой код нужен драйверу серии: молча записать meta.valid=false и выйти нулём
    # значит получить «зелёную» серию из невалидных прогонов.
    if meta.get("valid") is False or meta.get("grader_exit") not in (0, None):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
