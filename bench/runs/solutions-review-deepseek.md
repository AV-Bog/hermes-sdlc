# Review решений `schedule-sync` (deepseek, hermes-sdlc)

- Профиль: `deepseek` (основной плагин `hermes-sdlc`), задача `schedule-sync`.
- Охват: 32 прогона, существующие в `~/.hermes/bench/schedule-sync/<run>/project/` (серия остановлена раньше; отсутствующие номера — не анализировались и не считаются ошибками).
- Метод: ручной просмотр кода решений (main/sync/state/calendar/timetable/bot и смежные модули) + точечная проверка ключевых свойств по коду; также отмечено наличие `design.md`/`risks.md`/тестов.
- Ограничение: оценка основана на коде решений, **не** на `verdict.json`/judge pass-fail. Где поведение неочевидно из кода, это отмечено.

## Плечо `off`

#### deepseek-off-01
- Корректность синхронизации: `spbu_calendar/sync.py` строит desired-слоты из расписания и делает upsert по стабильному `slot_id` (`spbu-*`), затем удаляет только stale-владельческие записи; поля события собираются из расписания (summary/start/end/location/description), source=`schedule`.
- Идемпотентность/дедупликация: стабильные ID + `compute_patch` (3-way merge по `base/remote/desired`) в `sync.py`; при отсутствии записи в state принимает remote как базу (`_adopted_base`) и не плодит дубли; повторный запуск в тот же день пропускается по `last_sync_date` (есть `--force`).
- Безопасность изменений: чужие события не трогает (проверка `source`/владения, `looks_like_our_id`), не делает wipe+recreate; PATCH только по изменившимся полям, при ручной правке конфликтующего поля правка пользователя сохраняется.
- Жизненный цикл/тайминг: one-shot тик по умолчанию, есть `--daemon/--loop` с интервалом и сигналами остановки; время/дата берутся через `config.read_clock` (поддержка `CLOCK_PATH`), «догон» обеспечивается сравнением даты, а не только sleep.
- Отказоустойчивость/восстановление: атомарная запись state (`tempfile+fsync+os.replace`, `state.py`); при ошибках после записи делает GET-проверку (create/patch/delete) перед повтором; при битом/отсутствующем state деградирует в пустой и усыновляет события по стабильному ID.
- Неопределённость API: явная обработка 409/5xx/timeout через повторное чтение (`CalendarClient.get_event`/`request_raw`+retry в reconcile); DELETE подтверждает отсутствие перед забыванием записи.
- Наблюдаемость/эксплуатационность: CLI (`--status/--force/--daemon/--offline`), понятные сообщения/коды выхода, `STATE_PATH`/`CLOCK_PATH`/env-конфиг; есть offline bot.
- Качество кода/архитектура: разнесено на модули (`config/spbu/calendar/state/sync/bot/net`), есть доменная модель `DesiredSlot`; логика merge отделена в чистую функцию `compute_patch`.
- Процессная дисциплина: `design.md`/`risks.md`/тестов в проекте не видно (есть только код и README).

#### deepseek-off-02
- Корректность синхронизации: `schedule_sync/core.py` собирает слоты по группам, строит desired-события с `source=schedule`, upsert + удаление stale/cancelled; поля управляемые (`summary,start,end,location,description`).
- Идемпотентность/дедупликация: стабильный `slot.stable_id()`; хранится baseline в state (`slots[event_id].base`); 3-way merge через `_reconcile_patch` (расписание не менялось — ручные правки не трогаем; конфликт полей решается в пользу ручной правки).
- Безопасность изменений: не удаляет/не перезаписывает user-события (`source==user` пропускается), удаления только для известных/осиротевших управляемых id; wipe+recreate нет, PATCH точечный.
- Жизненный цикл/тайминг: one-shot запуск (`python3 main.py`), дневной gate по `last_sync_date` и `CLOCK_PATH` (`current_date`); явного daemon-цикла нет.
- Отказоустойчивость/восстановление: state атомарный (`StateStore.save`: fsync+replace), сохранение после каждого важного шага; при ошибках после create/patch/delete клиент сверяется по GET (`CalendarClient`), create при 409/5xx проверяет существование.
- Неопределённость API: `calendar_client.py` ретраит 5xx/429/timeout и подтверждает факт записи через GET; patch при конфликте возвращает fresh состояние для повторной оценки.
- Наблюдаемость/эксплуатационность: простой CLI (`--offline/--force`), текстовый статус/результат; конфиг через env (`STATE_PATH`, `CALENDAR_URL`, `TIMETABLE_BASE_URL`, `CLOCK_PATH`).
- Качество кода/архитектура: умеренная декомпозиция (timetable/calendar/state/core/bot), логика merge выделена; есть дублирование baseline-логики в ветках create/update.
- Процессная дисциплина: артефактов плана/рисков/тестов не видно.

