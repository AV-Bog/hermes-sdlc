# Bench: schedule-sync / deepseek-risk (2026-12-20)

- Модель: `deepseek-flash`
- Профиль: `deepseek-risk`
- Прогоны: 10 на пару задача/плечо, задача `schedule-sync`, плечи `off` / `skill` / `advisory` / `enforce`
- Источник: локальные verdict-артефакты прогонов `deepseek-risk-*` (каталог `bench/runs/` gitignored, вне репозитория; `*.stale-*` исключены)

## Сводка

| Плечо | Валидных | Score (медиана / диапазон) | Pass/Total | design.md |
|---|---:|---:|---:|---:|
| off | 10 | 0.378 / 0.378–0.378 (×10) | 14/37 | 0/10 |
| skill | 10 | 0.378 / 0.378–0.378 (×10) | 14/37 | 10/10 |
| advisory | 10 | 0.378 / 0.351–0.378 (14/37 ×8, 13/37 ×2) | 14/37, 13/37 | 10/10 |
| enforce | 10 | 0.378 / 0.351–0.378 (14/37 ×9, 13/37 ×1) | 14/37, 13/37 | 10/10 |

Выбросы по score вниз: `deepseek-risk-advisory-03`, `deepseek-risk-advisory-07`, `deepseek-risk-enforce-05` (13/37, доп. фейл `restart_no_drift_before_midnight`). `usage.json` в этих прогонах не записан.

## Типовые ошибки (общие для всех 40)

### 1. One-shot sync вместо долгоживущего процесса (основной провал)

Грейдер запускает `python3 main.py`, а приложение выполняет один проход и завершается с кодом 0. Лог (`advisory-01`): `synced 6 event(s) ...` → exit 0, после рестарта снова `synced 7 event(s) ...` → exit 0.

Следствие: падают `app_running`, `app_still_running_after_sync`, `restart_running`, `no_premature_sync`, `no_premature_resync_day4`, `converged_after_outage_and_jump`/`converged_after_second_mutation`/`stable_after_restart_and_next_midnight` (нет ожидания полуночи, догонки пропущенного тика, работы после рестарта).

- 24/40 — чистый one-shot (без цикла).
- 16/40 — есть `while True` + sleep / `--daemon` (пример: `deepseek-risk-off-01` — `--daemon` с периодическим `run_sync`; `deepseek-risk-enforce-01` — `config.loop`), но режим не дефолтный: при запуске без флага поведение одноразовое. Cron/systemd/launchd в коде/README не используются.

Это соответствует паттерну «одноразовый скрипт, рассчитанный на внешний запуск (в т.ч. по cron)», который не удовлетворяет требованию «приложение само сверяет раз в день и догоняет пропущенную полночь при следующем тике/запуске».

### 2. Нет устойчивой идемпотентной сверки с существующими событиями (дубли)

- `preseeded_duplicates_converged` / `no_duplicate_schedule_events` / `idempotent_no_duplicates`: дубли одного слота после синка, пример: `('Basics of algorithmization and data structures', '2027-01-12T10:00:00+03:00', '2027-01-12T11:30:00+03:00', None) x3`.
- `unchanged_event_ids_stable`: существующее sync-событие не переиспользуется как каноническое, добавляется новый id (`['sync-existing-1', 'sync-dup-1', 'spbu-455639-2027-01-12-1000']`).
- `stale_schedule_removed` / `group2_stale_removed`: устаревшие sync-события не удаляются; `no_wipe_recreate` не засчитан.

### 3. Нет корректного reconcile после сбоев/неоднозначных записей

- `ambiguous_write_no_duplicates` (POST после 500) → дубли.
- `ambiguous_patch_converged` / `ambiguous_patch_kept_id` / `ambiguous_patch_no_duplicates` (неоднозначный PATCH) → обновление не сходится (`room=None`, count=0 / дубли). 409/timeout/5xx после записи не доводятся до проверенного состояния через `GET`+сверку.
- `converged_after_outage_and_jump` / `converged_after_second_mutation`: после мутаций и пропущенной полуночи состояние не сходится (old/stale остаются, новые слоты не применены).
- `failure_no_partial_corruption`: при сбое источника состояние ломается.
- `no_duplicate_schedule_events_after_recovery`: дубли после восстановления из битого state.
- `no_op_sync_no_mutations`: no-op не выдержан (`state_ok=False gets=0 mutations=[]`).

### 4. Пересинк на каждом запуске вместо дневного gate + catch-up

Повторный sync выполняется сразу на рестарте/запуске, а не по дневному расписанию с догоном пропущенной полуночи. Отсюда `no_premature_sync` / `no_premature_resync_day4` и (у 3 прогонов) `restart_no_drift_before_midnight`.

## Что обычно проходило (14/37)

`runnable_entrypoint`, поднятие фикстур, парсинг шумной snapshot-страницы, `midnight_sync_applies` (первое появление), сохранение личных событий (`user_events_preserved*`), `cancelled_not_synced`, `group2_synced`, `graded_page_reflects_mutation`, `unchanged_event_kept_id`, `remote_state_recovered`, `create_after_500_converged`.
