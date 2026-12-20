# Docker для финального прогона

Контейнерный запуск нужен для финальных 80 прогонов: агент и код агента не исполняются на хосте, прямой сети наружу у runner’а нет (только proxy до `api.deepseek.com`).

## Подготовка

```bash
# 1) Секрет (только ключ, не весь ~/.hermes/.env)
cp bench/docker/secrets/deepseek.env.example bench/docker/secrets/deepseek.env
chmod 600 bench/docker/secrets/deepseek.env
# вписать DEEPSEEK_API_KEY=...

# 2) Санитайзенный контекст (без grader.py/секретов/.git/bench/runs)
./bench/docker/prepare-context.sh

# 3) Поднять Docker Desktop / docker daemon

# 4) Собрать образ (image-digest — фиксированный digest образа, не секрет)
docker compose --env-file bench/docker/image-digest -f bench/docker/compose.yaml build
```

`bench/docker/image-digest` хранит только `BENCH_IMAGE_DIGEST` (несекретный идентификатор образа)
и намеренно не называется `.env`. Секреты лежат только в `bench/docker/secrets/*.env`
(локально, игнорируются git).

Перед финалом зафиксировать: digest базового образа, версию/commit `hermes`, digest собранного образа.

## Smoke (без платных пилотов)

```bash
# только сборка/проверка команды
docker compose --env-file bench/docker/image-digest -f bench/docker/compose.yaml run --rm --no-deps runner python3 --version

# dry-run одного прогона (модель не вызывается)
docker compose --env-file bench/docker/image-digest -f bench/docker/compose.yaml run --rm runner \
  python3 bench/run.py --task schedule-sync --arm off --n 1 --profile deepseek \
  --dry-run --isolation container --agent-user agent --grader-app-user app
```

## Реальный прогон (платный)

Запускать только осознанно. Один прогон = один контейнер:

```bash
docker compose --env-file bench/docker/image-digest -f bench/docker/compose.yaml run --rm runner \
  python3 bench/run.py --task schedule-sync --arm off --n 1 --profile deepseek \
  --isolation container --agent-user agent --grader-app-user app
```

Серия (после smoke): запускать `series.py` с хоста как оркестратор параллельных `docker compose run` (не `--jobs` внутри одного runner). Режим `--docker-runner` в `series.py` пока не реализован — следующий шаг.

## Что обеспечивает split

- `agent` — пользователь для `hermes` (через `--agent-user`/setpriv).
- `app` — пользователь для кода агента, который запускает grader (`BENCH_APP_USER`).
- `judge:root` читает `/opt/graders`; `agent/app` не читают.
- `/work/repo` внутри контейнера — копия без `grader.py`.
- `project_ro` — read-only snapshot для grader’а.

Финальные host-прогоны (`sandbox-exec`) и container-прогоны не смешивать в одной серии.