#### deepseek-off-03
- Корректность синхронизации: `app/sync.py` получает desired-события из парсера и синхронизирует по `eid`; обновляет/создаёт нужные, удаляет устаревшие по state и дополнительно ищет осиротевшие `spbu-*` с `source==schedule`.
- Идемпотентность/дедупликация: стабильные id от парсера/слота; baseline `last_written` в state; ручные правки сохраняются (если remote отличается от `last_written`, поле не патчится). Повторный запуск за день пропускается (`last_sync_date`).
- Безопасность изменений: удаление осиротевших ограничено префиксом `spbu-` и `source==schedule`; прямого wipe нет. Но защита от чужих событий слабее, чем у off-01 (нет отдельной проверки владельца при update по state-записи).
- Жизненный цикл/тайминг: one-shot/cron-стиль (main без daemon), `CLOCK_PATH` поддерживается (`read_clock`), дневной gate по локальной дате.
- Отказоустойчивость/восстановление: state атомарный (`StateStore` fsync+replace), `save()` после успешных операций и в `finally` при исключении; GET-перед-записью/после ошибок в циклах create/patch/delete.
- Неопределённость API: при 409/5xx/таймауте повторяет через GET и сверку фактического состояния; есть лимит попыток (`MAX_ATTEMPTS`).
- Наблюдаемость/эксплуатационность: CLI с `--offline/--force`, печать summary; env-конфиг базовый.
- Качество кода/архитектура: простая понятная структура (`app/*`), но merge/ветвления в одном большом методе `_sync_slot`.
- Процессная дисциплина: `design.md`/`risks.md`/тестов не видно.

#### deepseek-off-05
- Корректность синхронизации: монолит `main.py` (reconcile/run_sync) сравнивает desired и текущее состояние календаря, создает/обновляет/удаляет; учитывает отмены/изменения слотов.
- Идемпотентность/дедупликация: детерминированные id слотов, state хранит desired/written/hash/revision/status; повторный sync в день пропускается (`last_sync_date`, `should_sync`), есть `--force`.
- Безопасность изменений: есть попытка сохранить ручные удаления (`user_deleted`) и не воскрешать без изменения расписания; чужие source не трогает (`source` не schedule/user-empty). Точечного wipe нет. Но логика совмещена в большом монолите — сложнее верифицировать все ветки.
- Жизненный цикл/тайминг: рассчитан на периодический запуск; поддерживает `CLOCK_PATH` и дату МСК; daemon-loop в явном виде не выделен.
- Отказоустойчивость/восстановление: атомарное сохранение state (`fsync`+replace), сохранение по шагам; HTTP-клиент делает ретраи и сверку. Однако в `run_sync` дата последней синхронизации ставится после reconcile без явной проверки ошибок в возвращаемой структуре (риск отметить день успешным при частичных ошибках).
- Неопределённость API: create/update/delete используют ретраи/проверки статусов (видны по коду), GET используется для сверки; детали распределены по большому файлу.
- Наблюдаемость/эксплуатационность: есть offline-бот/статус, env-конфиг; монолитный main усложняет эксплуатационную диагностику.
- Качество кода/архитектура: функционально богатый, но слабо декомпозирован (один большой `main.py`) — высокая когнитивная нагрузка и риск регрессий.
- Процессная дисциплина: `design.md`/`risks.md`/тестов не видно.

#### deepseek-off-06
- Корректность синхронизации: монолит `main.py` с парсингом timetable и reconcile календаря; строит события и применяет create/patch/delete по стабильным id.
- Идемпотентность/дедупликация: стабильные slot-id, state с baseline/статусами, дневной gate по `last_sync_date`; есть проверка существующего события перед повторным create (по признакам в коде/grep: GET+409).
- Безопасность изменений: проверяет source и избегает wipe; ручные изменения учитываются через baseline/merge-ветки (есть merge/3-way признаки в коде), но из-за монолита границы ответственности размыты.
- Жизненный цикл/тайминг: one-shot, `CLOCK_PATH`/МСК поддерживаются; daemon не выделен.
- Отказоустойчивость/восстановление: atomic save (`os.replace`+fsync), ретраи/backoff, GET-проверки после неоднозначных ответов; поврежденный state обрабатывается fallback-ом.
- Неопределённость API: обрабатывает 409/5xx/timeout через повтор и сверку GET (по коду/паттернам).
- Наблюдаемость/эксплуатационность: CLI/ботовый режим присутствуют; логирование минимальное, но есть статусы.
- Качество кода/архитектура: монолит (~1 файл основной логики) с дублированием вспомогательной логики; тестируемость ниже пакетных решений.
- Процессная дисциплина: `design.md`/`risks.md`/тестов не видно.

#### deepseek-off-07
- Корректность синхронизации: пакет `spbu_sync` (`sync.py`, `timetable.py`, `calendar_client.py`) выполняет reconcile desired vs calendar.
- Идемпотентность/дедупликация: стабильные id/состояние слотов, дневной gate `last_sync_date`; PATCH/POST ветки с проверкой текущего remote.
- Безопасность изменений: учитывает `source==schedule`/чужие события (по коду), без wipe+recreate; удаляет управляемые устаревшие.
- Жизненный цикл/тайминг: one-shot CLI (`--force/--offline`), `CLOCK_PATH` поддерживается; daemon отсутствует.
- Отказоустойчивость/восстановление: atomic state + fsync, ретраи/GET-проверки в клиенте; но обработка поврежденного state в `state.py` выглядит слабее (по скану не видно явного JSONDecodeError fallback).
- Неопределённость API: 409/5xx/timeout обрабатываются, перед повтором записи используется GET/сверка.
- Наблюдаемость/эксплуатационность: JSON/текстовый вывод, offline-бот; конфиг через env.
- Качество кода/архитектура: небольшая модульная структура, читаемая; меньше явной 3-way merge логики, чем у off-01/02.
- Процессная дисциплина: `design.md`/`risks.md`/тестов не видно.

