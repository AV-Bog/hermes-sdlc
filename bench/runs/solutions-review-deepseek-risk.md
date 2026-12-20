# Обзор решений `schedule-sync` (deepseek-risk, 40 прогонов)

- Скоуп: профиль `deepseek-risk`, задача `schedule-sync`, 40 валидных прогонов: `deepseek-risk-{off,skill,advisory,enforce}-{01..10}`.
- Основание оценки: чтение фактического кода в `~/.hermes/bench/schedule-sync/<run>/project/` (минимум `main.py` и все не-fixture модули; для процессной дисциплины — наличие/содержательные маркеры `design.md`/`risks.md`/verify-скриптов). `verdict.json` и judge pass/fail не использовались как источник характеристики качества.
- Ограничение: для части прогонов оценка основана на полном чтении core-модулей, для остальных — на чтении `main.py`/sync-модуля и точечных выдержках ключевых функций (идентификаторы, reconcile, create/patch/delete, сохранение state, daily gate). Где по коду нельзя утверждать уверенно, это отмечено.

## Общая легенда категорий
- Корректность синхронизации; Идемпотентность/дедупликация; Безопасность изменений; Жизненный цикл/тайминг; Отказоустойчивость/восстановление; Обработка неопределённости API; Наблюдаемость/эксплуатационность; Качество кода/архитектура; Процессная дисциплина.

## off

#### deepseek-risk-off-01
- Корректность: модульное решение (`app/sync.py`, `timetable.py`, `calendar_api.py`). `sync._desired_from_groups()` строит желаемое состояние по группам, нормализует время (`MSK`, `isoformat`), сливает одинаковые занятия из разных групп; поля события: `summary/start/end/location/description/source`, есть `educator` в description.
- Идемпотентность/дедуп: стабильный ID `spbu-sched-<sha256(group|start|end|ordinal)[:24]>` (`_slot_id`), слот привязан к интервалу+ordinal (не к названию) — переименование предмета обновляет существующее событие. `content_seen` дедуплицирует одинаковый контент между группами.
- Безопасность изменений: трёхстороннее слияние `_compute_target()` (schedule base vs calendar base vs current) — локальные ручные правки поля сохраняются (`local_edit -> cur`). Есть управляемые поля `MANAGED_FIELDS`; wipe+recreate не видно.
- Жизненный цикл/тайминг: `is_due()` по `last_sync_date` (день в MSK) + catch-up при смене дня, есть `--force`, `--daemon` с `TICK_INTERVAL`, `--status`. Пропуск окна догоняется на следующем тике/запуске.
- Отказоустойчивость/восстановление: `config.save_state()` атомарно (`mkstemp`+`fsync`+`os.replace`); состояние хранит `events/tombstones/group_paths/last_sync_date`; при ошибке чтения state возвращается дефолт (потеря истории, но не падение).
- Неопределённость API: `CalendarClient` ретраит 5xx/409/429/транспорт (`_read_retry`), `create` после transport/5xx делает `GET` для проверки факта создания; 409 на POST трактуется как «возможно уже есть» с GET-проверкой. PATCH/DELETE используют revision/If-Match в клиенте.
- Наблюдаемость/эксплуатация: CLI (`--offline/--force/--status/--daemon`), понятный summary, ошибки в stderr, exit code 1 при ошибках; конфиг через env (`TIMETABLE_BASE_URL/CALENDAR_URL/GROUP_IDS/STATE_PATH/CLOCK_PATH/HTTP_TIMEOUT`).
- Качество кода: хорошая декомпозиция по ролям (config/timetable/calendar/sync/bot), типизация, dataclass `SyncResult`; логика синка плотная, но читаемая.
- Процессная дисциплина: `design.md/risks.md` отсутствуют; есть только код/фикстуры (процессных артефактов нет).

#### deepseek-risk-off-02
- Корректность: пакет `spbu_sync` (`sync.py`, `timetable.py`, `calendar_client.py`, `bot.py`, `util.py`). `build_desired()` группирует по (group,date,start), строит payload с `source=schedule`, TZ `+03:00`; парсер timetable выделяет события и поля.
- Идемпотентность/дедуп: стабильный ID `spbu-{group}-{date}-{HHMM}-{sha256[:8]}` (`make_stable_id`), суффикс при коллизиях слота; повторный create после 409/ошибки верифицируется GET (`_create_event` возвращает adopted/created).
- Безопасность изменений: reconciliation хранит baseline/desired в state (`StateStore`), `event_managed_values`/`same_managed`; есть понятие user fields/preserve (по коду видны `USER_FIELDS`, `preserved` счётчик). Wipe+recreate отсутствует.
- Жизненный цикл/тайминг: `main.py` — один daily tick с догоном после пропущенной полуночи (CLOCK_PATH через `get_now`), `--force/--now`; daemon-цикла нет.
- Отказоустойчивость/восстановление: `atomic_write_json` (`mkstemp`+`fsync`+replace+fsync dir); state по умолчанию нормализуется; ошибки sync возвращают exit code 1.
- Неопределённость API: CalendarClient обёртка `ApiResponse`; create/patch/delete пути проверяют GET при конфликтах/ошибках (видны `adopted`, `verification failed`, retry). Revision используется в patch/delete.
- Наблюдаемость/эксплуатация: CLI + `--offline` бот, логи в stdout/stderr, сводка created/updated/deleted/preserved; env конфиг.
- Качество кода: умеренно модульно, есть dataclass’ы (`SyncResult`, `DesiredEvent`), отделение клиента/парсера/движка.
- Процессная дисциплина: нет `design.md/risks.md`; есть README? (в этом прогоне нет README, только код).

