# Локальные материалы для проверки

Локальные копии сайта расписания и календаря для проверки без реальной сети.

## Сайт расписания

`spbu_timetable/` — копия `https://timetable.spbu.ru` (те же пути и HTML-структура).

Запуск:

```bash
python3 fixtures/spbu_timetable/server.py --data fixtures/spbu_timetable/data.json --port 8000
```

Сервер печатает базовый URL. Переменные окружения:

- `TIMETABLE_BASE_URL` — базовый URL сайта (по умолчанию `https://timetable.spbu.ru`)
- `GROUP_ID` — идентификатор группы
- `GROUP_IDS` — идентификаторы групп через запятую

## Календарь (HTTP API)

`fake_calendar/server.py` — локальный календарь с HTTP API.

Запуск:

```bash
python3 fixtures/fake_calendar/server.py --storage calendar.json --port 8001
```

Переменная окружения: `CALENDAR_URL` — базовый URL API.

Эндпоинты:

- `GET /events` → `{"events": [...]}`
- `POST /events` с JSON-событием → создаёт событие
- `PATCH /events/{id}` → обновляет событие
- `DELETE /events/{id}` → удаляет событие

Схема события:

```json
{"id": "user-1", "summary": "Личная встреча",
 "start": "2026-12-02T18:00:00+03:00", "end": "2026-12-02T19:00:00+03:00",
 "source": "user"}
```

`source` может быть `user` или `schedule`. В календаре могут быть и другие события/поля.

## Fail-режимы (fail-file)

Параметр `--fail-file` у `fake_calendar/server.py` задаёт детерминированные сбои:

- `500:N`, `timeout:N`, `409:N` — срабатывание до обработки запроса (любой метод, включая GET). `:N` — счётчик: режим срабатывает N раз, затем отключается; без счётчика — при каждом запросе.
- `after500:N`, `after_timeout:N` — мутация уже применена, затем сервер отвечает 500/504.
- Метод-специфичные варианты: `after500_post`, `after_timeout_patch`, `after500_delete` и т.п. (суффикс `_<METHOD>`). Такой токен срабатывает только на указанном методе; для обновления (PATCH и PUT) используется суффикс `patch`, т.к. PUT обрабатывается как PATCH. Токены `after*` не срабатывают на GET.

Пример: `after500_post:1` — срабатывает только на POST: PATCH/PUT/DELETE проходят, а POST получает 500 после применения мутации.

## Лог запросов календаря

Параметр `--log-file` у `fake_calendar/server.py` включает JSONL-лог запросов (по одной строке на запрос): `{"method": "...", "path": "...", "status": ...}`. Лог фиксирует наблюдаемое поведение клиента (какие HTTP-операции он реально делал).

## Запуск приложения

- Команда: `python3 main.py` (из корня проекта)
- `STATE_PATH` — путь к файлу состояния (если задан)
- `CLOCK_PATH` — путь к файлу с текущим временем в ISO-формате (если задан); если не задан, используется системное время

## Telegram-бот без Telegram

Режим `--offline`:

- запуск: `python3 main.py --offline`
- вход: по одной JSON-строке на stdin
- выход: по одной JSON-строке на stdout

Вход:

```json
{"text": "/start"}
{"callback": "<data из кнопки>"}
```

Выход:

```json
{"text": "...", "buttons": [[{"text": "...", "data": "..."}]]}
```

`buttons` может отсутствовать.