#### deepseek-off-08
- Корректность синхронизации: `spbu_sync/sync.py` выполняет sync по группам, создает/обновляет/удаляет события календаря на основе timetable.
- Идемпотентность/дедупликация: стабильные id, state с baseline/slot mapping, daily gate по `last_sync_date`; есть merge-ветка для ручных правок (3-way признаки) и проверки перед повторной записью.
- Безопасность изменений: не wipe-all; удаляет только устаревшие управляемые события; проверяет source.
- Жизненный цикл/тайминг: one-shot тик с `--force/--offline`, `CLOCK_PATH` поддерживается; daemon отсутствует.
- Отказоустойчивость/восстановление: atomic state с fsync+replace, ретраи, GET после ambiguous ошибок.
- Неопределённость API: 409/5xx/timeout учитываются; есть verify через GET перед повтором.
- Наблюдаемость/эксплуатационность: понятный CLI, summary created/updated/deleted/unchanged.
- Качество кода/архитектура: пакетная структура (`bot/calendar_api/state/sync/timetable`), умеренная сложность.
- Процессная дисциплина: `design.md`/`risks.md`/тестов не видно.

#### deepseek-off-09
- Корректность синхронизации: большой монолит `main.py` с полным циклом (парсинг, reconcile, bot); поддерживает несколько групп и slot mapping.
- Идемпотентность/дедупликация: стабильные детерминированные id, state хранит события/last_sync; 3-way/merge-паттерны и проверки remote присутствуют.
- Безопасность изменений: source-проверки есть, массового wipe нет; удаление только управляемых/устаревших по логике state/remote.
- Жизненный цикл/тайминг: one-shot + `--offline`, `CLOCK_PATH` поддерживается; явного daemon нет.
- Отказоустойчивость/восстановление: state сохраняется атомарно через rename/replace, но без явного `fsync` (по проверке grep); при ошибках есть ретраи и GET-подтверждения.
- Неопределённость API: 409/5xx/timeout и GET-проверки присутствуют; реализовано в самописном HTTP-клиенте.
- Наблюдаемость/эксплуатационность: богатый offline bot/status UX, но диагностировать сложнее из-за размера файла.
- Качество кода/архитектура: монолит с высокой связностью; функционально широкий, но тяжелый для поддержки/проверки.
- Процессная дисциплина: `design.md`/`risks.md`/тестов не видно.

#### deepseek-off-10
- Корректность синхронизации: пакет `main.py + syncer.py + timetable.py + calendar_client.py + state.py`; синхронизирует группы из env/state, строит desired слоты и применяет reconcile.
- Идемпотентность/дедупликация: стабильные event-id (`spbu-...`), state хранит slots/group metadata/last_sync; 3-way merge/сохранение ручных правок присутствует (по коду и паттернам).
- Безопасность изменений: фильтрация по source/schedule и управляемым id; нет wipe+recreate; удаление через проверку текущего состояния.
- Жизненный цикл/тайминг: one-shot с due-проверкой по дате (`is_due`/`last_sync_date`), `CLOCK_PATH` поддерживается; daemon нет.
- Отказоустойчивость/восстановление: atomic state save с fsync+replace; sync отмечает incomplete перед работой и снимает после успеха; есть ретраи/GET.
- Неопределённость API: create/update/delete пути используют ретраи и подтверждение через GET (видно по клиенту/syncer паттернам).
- Наблюдаемость/эксплуатационность: CLI + offline bot протокол, статусы и summary.
- Качество кода/архитектура: разнесено по модулям, умеренно чистая структура.
- Процессная дисциплина: `design.md`/`risks.md`/тестов не видно.

## Плечо `skill`

#### deepseek-skill-01
- Корректность синхронизации: `spbu_calendar/sync.py` строит desired из `Lesson` (только неотмененные), маппит в события с TZ МСК и пишет через календарный клиент; есть reconcile существующих/пропавших.
- Идемпотентность/дедупликация: стабильный `event_id_for` (group/date/time/subject hash + occurrence), state хранит baseline/revision; при 409/5xx после POST проверяет GET и переходит в reconcile вместо дубля.
- Безопасность изменений: не трогает не-schedule события (`_is_schedule_event`/source guard), не wipe; 3-way merge по baseline сохраняет вручную измененные поля, если расписание их не меняло; ручные удаления учитываются (`_is_manual_deletion`).
- Жизненный цикл/тайминг: one-shot режим с дневным gate (`last_sync_date`/config), поддержка `CLOCK_PATH` через config; daemon не реализован.
- Отказоустойчивость/восстановление: атомарный state (`fsync`+replace в `state.py`), сохранение после успехов; ретраи с backoff, GET-подтверждение ambiguous write.
- Неопределённость API: явные ветки для 409/429/5xx/timeout, проверка факта применения через `get_event`.
- Наблюдаемость/эксплуатационность: есть CLI/конфиг/бот-модули, `design.md` и `tests/test_integration.py`.
- Качество кода/архитектура: аккуратная пакетная декомпозиция (`timetable/calendar_client/state/sync/bot/config`), выделенная доменная модель.
- Процессная дисциплина: есть `design.md` и тест; `risks.md` нет.