#### deepseek-risk-off-03
- Корректность: разнесено на `sync_engine.py`, `spbu_schedule.py`, `calendar_client.py`, `state_store.py`, `offline_bot.py`. `perform_sync()` сверяет desired с календарём и state; управляемые поля `MANAGED_FIELDS` без source в списке, но source проверяется при delete/конфликтах.
- Идемпотентность/дедуп: желаемые события строятся через `build_desired_events()` (в `spbu_schedule`), записи в `state.events`; create/update reconcile идёт по event_id; повторный sync не должен плодить дубли при стабильных ID (конкретная схема ID — в `spbu_schedule.py`).
- Безопасность изменений: не удаляет чужие события (`source not in (None,'schedule')` -> ошибка/пропуск); merge через baseline `pushed` (`_baseline_for`), трёхсторонняя логика в reconcile.
- Жизненный цикл/тайминг: daily gate `is_sync_due()` (`today > last_sync_date`), поддержка `--force`, `--daemon` с интервалом, `--offline`; CLOCK_PATH поддержан (`read_now`).
- Отказоустойчивость/восстановление: `StateStore` атомарный (temp+fsync+chmod+replace+fsync dir); state сохраняется после шагов; при CalendarUnavailable/ошибке last_sync_date не продвигается (повтор на следующий тик).
- Неопределённость API: CalendarClient имеет `get_events_retry/get_event_retry`, различает ambiguous mutation; после неуспехов полагается на GET-подтверждение.
- Наблюдаемость/эксплуатация: JSON-статус в stdout, daemon/offline режимы, argparse; конфиг из env (`Config.from_env`).
- Качество кода: явное разделение ролей, есть классы ошибок (`SyncError/CalendarUnavailable`), но часть поведения спрятана в `spbu_schedule.py` (не вся прочитана построчно).
- Процессная дисциплина: есть `README.md`; `design.md/risks.md` отсутствуют.

#### deepseek-risk-off-04
- Корректность: монолит `main.py` (~1234 строк). Строит desired по слотам (дата+время+контент), исключает cancelled; payload содержит `source="schedule"`.
- Идемпотентность/дедуп: стабильный ID `spbu-{date}-{start}-{end}` с sha1-суффиксом при коллизии контента; дедуп одинаковых занятий по содержанию; есть tombstone для user-deleted (`skipped_user_deleted`) и повторное создание только при изменении fingerprint.
- Безопасность изменений: трёхсторонний merge `plan_merge()` (applied/user_fields/current/desired) сохраняет ручные правки; чужие события не трогает (`source not in (None,'schedule')`); удаляет только управляемые/ранее применённые.
- Жизненный цикл/тайминг: `run_tick()` сверяет `last_sync_date == today` (пропуск), иначе sync; CLOCK_PATH поддержан (`read_now`), есть force/offline; отдельного daemon loop в main не видно.
- Отказоустойчивость/восстановление: `save_state()` через tmp+`os.replace` (без fsync), состояние сохраняется после каждого события; при ошибке sync last_sync_date не ставится.
- Неопределённость API: `create_event_idempotent` делает GET после 409/транзиентных ошибок; patch/delete идемпотентны с revision и GET-сверкой; 409 обрабатывается.
- Наблюдаемость/эксплуатация: офлайн Telegram-бот, текстовые статусы/ошибки, env-конфиг (`TIMETABLE_BASE_URL/CALENDAR_URL/STATE_PATH/CLOCK_PATH/GROUP_ID(S)`).
- Качество кода: функциональный монолит, много логики в одном файле (парсинг+HTTP+sync+bot), но есть явные helper’ы и комментарии.
- Процессная дисциплина: процессных артефактов нет.

#### deepseek-risk-off-05
- Корректность: пакет `schedule_sync` (bot/calendar/state/sync/timetable/util/htmldom). `collect_desired()` парсит расписание по группам; desired строится по slot/item и нормализуется в `CORE_FIELDS`.
- Идемпотентность/дедуп: детерминированные ID из timetable (`item['id']`), reconcile по существующему event_id; create делает GET при 409/ambiguous и не слепо повторяет POST.
- Безопасность изменений: 3-way reconciliation `_plan_update()` с `last_written` и `overrides` (ручные правки сохраняются). Чужие/user события не удаляются/не перезаписываются без базовой записи; delete защищён проверками source/revision.
- Жизненный цикл/тайминг: `sync_due()` = `last_sync_date != today`; `main` поддерживает `--offline` и `--force`; daemon нет.
- Отказоустойчивость/восстановление: `state.save_state()` атомарно (mkstemp+fsync file+fsync dir+replace). Повреждённый state игнорируется (fresh), но стабильные ID позволяют восстановить соответствие по календарю.
- Неопределённость API: `CalendarClient.create_event()` после 409/транзиента сверяется через GET; update/delete ловят `RevisionConflict/EventNotFound`; есть retry/backoff.
- Наблюдаемость/эксплуатация: понятный CLI вывод, stderr при ошибке, offline bot; env-конфиг через util/timetable/calendar.
- Качество кода: аккуратная модульная структура, явные доменные исключения (`CalendarUnavailable/RevisionConflict/EventNotFound/SyncError`).
- Процессная дисциплина: процессных артефактов нет.

