#!/usr/bin/env bash
set -euo pipefail

# Контейнерный entrypoint для bench. Запускать как root.
# Монтируется: /repo (ro), /runs (rw), /state (rw), опционально /run/secrets/deepseek.env.

umask 077

if [[ "${BENCH_CHECK_NO_ROUTE:-1}" == "1" ]]; then
  if ip route 2>/dev/null | grep -q '^default '; then
    echo "ОШИБКА: у runner есть default IPv4 route; прогон должен быть только в internal-сети." >&2
    ip route >&2 || true
    exit 2
  fi
  if ip -6 route 2>/dev/null | grep -q '^default '; then
    echo "ОШИБКА: у runner есть default IPv6 route; прогон должен быть только в internal-сети." >&2
    ip -6 route >&2 || true
    exit 2
  fi
fi

SRC="${BENCH_SRC:-/mnt/src}"
if [[ ! -d "$SRC" && -d /repo ]]; then
  SRC=/repo
fi

# Рабочая копия репо без grader.py/секретов: агент не должен видеть ключи ответов.
if [[ -d "$SRC" ]]; then
  rm -rf /work/repo
  mkdir -p /work
  cp -a "$SRC" /work/repo
  find /work/repo/bench/tasks -type f -name 'grader.py' -delete 2>/dev/null || true
  rm -rf /work/repo/.git /work/repo/.idea /work/repo/bench/runs /work/repo/bench/docker/secrets
  find /work/repo -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
  chmod -R u+rwX,go-rwx /work/repo || true
fi

# Grader'ы отдельно: читает только root/judge.
GRADER_SRC="${BENCH_GRADER_SRC:-/mnt/graders}"
mkdir -p /opt/graders
if [[ -d "$GRADER_SRC" ]]; then
  for task_dir in "$GRADER_SRC"/*; do
    [[ -d "$task_dir" ]] || continue
    task="$(basename "$task_dir")"
    if [[ -f "$task_dir/grader.py" ]]; then
      mkdir -p "/opt/graders/$task"
      cp "$task_dir/grader.py" "/opt/graders/$task/grader.py"
      chown root:judge "/opt/graders/$task" "/opt/graders/$task/grader.py"
      chmod 750 "/opt/graders/$task" "/opt/graders/$task/grader.py"
    fi
  done
fi
chown root:judge /opt/graders
chmod 750 /opt/graders

# Fixtures for graders (read-only): graders resolve ../../fixtures from /opt/graders/<task>/.
FIXTURE_SRC="${BENCH_FIXTURE_SRC:-$SRC/bench/fixtures}"
mkdir -p /opt/fixtures
if [[ -d "$FIXTURE_SRC" ]]; then
  cp -a "$FIXTURE_SRC"/. /opt/fixtures/
  chown -R root:judge /opt/fixtures
  chmod -R a+rX /opt/fixtures
fi
chown root:judge /opt/fixtures
chmod 750 /opt/fixtures

mkdir -p /runs /state
export BENCH_RUNS_DIR="${BENCH_RUNS_DIR:-/runs}"
export BENCH_STATE_ROOT="${BENCH_STATE_ROOT:-/state}"
export BENCH_ISOLATION="${BENCH_ISOLATION:-container}"

# Минимальный .env из секрета (не копируем весь ~/.hermes/.env).
if [[ -z "${DEEPSEEK_API_KEY:-}" && -f "${DEEPSEEK_API_KEY_FILE:-/run/secrets/deepseek.env}" ]]; then
  # Файл формата KEY=VALUE или просто ключ.
  line="$(grep -m1 '^DEEPSEEK_API_KEY=' "${DEEPSEEK_API_KEY_FILE:-/run/secrets/deepseek.env}" || true)"
  if [[ -n "$line" ]]; then
    export DEEPSEEK_API_KEY="${line#DEEPSEEK_API_KEY=}"
  fi
fi

# Исходные монтирования скрываем после копирования/чтения секрета.
for m in /mnt/src /mnt/graders /run/secrets; do
  if [ -e "$m" ]; then
    mount -t tmpfs tmpfs "$m" -o size=1m,mode=000 || {
      echo "ОШИБКА: не удалось скрыть $m (нужен рабочий mount/tmpfs)" >&2
      exit 2
    }
  fi
done

cd /work/repo 2>/dev/null || { echo "ОШИБКА: нет /work/repo" >&2; exit 2; }
exec "$@"