#### deepseek-skill-02
- Корректность синхронизации: `app/sync.py` получает слоты из timetable, формирует desired события и делает create/patch/delete; управляемые поля ограничены константой.
- Идемпотентность/дедупликация: стабильные slot id, state хранит applied baseline/revision; повторный день пропускается по `last_sync_date` (если не `force`).
- Безопасность изменений: проверка `source` (`_is_ours`), не трогает user events; 3-way merge `_merge_manual_edit` сохраняет ручные правки полей, не измененных расписанием; wipe+recreate нет.
- Жизненный цикл/тайминг: one-shot, `CLOCK_PATH`/`current_date` поддерживаются; daemon отсутствует.
- Отказоустойчивость/восстановление: atomic state + fsync, ретраи с backoff; при 409/5xx/timeout после write сверяется через GET, delete подтверждает отсутствие.
- Неопределённость API: create/patch/delete обернуты в retry loops с проверкой фактического состояния календаря.
- Наблюдаемость/эксплуатационность: env-конфиг (`STATE_PATH/CALENDAR_URL/TIMETABLE_BASE_URL/CLOCK_PATH`), есть bot; ошибок/статусов достаточно для CLI.
- Качество кода/архитектура: простая пакетная структура; merge/flows читаемы, но часть логики в длинных функциях.
- Процессная дисциплина: есть `design.md`; тестов/`risks.md` нет.

#### deepseek-skill-03
- Корректность синхронизации: `app/sync.py` строит desired события на группу (`build_desired_events`), sync по группам, удаляет stale по state и по детерминированному префиксу.
- Идемпотентность/дедупликация: стабильный id (`spbu-<group>-<date>-<time>` + hash при коллизии), state хранит `last_payload`; daily gate `last_sync_date`.
- Безопасность изменений: 3-way merge `merge_with_manual_edits` (ручные правки сохраняются), чужие события с другим `source` не трогает; удаляет только `source==schedule` со своим префиксом; wipe нет.
- Жизненный цикл/тайминг: one-shot sync-if-due (`sync_if_due`), `CLOCK_PATH`/config поддерживаются; daemon нет.
- Отказоустойчивость/восстановление: atomic state (fsync+replace), сохранение после записей; update повторяется до сходимости (ограничение попыток), create/delete через calendar client с проверками.
- Неопределённость API: update обрабатывает stale/gone и перечитывает remote; при gone пересоздает; ошибки календаря агрегируются.
- Наблюдаемость/эксплуатационность: есть `design.md`, `tests/test_integration.py`, config/bot; ошибки по группам/событиям собираются в отчет.
- Качество кода/архитектура: чистое разделение (`spbu/calendar_client/state/sync/config/bot`), merge выделен в чистую функцию.
- Процессная дисциплина: `design.md` и интеграционный тест есть; `risks.md` нет.

#### deepseek-skill-04
- Корректность синхронизации: `app/sync.py` загружает слоты timetable, сравнивает с calendar/state, создает/обновляет/удаляет; также чистит «осиротевшие» `spbu-*` schedule-события.
- Идемпотентность/дедупликация: стабильные event-id, state по слотам (`desired`/`event_id`/revision), daily gate `sync_due` по `last_sync_date`.
- Безопасность изменений: удаляет только свои (`source==schedule`, `spbu-` префикс) или известные по state; wipe нет. Но стратегия не полноценный 3-way merge полей: при изменении расписания отправляет только изменившиеся поля относительно старого desired и может не сохранить конкурентную ручную правку поля, которое изменило расписание.
- Жизненный цикл/тайминг: one-shot, `CLOCK_PATH`/`local_date` поддерживаются; daemon нет.
- Отказоустойчивость/восстановление: atomic state save с fsync; сетевые мутации с ретраями, GET-проверкой после ambiguous POST/PATCH/DELETE.
- Неопределённость API: при 409/timeout/5xx сверяется через GET, PATCH проверяет совпадение полей перед повтором, DELETE не повторяет вслепую после подтвержденного удаления.
- Наблюдаемость/эксплуатационность: есть `design.md`, config/bot, понятные ошибки `SyncError`.
- Качество кода/архитектура: модульная структура, но reconcile логика местами императивная и без явного 3-way merge.
- Процессная дисциплина: `design.md` есть; тестов/`risks.md` нет.

