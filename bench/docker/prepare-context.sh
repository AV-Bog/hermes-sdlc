#!/usr/bin/env bash
set -euo pipefail
# Готовит санитайзенный контекст для контейнера.
# Allowlist: только bench/ и plugin/ (без секретов, grader'ов, runs, мусора).
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DST="$ROOT/bench/docker/.context"
rm -rf "$DST"
mkdir -p "$DST"

rsync -a \
  --exclude '.git' \
  --exclude '.idea' \
  --exclude '.DS_Store' \
  --exclude '__pycache__' \
  --exclude 'bench/docker/.context' \
  --exclude 'bench/runs' \
  --exclude 'bench/docker/secrets/deepseek.env' \
  --exclude 'bench/tasks/*/grader.py' \
  --exclude 'bench/tasks/*/truth.md' \
  --exclude 'bench/solutions' \
  --exclude 'bench/regress.py' \
  "$ROOT/bench" "$ROOT/plugin" "$DST/"

# Явная зачистка на всякий случай.
find "$DST" -type f -name 'grader.py' -delete
find "$DST" -type f -name 'truth.md' -delete
find "$DST" -type f -name '.env' -delete
find "$DST" -type f -name '*.env' ! -name '*.env.example' -delete
find "$DST" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$DST" -type f -name '.DS_Store' -delete
rm -rf "$DST/bench/solutions" "$DST/bench/regress.py"

echo "context ready: $DST"