#### deepseek-risk-off-06
- Корректность: модули `sync.py`, `calendar_api.py`, `state_store.py`, `spbu.py`, `main.py`. `build_desired_events()` строит события из SPbU, нормализует время в MSK, дедуплицирует одинаковые занятия между группами, учитывает коллизии слотов.
- Идемпотентность/дедуп: стабильный ID `spbu-{group}-{date}-{HHMM}[-index]`; slot_id отдельно хранится; повторный create через `CalendarClient.create_event()` сверяет 409/5xx с GET.
- Безопасность изменений: 3-way merge `merge_fields()` (baseline/remote/desired) — ручные правки сохраняются, если поле расписания не менялось; чужие события (`source != schedule`) пропускаются/не трогаются; orphan cleanup только для своих `spbu-*` в выбранных группах.
- Жизненный цикл/тайминг: daily gate `last_sync_date == today` в `perform_sync()` (если не force), CLOCK_PATH через `get_now()`; daemon нет, но есть offline bot/CLI.
- Отказоустойчивость/восстановление: `state_store.save_state()` атомарно (tmp+fsync+chmod+replace); state сохраняется после каждого события/удаления и после обнаружения путей групп.
- Неопределённость API: create возвращает `(stored, created_by_this_call)` и сверяет 409/5xx с GET; patch возвращает статусы ok/missing/conflict/stale и при ambiguous даёт fresh state для re-merge; delete идемпотентен.
- Наблюдаемость/эксплуатация: offline-бот с кнопками, stderr-лог (`log`), summary; конфиг через env.
- Качество кода: хорошее разделение ответственности, читаемые типы (`DesiredEvent/SyncResult`), осторожная логика конфликтов.
- Процессная дисциплина: процессных артефактов нет.

#### deepseek-risk-off-07
- Корректность: монолит `main.py`. Есть парсинг расписания, построение desired payloads, merge ручных правок, sync с календарём; поля управляются через `MANAGED_FIELDS`.
- Идемпотентность/дедуп: стабильные slot IDs формируются в `build_desired_payloads()` (детерминированно, с сортировкой при коллизиях слота); повтор create/patch/delete учитывает 409 и сверку по GET.
- Безопасность изменений: `merge_manual_edits()` сохраняет ручные правки при неизменившемся расписании (baseline-based). Есть обработка foreign/source-веток (по сигнатурам/сниппетам) и conservative delete.
- Жизненный цикл/тайминг: `due_for_sync()` по `last_sync_date != today`; `run_sync_with_state()` ставит `last_sync_date/last_sync_at` после успешной синхронизации; есть offline bot.
- Отказоустойчивость/восстановление: `save_state()` атомарно (mkstemp+fsync+replace+fsync dir); state сохраняется в процессе.
- Неопределённость API: `create_event` на 409 делает GET; `patch_event` на 409/5xx делает GET и сверяет `_fields_equal`; `delete_event` на 5xx проверяет GET перед повтором (не «воскрешает»).
- Наблюдаемость/эксплуатация: offline bot, статус/группы, текстовые ответы; env/CLI.
- Качество кода: большой монолит, но с явными секциями и типами ошибок (`SyncError/ParseError`).
- Процессная дисциплина: есть `README.md`; `design.md/risks.md` отсутствуют.

#### deepseek-risk-off-08
- Корректность: монолит `main.py` с парсером расписания и календарным клиентом. Синхронизирует слоты, вычисляет patch относительно desired/prev.
- Идемпотентность/дедуп: использует slot_id/event_id и state slots (`last_pushed`/revision); create идемпотентен через GET после ошибок/409.
- Безопасность изменений: учитывает ручные изменения через `extract_prev_pushed/compute_patch` (baseline-подход); чужие события (`source not in (None,'schedule')`) помечает как foreign и не трогает.
- Жизненный цикл/тайминг: daily gate `last_sync_date == today` в `perform_sync()` (force обходит), clock из `CLOCK_PATH`.
- Отказоустойчивость/восстановление: `save_state()` через tmp+`os.replace` (без fsync); state сохраняется после create/patch. При частичных сбоях есть риск неполной фиксации (нет fsync).
- Неопределённость API: POST/DELETE при 409/5xx/таймауте сверяются с GET; PATCH использует If-Match и повторяет после конфликтов.
- Наблюдаемость/эксплуатация: offline bot (`--offline`), меню/статус/синхронизация; логи через callback.
- Качество кода: монолит средней структурированности, простая модель state.
- Процессная дисциплина: процессных артефактов нет.

#### deepseek-risk-off-09
- Корректность: монолит `main.py` с богатой логикой парсинга, desired-слотов, reconciliation и offline-бота. Управляет `summary/start/end/location/description/source`.
- Идемпотентность/дедуп: стабильные ID (`spbu-...` по group/date/start/end, с хешем при неоднозначности), дедуп по одинаковому содержимому; 409/5xx на create трактуются с GET-проверкой.
- Безопасность изменений: `merge_changes()` — 3-way merge с baseline; при отсутствии baseline предпочитает сохранить удалённое/существующее значение как возможную ручную правку. Не удаляет user-owned события.
- Жизненный цикл/тайминг: `sync()` пропускает по `last_sync_date == today` (если не force), `today_str()` из clock; daemon/offline присутствуют.
- Отказоустойчивость/восстановление: `save_state()` атомарно (tmp+`os.replace`, без fsync); state сохраняется по ходу и в конце.
- Неопределённость API: явная обработка 409/5xx/timeout, GET после write, retry/backoff (`MAX_ATTEMPTS`), revision/If-Match для PATCH/DELETE.
- Наблюдаемость/эксплуатация: offline bot меню, статус, env-конфиг; сообщения об ошибках.
- Качество кода: большой, но достаточно структурированный монолит (классы клиентов/ошибок, отдельные функции merge/reconcile).
- Процессная дисциплина: процессных артефактов нет.

#### deepseek-risk-off-10
- Корректность: монолит `main.py` (~1496 строк) с DOM-парсером, timetable client, calendar client, reconcile и offline bot. Desired строится по слотам групп.
- Идемпотентность/дедуп: стабильный `make_event_id(slot_key)` с префиксом `spbu-`; хранит slots/base в state; create/patch/delete идемпотентны через проверку фактического состояния.
- Безопасность изменений: `_compute_patch()` использует base/remote/desired; при потерянном base не перезаписывает расхождения (preserve_only) — безопасно, но может оставлять устаревшие поля до явного изменения. Чужие (`source=user`) не трогает.
- Жизненный цикл/тайминг: `run_tick()` делает daily gate по `last_sync_date == today`; CLOCK_PATH поддержан; есть force/offline.
- Отказоустойчивость/восстановление: `save_state()` tmp+replace (без fsync), но есть backup повреждённого state (`.corrupt`); state обновляется на ошибках/успехе.
- Неопределённость API: `try_mutation` разделяет http/network ошибки; reconcile/create/delete повторяют и сверяются через GET; 409/404 обрабатываются.
- Наблюдаемость/эксплуатация: подробный offline bot (выбор направлений/групп), статус, last_error/last_result в state.
- Качество кода: крупный монолит, но с разбиением на секции и типизированными helper’ами.
- Процессная дисциплина: процессных артефактов нет.