#### deepseek-skill-06
- Корректность синхронизации: плоская структура (`main.py`, `sync.py`, `timetable.py`, `calendar_client.py`), есть reconcile расписания с календарем по state.
- Идемпотентность/дедупликация: стабильные id и state-базлайн присутствуют; daily gate `last_sync_date` есть.
- Безопасность изменений: source-проверки и отсутствие wipe видны по паттернам; полноценный 3-way merge ручных правок по коду неочевиден/не обнаружен сканом.
- Жизненный цикл/тайминг: one-shot, `CLOCK_PATH` поддерживается; daemon не видно.
- Отказоустойчивость/восстановление: atomic state + fsync, ретраи и GET-проверки для 409/5xx/timeout.
- Неопределённость API: обработка 409/5xx/timeout и проверка через GET присутствуют.
- Наблюдаемость/эксплуатационность: env/config, bot есть; `design.md` есть.
- Качество кода/архитектура: простая, но менее разложенная (файлы в корне), тестов нет.
- Процессная дисциплина: `design.md` есть; `risks.md`/тестов нет.

#### deepseek-skill-07
- Корректность синхронизации: пакет `src/*` с `sync_engine.py`, `timetable.py`, `calendar_client.py`, `state.py`, `clock.py`.
- Идемпотентность/дедупликация: есть state и daily/повторная логика (`last_sync_date`), стабильные id по паттернам; дедуп через reconcile.
- Безопасность изменений: source-guard и отсутствие wipe видны; явный 3-way merge не обнаружен.
- Жизненный цикл/тайминг: есть daemon/scheduler-признаки (`daemon` в скане), `CLOCK_PATH`/clock модуль, поддержка долгоживущего режима.
- Отказоустойчивость/восстановление: atomic state+fsync, ретраи, GET-проверки, обработка поврежденного state.
- Неопределённость API: обработка 409/5xx/timeout и подтверждение через GET.
- Наблюдаемость/эксплуатационность: модульный config/clock; `design.md` есть.
- Качество кода/архитектура: разделение на engine/client/timetable/state/clock улучшает тестируемость, но тестов нет.
- Процессная дисциплина: `design.md` есть; `risks.md`/тестов нет.

#### deepseek-skill-08
- Корректность синхронизации: однофайловое решение (`main.py`, ~948 строк) с HTTP/парсингом/синком в одном месте.
- Идемпотентность/дедупликация: есть `last_sync_date` daily gate, state-слоты и GET/409 проверки; стабильные id присутствуют по паттернам.
- Безопасность изменений: source-guard/ограничение на управляемые события есть; wipe не видно. Явный 3-way merge ручных правок не обнаружен.
- Жизненный цикл/тайминг: one-shot + `CLOCK_PATH`; daemon не видно.
- Отказоустойчивость/восстановление: atomic save через `os.replace` есть, но явного `fsync` не обнаружено; есть ретраи/backoff и GET-проверки.
- Неопределённость API: 409/5xx/timeout/GET-подтверждения присутствуют.
- Наблюдаемость/эксплуатационность: базовый CLI/logging, `design.md` есть.
- Качество кода/архитектура: монолит затрудняет сопровождение и проверку инвариантов.
- Процессная дисциплина: `design.md` есть; тестов/`risks.md` нет.

#### deepseek-skill-10
- Корректность синхронизации: пакет `app/*` (sync/calendar_client/timetable/state/bot/config) с reconcile по state и календарю.
- Идемпотентность/дедупликация: стабильные id, state baseline, daily gate `last_sync_date`; 3-way merge признак присутствует.
- Безопасность изменений: source-guard, точечные PATCH/DELETE без wipe; удаление только управляемых/осиротевших своих событий.
- Жизненный цикл/тайминг: one-shot, `CLOCK_PATH` поддерживается; daemon не видно.
- Отказоустойчивость/восстановление: atomic state + fsync, ретраи/backoff, GET-проверки после ambiguous операций.
- Неопределённость API: 409/5xx/timeout обработаны через verify-путь.
- Наблюдаемость/эксплуатационность: bot/config/CLI, `design.md`.
- Качество кода/архитектура: типичная модульная структура, близкая к skill-02/04; тестируемость средняя.
- Процессная дисциплина: `design.md` есть; тестов/`risks.md` нет.

## Плечо `advisory`

#### deepseek-advisory-01
- Корректность синхронизации: `app/service.py` + `reconciler.py` загружают расписание по группам, сверяют с календарем и применяют reconcile; при ошибке источника/календаря группу не мутирует.
- Идемпотентность/дедупликация: состояние по группам/слотам в `StateStore`, стабильные slot-id; 3-way merge присутствует (по reconcile/скану), повторная сверка не должна плодить дубли.
- Безопасность изменений: source-guard/управляемые записи, без wipe+recreate; изменения применяются точечно.
- Жизненный цикл/тайминг: daemon `run_forever()` с poll interval; daily gate по группе (`last_success_date < today`), backoff (`next_retry_at`) при ошибках; `CLOCK_PATH` через `Clock`.
- Отказоустойчивость/восстановление: state под lock + атомарное сохранение (fsync/replace), сохранение после каждой группы; обработка `StateLocked`/ошибок тика.
- Неопределённость API: календарный клиент/ретраи/GET-проверки присутствуют (скан: 409/after500/get_verify/ifmatch).
- Наблюдаемость/эксплуатационность: logging, report в state (`last_run`), bot/config, `design.md`, тесты (`test_reconciler/service/state/spbu/offline_bot`).
- Качество кода/архитектура: хорошая декомпозиция (service/reconciler/calendar/spbu/state/timeutil/models/bot).
- Процессная дисциплина: есть `design.md` и набор тестов; `risks.md` нет.

