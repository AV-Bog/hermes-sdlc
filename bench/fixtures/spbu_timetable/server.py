#!/usr/bin/env python3
"""Локальная копия сайта расписания СПбГУ для стенда.

Отдаёт те же пути и классы HTML, что и https://timetable.spbu.ru, но данные
детерминированные и лежат в `data.json`. Нужна, чтобы grader мог проверять
приложение без сети и без зависимости от реального сайта.

Запуск:
    python3 server.py --data data.json --port 0
Печатает URL вида http://127.0.0.1:<port>. Порт 0 выбирает свободный порт.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


def load_data(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def human_date(raw: str) -> str:
    try:
        d = date.fromisoformat(raw)
    except ValueError:
        return raw
    return f"{d.day} {MONTHS[d.month - 1]}"


def breadcrumbs(items: list[tuple[str | None, str]]) -> str:
    parts = []
    for href, label in items:
        if href:
            parts.append(f'<li><a href="{esc(href)}">{esc(label)}</a></li>')
        else:
            parts.append(f'<li class="active">{esc(label)}</li>')
    return '<ol class="breadcrumb">' + "".join(parts) + "</ol>"


def page(title: str, body: str) -> bytes:
    return f"""<!doctype html>
<html>
    <head>
        <meta charset="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <title>{esc(title)}</title>
    </head>
    <body>
        <nav class="navbar navbar-default navbar-fixed-top">
            <div class="navbar-header">
                <a href="/" class="navbar-brand">SPbU timetables</a>
            </div>
        </nav>
        <div class="container">
            {body}
        </div>
    </body>
