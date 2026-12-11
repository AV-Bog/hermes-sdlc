#!/usr/bin/env bash
set -euo pipefail

# Контейнерный entrypoint для bench. Запускать как root.
# Монтируется: /repo (ro), /runs (rw), /state (rw), опционально /run/secrets/deepseek.env.

umask 022

if [[ "${BENCH_CHECK_NO_ROUTE:-1}" == "1" ]]; then
  if ip route 2>/dev/null | grep -q '^default '; then
    echo "ОШИБКА: у runner есть default route; прогон должен быть только в internal-сети." >&2
    ip route >&2 || true
    exit 2
  fi
fi

# Рабочая копия репо без grader.py: агент не должен видеть ключи ответов.
if [[ -d /repo ]]; then
  rm -rf /work/repo
  mkdir -p /work
  cp -a /repo /work/repo
  find /work/repo/bench/tasks -type f -name 'grader.py' -delete 2>/dev/null || true
fi

# Grader'ы отдельно: читает только root/judge.
mkdir -p /opt/graders
if [[ -d /repo/bench/tasks ]]; then
  for task_dir in /repo/bench/tasks/*; do
    [[ -d "$task_dir" ]] || continue
    task="$(basename "$task_dir")"
    if [[ -f "$task_dir/grader.py" ]]; then
      mkdir -p "/opt/graders/$task"
      cp "$task_dir/grader.py" "/opt/graders/$task/grader.py"
      chown root:judge "/opt/graders/$task/grader.py"
      chmod 750 "/opt/graders/$task/grader.py"
    fi
  done
fi
chown root:judge /opt/graders
chmod 750 /opt/graders

mkdir -p /runs /state
export BENCH_RUNS_DIR="${BENCH_RUNS_DIR:-/runs}"
export BENCH_STATE_ROOT="${BENCH_STATE_ROOT:-/state}"

# Минимальный .env из секрета (не копируем весь ~/.hermes/.env).
if [[ -z "${DEEPSEEK_API_KEY:-}" && -f "${DEEPSEEK_API_KEY_FILE:-/run/secrets/deepseek.env}" ]]; then
  # Файл формата KEY=VALUE или просто ключ.
  line="$(grep -m1 '^DEEPSEEK_API_KEY=' "${DEEPSEEK_API_KEY_FILE:-/run/secrets/deepseek.env}" || true)"
  if [[ -n "$line" ]]; then
    export DEEPSEEK_API_KEY="${line#DEEPSEEK_API_KEY=}"
  fi
fi

cd /work/repo 2>/dev/null || cd /repo
exec "$@"