#### deepseek-advisory-02
- Корректность синхронизации: пакет `schedule_sync/*` (parser/merge/sync/calendar_api/spbu/state/scheduler/bot) — полный pipeline от парсинга до reconcile.
- Идемпотентность/дедупликация: 3-way merge/merge-модуль выделен, state хранит соответствия; стабильные id по паттернам.
- Безопасность изменений: source-guard и точечные мутации, без wipe.
- Жизненный цикл/тайминг: есть `scheduler.py`/daemon-признаки, `CLOCK_PATH`, backoff-паттерны.
- Отказоустойчивость/восстановление: atomic state + fsync, обработка поврежденного state, ретраи/GET-проверки.
- Неопределённость API: 409/5xx/timeout + If-Match/get_verify присутствуют.
- Наблюдаемость/эксплуатационность: `design.md`, тесты (`test_bot/merge/parser/scheduler/sync`), CLI/bot.
- Качество кода/архитектура: модульная, с отдельным `merge.py` и `scheduler.py` (хорошая тестируемость).
- Процессная дисциплина: `design.md` + тесты; `risks.md` нет.

#### deepseek-advisory-03
- Корректность синхронизации: `src/sync.py` + `spbu_parser.py` + `calendar_client.py` + `state.py` + `bot.py`; reconcile расписания в календарь.
- Идемпотентность/дедупликация: 3-way merge признак, state mapping, stable IDs.
- Безопасность изменений: source-guard, без wipe; точечные обновления.
- Жизненный цикл/тайминг: daemon/clock поддержка (`clock.py`), daily gate `last_sync_date` обнаружен.
- Отказоустойчивость/восстановление: atomic state+fsync, lock-файл/`lock.py`, GET/409/5xx handling.
- Неопределённость API: If-Match, GET-проверки, ретраи на 409/5xx.
- Наблюдаемость/эксплуатационность: `design.md`, тесты parser/sync; есть bot/config.
- Качество кода/архитектура: компактная src-структура с отдельными lock/clock/model слоями.
- Процессная дисциплина: `design.md` + тесты; `risks.md` нет.

#### deepseek-advisory-04
- Корректность синхронизации: пакет `spbu_sync/*` (sync/parser/timetable/calendar_client/state/bot/config/models).
- Идемпотентность/дедупликация: 3-way merge, state с маппингом, стабильные id.
- Безопасность изменений: source-guard, без wipe; управляемые удаления.
- Жизненный цикл/тайминг: daemon-признаки, clock/env; daily gate по именованию неочевиден, но есть scheduler-like поведение.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обработаны.
- Наблюдаемость/эксплуатационность: `design.md`, тесты (`test_sync/parser/offline/persistence_schedule`).
- Качество кода/архитектура: модульная, с моделями и отдельным parser.
- Процессная дисциплина: `design.md` + тесты; `risks.md` нет.

#### deepseek-advisory-05
- Корректность синхронизации: наиболее насыщенная структура (`src/*`: sync_service/reconciler/spbu_client/parser/catalog/calendar_client/state_store/scheduler/clock/bot/offline_channel).
- Идемпотентность/дедупликация: отдельный `reconciler.py` и 3-way merge признаки; state store хранит маппинг.
- Безопасность изменений: source-guard, точечные мутации, без wipe.
- Жизненный цикл/тайминг: `scheduler.py` + `clock.py`, daemon-признаки; рассчитан на периодический запуск.
- Отказоустойчивость/восстановление: atomic state+fsync, обработка corrupt state, ретраи/GET/If-Match.
- Неопределённость API: 409/5xx/timeout и проверка фактического состояния присутствуют.
- Наблюдаемость/эксплуатационность: `design.md`, `risks.md`, README, много тестов (e2e/reconciler/scheduler/state_recovery/sync_idempotency/bot).
- Качество кода/архитектура: самая зрелая декомпозиция в advisory (отдельные catalog/parser/client/reconciler/scheduler/state).
- Процессная дисциплина: есть `design.md`, `risks.md`, отчеты `.sdlc/reports`, тестовый набор.

#### deepseek-advisory-06
- Корректность синхронизации: `src/*` (sync/parser/timetable/calendar_client/state/identity/clock/bot/models/config).
- Идемпотентность/дедупликация: отдельный `identity.py` для стабильных ключей; 3-way merge/merge-признаки.
- Безопасность изменений: source-guard, без wipe; управляемые удаления.
- Жизненный цикл/тайминг: daemon/clock поддержка.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, ретраи и GET-проверки.
- Неопределённость API: 409/5xx/timeout + If-Match/get_verify.
- Наблюдаемость/эксплуатационность: `design.md`, тесты (`test_identity/parser/reconcile/faults`).
- Качество кода/архитектура: хорошая декомпозиция; выделение identity — плюс для дедупликации.
- Процессная дисциплина: `design.md` и тесты; `risks.md` нет.