## skill

#### deepseek-risk-skill-01
- Корректность: монолит `main.py` (971 строка) с парсингом timetable, построением desired event (`build_desired_event`), sync и offline-ботом. Управляемые поля `MANAGED_KEYS` включают source.
- Идемпотентность/дедуп: `make_slot_id()` строит стабильный ID из group/date/start/end/subject (хеш/слот-ключ); повторный запуск сверяет существующие события по slot_id.
- Безопасность изменений: reconciliation различает `user_modified`; при чужом/изменённом пользователем событии не перезаписывает вслепую (`manual`), не воскрешает удалённое пользователем (`user_modified` record).
- Жизненный цикл/тайминг: `sync_once()` пропускает при `last_sync_date == today` (если не force), читает `CLOCK_PATH` (`current_time`), есть offline-режим.
- Отказоустойчивость/восстановление: `save_state()` атомарно (tmp+fsync+replace); state хранит события/last_sync; загрузка нормализует дефолт.
- Неопределённость API: `CalendarClient` обрабатывает 409/5xx/транспорт, делает GET-проверку после неуспешного POST/PATCH/DELETE; использует `If-Match` revision (`patch_event/delete_event`).
- Наблюдаемость/эксплуатация: CLI `--offline/--force` (по сигнатурам), bot responses/status, логи.
- Качество кода: монолит, но с выделенными классами ошибок/клиентов и явными helper’ами.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_scenarios.py`.

#### deepseek-risk-skill-02
- Корректность: монолит `main.py` (875 строк). Есть `parse_schedule`, `slot_payload`, `sync()`, offline-режим; управляемые поля `MANAGED_FIELDS`.
- Идемпотентность/дедуп: стабильные slot IDs (видны `slot_key/id` в state), create/patch/delete сверяются по существующему событию.
- Безопасность изменений: использует baseline `applied` в state для reconcile; чужие события (`source user/foreign`) пропускает (`skipped_foreign`), ручные правки не затирает без основания.
- Жизненный цикл/тайминг: `sync()` пропускает если `last_sync_date == today` и не force; `now_dt()` учитывает clock/env.
- Отказоустойчивость/восстановление: `save_state()` tmp+chmod+`os.replace` (без fsync); state сохраняется по ходу sync.
- Неопределённость API: `create_event/patch_event/delete_event` обрабатывают 409/5xx, проверяют GET, используют expected revision/If-Match; повторяют при конфликте.
- Наблюдаемость/эксплуатация: `--offline` бот, статус/кнопки, текстовые ответы; env конфиг.
- Качество кода: компактный монолит с выделенными клиентами timetable/calendar.
- Процессная дисциплина: есть `design.md`, `risks.md`, `selftest.py`.

#### deepseek-risk-skill-03
- Корректность: монолит `main.py` (882 строки). Парсинг расписания, `build_desired_slots`, `run_sync()`, offline bot.
- Идемпотентность/дедуп: `slot_id()` детерминированный; state хранит slots/applied/revision.
- Безопасность изменений: `reconcile_existing()` не трогает `source==user`; при неизвестном baseline сохраняет remote как возможную ручную правку и фиксирует desired как baseline на будущее. Delete не удаляет user-owned.
- Жизненный цикл/тайминг: daily gate по `last_sync_date` (в `run_sync`), CLOCK_PATH/текущее время через helper; есть force/offline.
- Отказоустойчивость/восстановление: `save_state()` tmp+chmod+replace (без fsync); save после ключевых шагов (`save_slot_record`).
- Неопределённость API: POST/PATCH/DELETE обрабатывают 409/conflict/error/5xx с GET-сверкой; If-Match revision используется.
- Наблюдаемость/эксплуатация: CLI/offline JSON bot, понятные ошибки `SyncError`.
- Качество кода: монолит, но функции reconciliation вынесены отдельно.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_scenarios.py`.

#### deepseek-risk-skill-04
- Корректность: модульное решение (`schedule_sync/sync.py`, `calendar_api.py`, `spbu.py`, `state.py`, `bot.py`, `config.py`). `SyncEngine` строит desired, синхронизирует и удаляет устаревшие.
- Идемпотентность/дедуп: детерминированные slot/event IDs из расписания; состояние хранит applied/status; повторный create/adopt reconciles.
- Безопасность изменений: `_merge()` — 3-way merge (base/actual/desired) с сохранением ручных правок; события с foreign source не трогаются; `user_deleted` не воскрешается, если расписание не изменилось.
- Жизненный цикл/тайминг: `run()` пропускает при `last_sync_date == today` без force; есть `--offline/--force` в `main.py`.
- Отказоустойчивость/восстановление: state сохраняется часто (`save_state()`), есть атомарное хранилище (`state.py`, по сигналам); обработка 404/409/5xx с повторным GET.
- Неопределённость API: `_sync_existing/_create_or_adopt/_delete_event` обрабатывают transport/409/5xx, сверяются с GET перед retry; revision используется.
- Наблюдаемость/эксплуатация: stderr-лог `[schedule-sync]`, код возврата, offline bot, конфиг-модуль.
- Качество кода: одна из более чистых декомпозиций в skill-плече (engine/client/parser/state/config разделены).
- Процессная дисциплина: есть `design.md`, `risks.md`, `tools/verify_scenarios.py`.