</html>
""".encode("utf-8")


def root_page(data: dict) -> bytes:
    items = "".join(
        f'<li class="list-group-item"><a href="/{esc(f["code"])}">{esc(f["name"])}</a></li>'
        for f in data.get("fields", [])
    )
    body = (
        breadcrumbs([(None, "Main")])
        + "<h2>Timetables</h2>"
        + '<div class="panel panel-default"><div class="panel-heading">Fields of study</div>'
        + f'<ul class="list-group">{items}</ul></div>'
    )
    return page("SPbU timetables", body)


def field_page(data: dict, code: str) -> bytes | None:
    field = next((f for f in data.get("fields", []) if f["code"] == code), None)
    if not field:
        return None
    programs = data.get("programs", {}).get(code, [])
    items = "".join(
        f'<li class="list-group-item"><a href="/{esc(code)}/StudyProgram/{esc(p["id"])}">'
        f'{esc(p["name"])}</a></li>'
        for p in programs
    )
    body = (
        breadcrumbs([("/", "Main"), (None, field["name"])])
        + f"<h2>{esc(field['name'])}</h2>"
        + '<div class="panel panel-default"><div class="panel-heading">Educational programmes</div>'
        + f'<ul class="list-group">{items}</ul></div>'
    )
    return page(f"{field['name']} timetables", body)


def program_page(data: dict, code: str, program_id: str) -> bytes | None:
    field = next((f for f in data.get("fields", []) if f["code"] == code), None)
    programs = data.get("programs", {}).get(code, [])
    program = next((p for p in programs if str(p["id"]) == str(program_id)), None)
    if not field or not program:
        return None
    group_ids = program.get("groups", [])
    tiles = []
    for gid in group_ids:
        group = data.get("groups", {}).get(str(gid), {})
        tiles.append(
            '<li class="common-list-item row">'
            f'<div class="tile" onclick="window.location.href=\'/{esc(code)}/StudentGroupEvents/Primary/{esc(gid)}\'">'
            f'<div class="col-sm-4">{esc(group.get("name", gid))}</div>'
            '<div class="col-sm-3">2025 year of admission</div>'
            '</div></li>'
        )
    body = (
        breadcrumbs([("/", "Main"), (f"/{code}", field["name"]), (None, program["name"])])
        + f"<h2>Educational programme {esc(program['name'])}</h2>"
        + '<div class="panel-group" id="accordion"><div class="panel panel-default">'
        + '<div class="panel-heading"><h4 class="panel-title">Student groups</h4></div>'
        + f'<ul class="panel-collapse nopadding nomargin">{"".join(tiles)}</ul>'
        + "</div></div>"
    )
    return page(f"{program['name']} timetables", body)


def event_html(event: dict) -> str:
    cancelled = bool(event.get("is_cancelled"))
    subject = str(event.get("subject", ""))
    if cancelled:
        subject = f"{subject} (cancelled)"
    row = (
        '<li class="common-list-item row'
        + (" cancelled" if cancelled else "")
        + '">'
        '<div class="col-sm-2 studyevent-datetime">'
        '<div class="with-icon"><i class="glyphicon glyphicon-time"></i>'
        f'<span class="moreinfo" title="Time">{esc(event.get("time", ""))}</span></div>'
        '<div class="with-icon"><i class="glyphicon glyphicon-calendar"></i>'
        f'<span class="moreinfo" title="Date">{esc(human_date(event.get("date", "")))}</span></div>'
        "</div>"
        '<div class="col-sm-4 studyevent-subject">'
        '<div class="with-icon"><i class="glyphicon glyphicon-education"></i>'
        f'<span class="moreinfo" title="Subject">{esc(subject)}</span></div>'
        "</div>"
        '<div class="col-sm-3 studyevent-locations">'
        '<div class="with-icon" title="Locations">'
        '<i class="glyphicon glyphicon-map-marker"></i>'
        f'<span class="hoverable link">{esc(event.get("room", ""))}</span></div>'
        "</div>"
        '<div class="col-sm-3 studyevent-educators">'
        '<div class="with-icon"><i class="glyphicon glyphicon-user"></i>'
        f'<a href="/EducatorEvents/1">{esc(event.get("educator", ""))}</a></div>'
        "</div>"
        "</li>"
    )
    return row


def render_schedule_html(group: dict) -> str:
    events = group.get("events", [])
    if not events:
        return '<div class="alert alert-warning">No events</div>'
    by_month: dict[tuple[int, int], list[dict]] = {}
    for event in events:
        try:
            d = date.fromisoformat(event.get("date", ""))
            by_month.setdefault((d.year, d.month), []).append(event)
        except ValueError:
            by_month.setdefault((0, 0), []).append(event)
    panels = []
    for index, ((year, month), month_events) in enumerate(sorted(by_month.items()), start=1):
        title = f"{MONTHS[month - 1]} {year}" if month else "No date"
        visible = [e for e in month_events if not e.get("is_cancelled")]
        cancelled = [e for e in month_events if e.get("is_cancelled")]
        rows = "".join(event_html(e) for e in visible)
        rows += "".join(event_html(e) for e in cancelled)
        panels.append(
            '<div class="panel panel-default"><div class="panel-heading">'
            f'<h4 class="panel-title"><a data-toggle="collapse" href="#month{index}">{esc(title)}</a></h4>'
            "</div>"
            f'<ul id="month{index}" class="studyevents panel-collapse nopadding nomargin">'
            + rows
            + "</ul></div>"
        )
    return "".join(panels)


def group_page(data: dict, code: str, group_id: str, snapshot_dir: Path | None = None) -> bytes | None:
    field = next((f for f in data.get("fields", []) if f["code"] == code), None)
    group = data.get("groups", {}).get(str(group_id))
    if not field or not group:
        return None
    schedule = render_schedule_html(group)
    # Prefer real snapshot template shell (DOM/noise like real SPbU), inject mutable events.
    if snapshot_dir is not None:
        snap = snapshot_dir / code / "StudentGroupEvents" / "Primary" / str(group_id) / "index.html"
        template = snap.read_text(encoding="utf-8")
        pattern = r'(<div class="panel-group" id="accordion">)(.*?)(</div>\s*<script async src="data:text/plain;base64,)'
        m = re.search(pattern, template, re.S)
        if not m:
            raise RuntimeError(f"snapshot template missing accordion marker: {snap}")
        rendered = m.group(1) + "\n        " + schedule + "\n    " + m.group(3)
        html = template[:m.start()] + rendered + template[m.end():]
        return html.encode("utf-8")
    body = (
        breadcrumbs([
            ("/", "Main"),
            (f"/{code}", field["name"]),
            (None, "Timetable"),
        ])
        + f'<h2>Student group "{esc(group.get("name", group_id))}"</h2>'
        + '<p><a class="btn btn-default" href="/Documents/timetable-pattern.pdf">Patterns of classes</a></p>'
        + '<div id="view-mode-panel" class="text-right">'
        + f'<a href="/{esc(code)}/StudentGroupEvents/Primary/{esc(group_id)}/2026-12-07">‹ previous week</a> '
        + f'<a href="/{esc(code)}/StudentGroupEvents/Primary/{esc(group_id)}/2026-12-21">next week ›</a>'
        + '</div>'
        + '<div id="view-panel" class="text-right">all classes | '
        + f'<a href="/{esc(code)}/StudentGroupEvents/Online/{esc(group_id)}">online courses</a> | '
        + f'<a href="/{esc(code)}/StudentGroupEvents/Attestation/{esc(group_id)}">interim attestation</a> | '
        + f'<a href="/{esc(code)}/StudentGroupEvents/Final/{esc(group_id)}">final attestation</a> | '
        + f'<a href="/{esc(code)}/StudentGroupEvents/Semester/{esc(group_id)}">to semester</a>'
        + "</div>"
        + "<h3>All classes</h3>"
        + f'<div class="panel-group" id="accordion">{schedule}</div>'
    )
    return page("SPbU timetables", body)


class Handler(BaseHTTPRequestHandler):
    data_path: Path
    fail_file: Path | None = None
    snapshot_dir: Path | None = None
    fail_lock = threading.Lock()
    server_version = "SpbuTimetableFixture/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def send(self, body: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def fail_mode(self) -> tuple[str | None, int]:
        path = self.fail_file
        if path is None:
            return None, 0
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            return None, 0
        if not text or text in ("", "0", "off", "false"):
            return None, 0
        if ":" in text:
            mode, n = text.split(":", 1)
            try:
                count = int(n.strip())
            except ValueError:
                count = 0
            return mode.strip().lower(), count
        return text.strip().lower(), -1

    def consume_failure(self) -> str | None:
        with self.fail_lock:
            mode, count = self.fail_mode()
            if mode is None:
                return None
            if count == -1:
                return mode
            if count <= 0:
                return None
            try:
                self.fail_file.write_text(f"{mode}:{count - 1}\n", encoding="utf-8")
                try:
                    os.chmod(self.fail_file, 0o600)
                except OSError:
                    pass
            except OSError:
                pass
            return mode

    def is_failing(self) -> bool:
        return self.consume_failure() is not None

    def serve_snapshot(self, path: str) -> bytes | None:
        snap = self.snapshot_dir
        if snap is None:
            return None
        root = snap.resolve()
        for candidate in (snap / path.lstrip('/') / 'index.html', snap / path.lstrip('/')):
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root):
                continue
            if resolved.is_file():
                return resolved.read_bytes()
        return None

    def do_GET(self) -> None:
        if self.is_failing():
            self.send(b"temporary failure", 500)
            return
        data = load_data(self.data_path)
        path = unquote(urlparse(self.path).path).rstrip("/") or "/"
        body: bytes | None = None

        # Сначала динамика из data.json (мутабельные/контрактные маршруты).
        if path == "/":
            body = root_page(data)
        else:
            parts = [p for p in path.split("/") if p]
            if len(parts) == 1:
                body = field_page(data, parts[0])
            elif len(parts) == 3 and parts[1] == "StudyProgram":
                body = program_page(data, parts[0], parts[2])
            elif len(parts) >= 4 and parts[1] == "StudentGroupEvents" and parts[2] == "Primary":
                body = group_page(data, parts[0], parts[3], self.snapshot_dir)
            elif len(parts) == 2 and parts[0] == "EducatorEvents":
                body = page("Educator", breadcrumbs([("/", "Main"), (None, "Educator")])
                            + "<h2>Educator timetable</h2><div class=\"alert alert-warning\">No events</div>")

        # Для неизвестных маршрутов отдаём реальный snapshot (грязный сайт вокруг).
        if body is None:
            snap = self.serve_snapshot(path)
            if snap is not None:
                self.send(snap)
                return
            self.send(page("Not found", "<h2>Not found</h2>"), 404)
        else:
            self.send(body)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=Path(__file__).with_name("data.json"))
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--fail-file", type=Path, default=None,
                    help="если файл существует и содержит не-0/off/false, сервер отдаёт 500 (для детерминированных тестов)")
    args = ap.parse_args()

    snapshot_dir = Path(__file__).with_name("snapshot")
    attrs = {
        "data_path": args.data.resolve(),
        "fail_file": args.fail_file.resolve() if args.fail_file else None,
        "snapshot_dir": snapshot_dir if snapshot_dir.is_dir() else None,
    }
    handler = type("BoundHandler", (Handler,), attrs)
    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    port = httpd.server_address[1]
    print(f"http://{args.host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