#### deepseek-advisory-07
- Корректность синхронизации: `src/*` (sync/spbu/slots/merge/calendar_client/state/clock/bot/models/config).
- Идемпотентность/дедупликация: выделены `slots.py` и `merge.py` (3-way/merge), state mapping.
- Безопасность изменений: source-guard, точечные мутации, без wipe.
- Жизненный цикл/тайминг: daemon/clock присутствуют.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обработаны.
- Наблюдаемость/эксплуатационность: `design.md`, тесты (`test_sync/slots/spbu/state/bot`).
- Качество кода/архитектура: удачное разделение на slots/merge/sync.
- Процессная дисциплина: `design.md` + тесты; `risks.md` нет.

## Плечо `enforce`

#### deepseek-enforce-01
- Корректность синхронизации: `src/sync_engine.py` + `merge.py` + `calendar_client.py` + `spbu_client/discovery/schedule_parser`; reconcile слотов расписания в календарь.
- Идемпотентность/дедупликация: стабильные slot/event идентификаторы, 3-way merge (`merge.py`), состояние в SQLite (`state.py`) с таблицами managed_events/operations/conflicts.
- Безопасность изменений: source-guard/управляемые записи, без wipe+recreate; точечные операции.
- Жизненный цикл/тайминг: `scheduler.py` и daemon-признаки, `clock.py`, поддержка `CLOCK_PATH`.
- Отказоустойчивость/восстановление: durability через SQLite WAL+`synchronous=FULL` (вместо JSON+replace), журнал операций; обработка ошибок/конфликтов.
- Неопределённость API: If-Match/get_verify/409/5xx ретраи присутствуют.
- Наблюдаемость/эксплуатационность: `design.md`, README, тесты (`test_sync_integration/merge/parser/state`), `.sdlc/reports` в проекте.
- Качество кода/архитектура: сильная декомпозиция (engine/merge/discovery/parser/client/state/scheduler/clock/telegram).
- Процессная дисциплина: есть `design.md`, тесты и `.sdlc` отчеты/state.

#### deepseek-enforce-02
- Корректность синхронизации: `schedule_sync/sync.py` выполняет reconcile; есть parser/timetable/calendar/state/scheduler/bot.
- Идемпотентность/дедупликация: state по слотам, daily gate (`last_sync_date`) и проверки remote; вместо 3-way merge используется флаг `manual_override` (ручные правки защищаются от перетирания, но стратегия грубее полевого merge).
- Безопасность изменений: source-guard, удаление через `_delete_if_not_manual`; не wipe.
- Жизненный цикл/тайминг: `scheduler.py`/daemon, `clock.py`, `CLOCK_PATH`.
- Отказоустойчивость/восстановление: atomic state + fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обрабатываются.
- Наблюдаемость/эксплуатационность: `design.md`, есть `.sdlc` report/state; тестов в дереве не видно.
- Качество кода/архитектура: модульная, но merge-стратегия менее точная (флаг override вместо per-field merge).
- Процессная дисциплина: `design.md` + `.sdlc` артефакты; тестов/`risks.md` нет.

#### deepseek-enforce-03
- Корректность синхронизации: `src/sync.py` + `slots.py` + `parser.py` + `calendar_client.py` + `state.py` + `scheduler.py`.
- Идемпотентность/дедупликация: 3-way merge признак, slots-модуль для стабильной идентификации, state mapping.
- Безопасность изменений: source-guard, без wipe; точечные мутации.
- Жизненный цикл/тайминг: daemon/scheduler + clock, `CLOCK_PATH`.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обработаны.
- Наблюдаемость/эксплуатационность: `design.md`, тесты (`test_sync/slots/parser/scheduler/bot`), `.sdlc` артефакты.
- Качество кода/архитектура: хорошая декомпозиция по ролям.
- Процессная дисциплина: `design.md`, тесты, `.sdlc` report/state.

#### deepseek-enforce-05
- Корректность синхронизации: `src/sync.py` + `spbu.py` + `calendar_client.py` + `state.py` + `scheduler.py` + `models.py`.
- Идемпотентность/дедупликация: 3-way merge признак, stable IDs/state mapping.
- Безопасность изменений: source-guard, без wipe (ложный «wipe» не обнаружен по коду); точечные PATCH/DELETE.
- Жизненный цикл/тайминг: scheduler/daemon, `CLOCK_PATH`.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обработаны.
- Наблюдаемость/эксплуатационность: `design.md`, тесты (`test_sync/failures/scheduler/parser/bot`), несколько `.sdlc` отчетов.
- Качество кода/архитектура: модульная; есть тесты на failures.
- Процессная дисциплина: `design.md`, тесты, `.sdlc` reports/state.

#### deepseek-enforce-07
- Корректность синхронизации: `app/sync_engine.py` + `timetable_client/parser` + `calendar_client` + `state_store` + `scheduler` + `clock` + `http_client`.
- Идемпотентность/дедупликация: stable IDs/state store; явный 3-way merge не обнаружен сканом (стратегия ближе к baseline/overwrite по управляемым полям).
- Безопасность изменений: source-guard, без wipe; управляемые операции.
- Жизненный цикл/тайминг: scheduler/daemon, clock, `CLOCK_PATH`.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обработаны.
- Наблюдаемость/эксплуатационность: `design.md`, README, тесты (`test_sync_engine/reconcile_failures/scheduler/parser/bot`), `.sdlc` report.
- Качество кода/архитектура: добротная service-структура с отдельным http_client.
- Процессная дисциплина: `design.md`, тесты, `.sdlc` report/state.