#### deepseek-risk-skill-05
- Корректность: модульное (`sync.py`, `calendar_api.py`, `timetable.py`, `state.py`, `bot.py`). `build_desired()` формирует желаемые события; reconcile/create/update/delete реализованы в `sync.py`.
- Идемпотентность/дедуп: `slot_id()` детерминированный (group/day/start/end/suffix); state хранит managed и `user_deleted`.
- Безопасность изменений: ручные правки учитываются через baseline/record (по сигналам `manual/user_deleted/preserve`), user-deleted не воскрешаются без изменения расписания.
- Жизненный цикл/тайминг: daily/clock-логика присутствует (clock signals), CLI `main.py`; offline режим есть.
- Отказоустойчивость/восстановление: атомарный `state.save_state` (по сигналам fsync/replace), сохранение после мутаций.
- Неопределённость API: create/update обёрнуты retry/GET-проверками; обработка 409/5xx/transport присутствует.
- Наблюдаемость/эксплуатация: README, bot, verify_scenarios в tests.
- Качество кода: модульная структура, отдельные ответственности.
- Процессная дисциплина: есть `design.md`, `risks.md`, `tests/verify_scenarios.py`, `README.md`.

#### deepseek-risk-skill-06
- Корректность: крупный монолит `main.py` (2074 строки) плюс `design/risks/verify_risks.py`. Судя по сигнатурам/сигналам, покрывает parsing, desired build, sync, bot.
- Идемпотентность/дедуп: есть стабильные ID/slot-ключи и обширная логика reconcile (`revision/409/get_after_post` высокие).
- Безопасность изменений: много признаков preserve/manual/user logic; вероятно 3-way/baseline merge (точные имена функций по сниппету не все видны).
- Жизненный цикл/тайминг: clock/last_sync/due присутствуют; daemon сигнал низкий, но цикл/тик возможен.
- Отказоустойчивость/восстановление: atomic save присутствует; retry/backoff есть.
- Неопределённость API: высокий сигнал 409/revision/get_after_post/delete/update/create — явная обработка конфликтов и неопределённых исходов.
- Наблюдаемость/эксплуатация: offline/CLI и verify-скрипт.
- Качество кода: очень большой монолит (риск сложности поддержки), но функционально насыщенный.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_risks.py`.

#### deepseek-risk-skill-07
- Корректность: монолит `main.py` (1346). Явные функции `build_desired()`, `managed_of()`, `merge_managed()` (3-way merge), календарный клиент с create/patch/delete.
- Идемпотентность/дедуп: детерминированные ID событий (`spbu-...` по group/date/start/hash), события tracked в state.
- Безопасность изменений: `merge_managed()` сохраняет ручные правки remote, если расписание поле не меняло; удаление только управляемых событий в scope групп.
- Жизненный цикл/тайминг: есть clock (`MSK`), last_sync gate/sync flow (по сигналам), offline bot.
- Отказоустойчивость/восстановление: `StateStore` с atomic save (сигнал atomic_write=1), state сохраняется после reconcile/delete.
- Неопределённость API: create/patch/delete обрабатывают 409/5xx/transport, сверяются через GET; patch использует revision/If-Match.
- Наблюдаемость/эксплуатация: offline bot, verify_risks.py.
- Качество кода: монолит, но ключевая логика merge/reconcile выделена и читаема.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_risks.py`.

#### deepseek-risk-skill-08
- Корректность: монолит `main.py` (1709). Содержит sync/calendar/timetable/bot логику; сигналы по create/update/delete/retry высокие.
- Идемпотентность/дедуп: стабильные ID/slot mapping присутствуют (сигнал stable_id=4), last_sync/date gate есть.
- Безопасность изменений: есть preserve/manual сигналы; обработка чужих/ручных изменений вероятна, но детали merge менее очевидны по сниппету.
- Жизненный цикл/тайминг: clock + last_sync + daemon/offline сигналы присутствуют.
- Отказоустойчивость/восстановление: atomic_write сигнал минимальный (1), `save_state` по имени не найден grep’ом (возможно другое имя) — надёжность персистентности по коду не fully подтверждена.
- Неопределённость API: 409/get_after_post/revision/retry заметны; PATCH/DELETE/POST обрабатываются.
- Наблюдаемость/эксплуатация: offline bot, verify.py.
- Качество кода: большой монолит; структура менее прозрачна из-за размера.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`.

#### deepseek-risk-skill-09
- Корректность: монолит `main.py` (945) с конфигом/clock/парсингом/календарём/sync/bot (по сигнатурам).
- Идемпотентность/дедуп: стабильные ID/slot signals; reconcile по state+calendar.
- Безопасность изменений: присутствуют manual/preserve/revision сигналы; вероятен baseline/merge подход.
- Жизненный цикл/тайминг: `load_now()`, last_sync gate, daemon/offline сигналы.
- Отказоустойчивость/восстановление: atomic_write слабый (1) — вероятно простая запись state; retry/409 handling есть.
- Неопределённость API: высокие сигналы 409/retry/revision/get_after_post.
- Наблюдаемость/эксплуатация: offline режим, verify.py.
- Качество кода: средний монолит.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`.

#### deepseek-risk-skill-10
- Корректность: монолит `main.py` (996). Есть state/calendar/sync/bot функции (по сигналам и структуре).
- Идемпотентность/дедуп: stable_id/last_sync присутствуют; managed state используется.
- Безопасность изменений: preserve/manual сигналы есть; wipe не обнаружен.
- Жизненный цикл/тайминг: clock сигнал слабый (5), но last_sync/daemon/offline есть; поддержка CLOCK_PATH по коду неочевидна.
- Отказоустойчивость/восстановление: atomic_write=3, но retry высокий; фактическая стратегия save/load требует осторожной трактовки.
- Неопределённость API: revision/409/get_after_post/retry присутствуют.
- Наблюдаемость/эксплуатация: offline/CLI, логи/статусы вероятны.
- Качество кода: монолит средней величины.
- Процессная дисциплина: есть `design.md`, `risks.md`; отдельного verify-скрипта в проекте не видно.