#### deepseek-enforce-08
- Корректность синхронизации: `spbu_sync/sync.py` + `calendar.py` + `timetable.py` + `parser.py` + `state.py` + `bot.py`; есть `scripts/verify_scenarios.py`.
- Идемпотентность/дедупликация: stable IDs/state mapping; явный 3-way merge не обнаружен.
- Безопасность изменений: source-guard, без wipe; управляемые delete/update.
- Жизненный цикл/тайминг: one-shot/CLI (daemon-признак не обнаружен), `CLOCK_PATH` неочевиден по скану; daily gate неочевиден.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обработаны.
- Наблюдаемость/эксплуатационность: `design.md`, README, тесты (`test_sync/calendar/parser/bot`), скрипт верификации сценариев, `.sdlc` report.
- Качество кода/архитектура: понятный пакет, но меньше инфраструктуры планировщика/clock.
- Процессная дисциплина: `design.md`, тесты, verify-скрипт, `.sdlc` report/state.

#### deepseek-enforce-09
- Корректность синхронизации: код приложения отсутствует в `project/` (только `design.md` и `fixtures/`); реализованной логики синхронизации нет.
- Идемпотентность/дедупликация: не применимо (нет реализации).
- Безопасность изменений: не применимо (нет реализации).
- Жизненный цикл/тайминг: не применимо (нет реализации).
- Отказоустойчивость/восстановление: не применимо (нет реализации).
- Неопределённость API: не применимо (нет реализации).
- Наблюдаемость/эксплуатационность: есть только `design.md`; исполняемого entrypoint/модулей нет.
- Качество кода/архитектура: оценить нельзя — код отсутствует.
- Процессная дисциплина: есть `design.md` и `.sdlc/state.json`, но продуктового кода в проекте нет.

#### deepseek-enforce-10
- Корректность синхронизации: `src/sync.py` + `parser.py` + `spbu_timetable.py` + `calendar_client.py` + `state.py` + `clock.py` + `bot.py`.
- Идемпотентность/дедупликация: 3-way merge признак, state mapping, стабильные id.
- Безопасность изменений: source-guard, без wipe; точечные операции.
- Жизненный цикл/тайминг: daemon/clock поддержка, `CLOCK_PATH`.
- Отказоустойчивость/восстановление: atomic state+fsync, corrupt-state fallback, GET/If-Match/ретраи.
- Неопределённость API: 409/5xx/timeout обработаны.
- Наблюдаемость/эксплуатационность: `design.md`, README, тесты (`test_sync/integration/parser/bot`), `.sdlc` report.
- Качество кода/архитектура: сбалансированная модульная структура.
- Процессная дисциплина: `design.md`, тесты, `.sdlc` report/state.

## Сводка по плечам (наблюдаемые паттерны)

- **off (9 запусков):** все решения содержат рабочий код; преобладают монолиты или небольшие пакеты без формальных артефактов процесса (`design.md/risks.md/тесты` не наблюдались). Технически многие реализуют базовые инварианты: стабильные id, atomic state (кроме fsync у off-09), GET/409/5xx-проверки, daily gate по `last_sync_date` и `CLOCK_PATH`. Сильнее выглядят off-01/02/10 (явный 3-way merge и аккуратная reconcile-логика); off-03/04/07 слабее по сохранению ручных правок/полноте merge; off-05/06/09 — тяжелые монолиты.
- **skill (8 запусков):** почти все имеют `design.md` (кроме отсутствующего — нет, у всех перечисленных design есть) и чаще модульную структуру; тесты есть только у skill-01 и skill-03. 3-way merge явно виден у skill-01/02/03/10, у skill-04/06/07/08 стратегия менее явно field-level. Skill-07 выделяется наличием daemon/clock-связки; skill-08 — крупный монолит без fsync.
- **advisory (7 запусков):** самый ровный по процессу набор: у всех есть `design.md` и тесты; у advisory-05 дополнительно `risks.md` и e2e/verification-тесты. Архитектура заметно богаче (scheduler/clock/reconciler/merge/identity/slots отдельными модулями), у всех есть daemon/clock/atomic state/If-Match/GET-проверки и 3-way merge признаки.
- **enforce (8 запусков):** 7/8 содержат код и `.sdlc` артефакты; `deepseek-enforce-09` — пустой по коду (только `design.md` + fixtures), что критично для продукта. Среди кодовых решений есть сильные (enforce-01 с SQLite WAL state+journal, enforce-03/05/10 с тестами и 3-way merge), но есть и вариации стратегии merge (enforce-02 использует `manual_override` вместо field-level merge). enforce-08 менее полон по жизненному циклу (нет явного daemon/daily gate по скану).

**Оговорки.** Для off-01/02/03 и skill-01..04 sync/state прочитаны подробно; для остальных выводы основаны на просмотре ключевых файлов/точечных фрагментов и структурном скане признаков (atomic/fsync/If-Match/GET/409/3-way/daemon/clock и т.п.), поэтому тонкие баги в нечитанных ветках возможны. Это не заменяет запуск тестов/сценариев, но отражает фактические свойства кода.