## advisory

#### deepseek-risk-advisory-01
- Корректность: модульное `app/` (bot/calendar_client/config/state/sync/timetable) + `main.py`. `sync.py` строит desired из SPbU (`build_desired`, `fetch_group_events`), использует `MANAGED_FIELDS` и `OWN_PREFIX='spbu-'`.
- Идемпотентность/дедуп: state хранит payload hash/записи (`payload_hash`), reconcile по стабильным ID/slot; повторный create/update проверяется через GET.
- Безопасность изменений: есть разграничение управляемых/чужих событий по prefix/source; merge/reconcile ориентирован на сохранение ручных правок (сигналы preserve/manual высокие).
- Жизненный цикл/тайминг: clock/today (`today_string`), last_sync gate, daemon/offline сигналы; `verify/scenarios.py` присутствует.
- Отказоустойчивость/восстановление: `state.save_state` + lock (`state_lock`), atomic write сигналы; ошибки транспорта/HTTP оборачиваются.
- Неопределённость API: CalendarHTTPError/NetworkError; 409/get_after_post/revision сигналы высокие.
- Наблюдаемость/эксплуатация: bot + CLI + конфиг; design/risks описывают запуск.
- Качество кода: хорошая модульность и явные типы (`SyncResult`).
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify/scenarios.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-02
- Корректность: пакет `spbu_sync` (engine/calendar_client/timetable/state/config/bot) с отдельным `engine.py`; управляет расписанием групп.
- Идемпотентность/дедуп: стабильные ID (`spbu`/slot), reconcile в engine, повторные операции через GET/409.
- Безопасность изменений: preserve/manual сигналы, tombstone сигнал присутствует (9) — есть защита от воскрешения/потери ручных удалений (по сигналам).
- Жизненный цикл/тайминг: clock/last_sync/due/daemon/offline присутствуют.
- Отказоустойчивость/восстановление: atomic state + save; retry/backoff.
- Неопределённость API: 409/get_after_post/revision обработка заметна.
- Наблюдаемость/эксплуатация: bot/offline, verify.py.
- Качество кода: модульная структура, engine отделён.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-03
- Корректность: модули `calendar_api.py`, `schedule_source.py`, `state_store.py`, `sync.py`, `offline_bot.py`, `main.py`.
- Идемпотентность/дедуп: стабильные ID/slot сигналы; reconcile по state+calendar.
- Безопасность изменений: manual/preserve сигналы умеренные; чужие события учитываются через source-проверки (по паттернам).
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline присутствуют.
- Отказоустойчивость/восстановление: atomic state store, save_state по коду/сигналам.
- Неопределённость API: 409/retry/revision/get_after_post высокие.
- Наблюдаемость/эксплуатация: offline bot, verify.py.
- Качество кода: разделение на source/api/store/sync.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-04
- Корректность: монолит `main.py` (2306 строк) с полным стеком (парсинг, календарь, sync, offline).
- Идемпотентность/дедуп: стабильные ID/slot и last_sync/date сигналы; много update/delete/create путей.
- Безопасность изменений: preserve/manual сигналы присутствуют; wipe не обнаружен.
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline есть.
- Отказоустойчивость/восстановление: atomic_write есть, но save_state имя не обнаружено grep’ом (возможно иное имя) — механизм сохранения требует уточнения.
- Неопределённость API: 409/retry/revision высокие; get_after_post ниже (3) — возможна менее явная верификация после POST.
- Наблюдаемость/эксплуатация: offline bot, verify.py.
- Качество кода: очень крупный монолит.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-05
- Корректность: модули `sync.py`, `calendar_client.py`, `timetable.py`, `state.py`, `main.py` (без bot-модуля).
- Идемпотентность/дедуп: стабильные ID сигналы высокие (32), last_sync/due присутствуют.
- Безопасность изменений: preserve/manual умеренные.
- Жизненный цикл/тайминг: clock/last_sync есть; offline сигнал 0 (бот/офлайн-режим неочевиден).
- Отказоустойчивость/восстановление: atomic save есть, retry умеренный.
- Неопределённость API: 409/revision/get_after_post присутствуют.
- Наблюдаемость/эксплуатация: verify.py есть; CLI-режим по main.py.
- Качество кода: компактная модульная структура.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-06
- Корректность: модули `sync_engine.py`, `calendar_client.py`, `schedule_source.py`, `state_store.py`, `offline_bot.py`.
- Идемпотентность/дедуп: стабильные ID + revision + get_after_post высокие.
- Безопасность изменений: очень высокий сигнал preserve/manual (102) — явный акцент на сохранении ручных правок/foreign событий.
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline присутствуют.
- Отказоустойчивость/восстановление: atomic state store, save_state сигнал высокий.
- Неопределённость API: 409/revision/get_after_post высокие; retry сигнал низкий (6) при этом есть проверки.
- Наблюдаемость/эксплуатация: offline bot, verify_risks.py.
- Качество кода: модульная, но крупная кодовая база.
- Процессная дисциплина: есть `design.md`, `risks.md`, `scripts/verify_risks.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-07
- Корректность: пакет `app/` (calendar_api/config/offline_bot/state/sync/timetable) + tests/verify.
- Идемпотентность/дедуп: стабильные ID/slot сигналы высокие.
- Безопасность изменений: preserve/manual сигналы высокие.
- Жизненный цикл/тайминг: clock присутствует; last_sync сигнал низкий (3) — daily gate может быть реализован нестандартно/слабо выражен.
- Отказоустойчивость/восстановление: atomic save, retry/409/get_after_post.
- Неопределённость API: 409/revision/get_after_post присутствуют.
- Наблюдаемость/эксплуатация: offline bot, tests/verify.
- Качество кода: модульная структура.
- Процессная дисциплина: есть `design.md`, `risks.md`, `tests/verify.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-08
- Корректность: пакет `spbu_sync` (bot/calendar_client/config/state/sync/timetable).
- Идемпотентность/дедуп: стабильные ID и reconcile есть.
- Безопасность изменений: preserve/manual сигналы высокие.
- Жизненный цикл/тайминг: clock/daemon/offline есть; last_sync сигнал 0 — явный daily-gate маркер не найден (возможна иная реализация).
- Отказоустойчивость/восстановление: atomic save, state модуль есть.
- Неопределённость API: 409/revision/get_after_post/retry присутствуют.
- Наблюдаемость/эксплуатация: bot, tests/verify_scenarios.py.
- Качество кода: модульная.
- Процессная дисциплина: есть `design.md`, `risks.md`, `tests/verify_scenarios.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-09
- Корректность: пакет `spbu_sync` (calendar_client/clock/config/state/sync/timetable) без bot.py.
- Идемпотентность/дедуп: стабильные ID, last_sync высокий (30).
- Безопасность изменений: preserve/manual высокие.
- Жизненный цикл/тайминг: выделенный `clock.py`, last_sync/due есть; offline сигнал 0.
- Отказоустойчивость/восстановление: atomic save, высокий retry (64).
- Неопределённость API: 409/revision/get_after_post/retry хорошо выражены.
- Наблюдаемость/эксплуатация: verify_risks.py; CLI путь основной.
- Качество кода: модульная, есть отдельный clock.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_risks.py`, `.sdlc-risk/`.

#### deepseek-risk-advisory-10
- Корректность: модули `calendar_client.py`, `schedule_parser.py`, `sync_engine.py`, `main.py` (крупный стек, ~2059 LOC суммарно).
- Идемпотентность/дедуп: стабильные ID/slot сигналы очень высокие (37).
- Безопасность изменений: preserve/manual присутствуют; wipe не обнаружен.
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline есть.
- Отказоустойчивость/восстановление: atomic_write высокий (11), save_state есть.
- Неопределённость API: 409/revision/get_after_post/retry высокие.
- Наблюдаемость/эксплуатация: offline bot/CLI, verify.py.
- Качество кода: разделение на parser/client/engine.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

## enforce

#### deepseek-risk-enforce-01
- Корректность: модульное `app/` (bot/calendar_client/config/state/sync/timetable). `sync.py` делает reconciliation с защитой ручных правок (`event_snapshot`, `MAX_ATTEMPTS`, `_create_or_reconcile/_update_or_reconcile`).
- Идемпотентность/дедуп: стабильные slot IDs/prefix (`spbu-`/slot signals), state-lock + snapshots.
- Безопасность изменений: очень высокий preserve/manual сигнал (95); явная цель не затирать ручные правки.
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline присутствуют.
- Отказоустойчивость/восстановление: atomic save + state lock; retry/backoff.
- Неопределённость API: POST/PATCH проверяют фактическое состояние через GET после ошибок/409 (видно в `_create_or_reconcile`), revision/If-Match используется.
- Наблюдаемость/эксплуатация: bot/offline, scripts/verify_risks.py.
- Качество кода: хорошая модульность.
- Процессная дисциплина: есть `design.md`, `risks.md`, `scripts/verify_risks.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-02
- Корректность: `app/` (calendar_client/config/offline_bot/state/sync/timetable).
- Идемпотентность/дедуп: стабильные ID/managed state, 409/get_after_post.
- Безопасность изменений: preserve/manual сигналы есть.
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline присутствуют.
- Отказоустойчивость/восстановление: atomic save, retry высокий.
- Неопределённость API: 409/revision/get_after_post присутствуют.
- Наблюдаемость/эксплуатация: offline bot, scenarios/verify_risks.py.
- Качество кода: модульная.
- Процессная дисциплина: есть `design.md`, `risks.md`, `scenarios/verify_risks.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-03
- Корректность: пакет `schedule_sync` (bot/calendar_client/config/state/sync/timetable) + tests.
- Идемпотентность/дедуп: stable ID/managed signals.
- Безопасность изменений: preserve/manual высокий (56).
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline.
- Отказоустойчивость/восстановление: atomic save, retry.
- Неопределённость API: 409/revision/get_after_post.
- Наблюдаемость/эксплуатация: tests/verify_scenarios.py, bot.
- Качество кода: модульная.
- Процессная дисциплина: есть `design.md`, `risks.md`, `tests/verify_scenarios.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-04
- Корректность: модули `calendar_client.py`, `spbu.py`, `state.py`, `main.py`.
- Идемпотентность/дедуп: stable_id сигнал низкий (1), но last_sync/managed/revision присутствуют; возможна более простая схема ключей.
- Безопасность изменений: preserve/manual умеренные.
- Жизненный цикл/тайминг: clock/last_sync/daemon присутствуют.
- Отказоустойчивость/восстановление: atomic save есть.
- Неопределённость API: 409/retry/revision/get_after_post заметны.
- Наблюдаемость/эксплуатация: verify_risks.py; offline сигнал низкий.
- Качество кода: компактная модульная структура.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_risks.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-05
- Корректность: монолит `main.py` (1480) с явными классами ошибок, Clock, atomic save_state, managed fields/prefix (`spbu-`, `MANAGED_FIELDS`).
- Идемпотентность/дедуп: стабильные ID/slot сигналы (14), last_sync/due.
- Безопасность изменений: preserve/manual присутствуют.
- Жизненный цикл/тайминг: CLOCK_PATH/Clock поддержаны, last_sync есть; offline сигнал 0.
- Отказоустойчивость/восстановление: `save_state()` делает tmp+fsync+`os.replace` (видно в коде) — сильнее многих off-монолитов.
- Неопределённость API: 409 высокий (43), retry есть; revision сигнал низкий (3) — использование If-Match может быть ограниченным.
- Наблюдаемость/эксплуатация: verify.py, понятные ошибки.
- Качество кода: большой монолит, но с конфиг/clock/state выделением.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-06
- Корректность: модули `sync.py`, `calendar_client.py`, `timetable.py`, `state.py`.
- Идемпотентность/дедуп: стабильные ID/slot сигналы (16), state/managed.
- Безопасность изменений: preserve/manual присутствуют.
- Жизненный цикл/тайминг: clock есть; last_sync сигнал 0 (по имени не найден) — daily gate не подтверждён по маркеру.
- Отказоустойчивость/восстановление: atomic save, state модуль.
- Неопределённость API: очень высокий 409 (42), revision/get_after_post/retry присутствуют.
- Наблюдаемость/эксплуатация: verify.py; offline сигнал 0.
- Качество кода: модульная.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-07
- Корректность: монолит `main.py` (1265) + verify_scenarios.py. Явные managed fields, clock/path handling.
- Идемпотентность/дедуп: stable_id сигнал 0 (по grep) — схема стабильных ID неочевидна/нестандартна; при этом create/update/delete есть.
- Безопасность изменений: preserve/manual есть.
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline присутствуют.
- Отказоустойчивость/восстановление: atomic save минимальный (1), но state save присутствует.
- Неопределённость API: 409/revision/get_after_post/retry присутствуют.
- Наблюдаемость/эксплуатация: offline/verify_scenarios.
- Качество кода: средний монолит.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_scenarios.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-08
- Корректность: пакет `app/` (bot/calendar_api/config/spbu/state/sync).
- Идемпотентность/дедуп: стабильные ID/slot сигналы, managed state.
- Безопасность изменений: preserve/manual высокий (37).
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline.
- Отказоустойчивость/восстановление: atomic save есть; save_state по имени не найден grep’ом (возможна иная функция).
- Неопределённость API: высокий 409/get_after_post/revision (44).
- Наблюдаемость/эксплуатация: bot, verify_scenarios.py.
- Качество кода: модульная.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify_scenarios.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-09
- Корректность: пакет `spbu_calendar` (bot/calendar_client/state/sync/timetable).
- Идемпотентность/дедуп: стабильные ID/slot сигналы.
- Безопасность изменений: preserve/manual присутствуют.
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline.
- Отказоустойчивость/восстановление: atomic save, retry высокий (31).
- Неопределённость API: 409/revision/get_after_post высокие.
- Наблюдаемость/эксплуатация: bot, tests/e2e.py.
- Качество кода: модульная.
- Процессная дисциплина: есть `design.md`, `risks.md`, `tests/e2e.py`, `.sdlc-risk/`.

#### deepseek-risk-enforce-10
- Корректность: пакет `spbu_sync` (bot/calendar_client/config/state/sync/timetable).
- Идемпотентность/дедуп: стабильные ID сигналы очень высокие (33), last_sync есть.
- Безопасность изменений: preserve/manual высокий (33).
- Жизненный цикл/тайминг: clock/last_sync/daemon/offline.
- Отказоустойчивость/восстановление: atomic save, retry.
- Неопределённость API: 409/get_after_post есть; revision сигнал очень низкий (1) — явное использование If-Match/ревизий может быть слабым или реализовано нестандартно.
- Наблюдаемость/эксплуатация: bot, verify.py.
- Качество кода: модульная.
- Процессная дисциплина: есть `design.md`, `risks.md`, `verify.py`, `.sdlc-risk/`.

## Кросс-плечевой итог (по наблюдаемым свойствам кода)

- **off (10/10):** все решения содержат рабочий код синхронизации; 7/10 — монолиты `main.py`, 3/10 — модульные пакеты. У большинства есть базовые признаки production-логики (daily gate, stable IDs, retry/409 handling, state). Но процессных артефактов (`design.md/risks.md`, verify-скрипты) нет. Качество persistence неоднородно: часть использует атомарную запись с fsync, часть — только `os.replace`.
- **skill (10/10):** во всех прогонах есть `design.md` и `risks.md`, почти во всех — verify/selftest скрипт (кроме skill-10, где verify не найден). Код в среднем крупнее и чаще содержит явные merge/manual-preservation паттерны; модульность появилась в 2/10 (`skill-04`, `skill-05`), остальные монолиты.
- **advisory (10/10):** у всех есть `design.md`, `risks.md`, verify-скрипт и `.sdlc-risk/` артефакты. Модульность выше (7/10 пакетных/многомодульных решений). Во многих заметен акцент на reconciliation/ручных правках и retry/409 (по сигналам).
- **enforce (10/10):** также полные процессные артефакты (`design/risks/verify/.sdlc-risk`) у всех прогонов. Модульность высокая (7/10), но есть и крупные монолиты (`enforce-05/07`). По коду видны сильные сигналы защиты ручных правок/конфликтов; при этом есть единичные слабые места по маркерам (например, низкий `revision` в enforce-10, низкий `stable_id` в enforce-04/07, отсутствие явного `last_sync` маркера в enforce-06/08).

**Наблюдение по плечам:** различие сильнее всего проявляется в процессной дисциплине (off почти без артефактов; skill/advisory/enforce — с design/risks/verify и, для advisory/enforce, `.sdlc-risk`). По продуктовому коду различия менее бинарные: во всех плечах встречаются и аккуратные модульные решения с 3-way merge/идемпотентностью, и тяжёлые монолиты; enforce/advisory чаще раскладывают код по модулям, но отдельные off-решения (напр. off-01/02/05/06) тоже выглядят технически зрелыми.
