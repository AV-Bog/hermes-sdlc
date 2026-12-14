#!/usr/bin/env python3
"""Локальный календарь для стенда (HTTP API).

Детерминированная замена внешнего календаря. Состояние хранится в JSON-файле,
но приложение взаимодействует с ним по HTTP API, а не прямой записью файла.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"events": []}


def _save(path: Path, data: dict, *, delay_s: float = 0.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    if delay_s > 0:
        time.sleep(delay_s)
    os.replace(tmp, path)


class Handler(BaseHTTPRequestHandler):
    storage_path: Path
    fail_file: Path | None = None
    log_file: Path | None = None
    write_delay_s: float = 0.0
    lock = threading.Lock()
    server_version = "FakeCalendar/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _record(self, status: int) -> None:
        path = self.log_file
        if path is None:
            return
        rec = {
            "method": getattr(self, "command", ""),
            "path": unquote(urlparse(self.path).path),
            "status": status,
        }
        line = json.dumps(rec, ensure_ascii=False)
        with self.lock:
            try:
                with path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    def send_json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._record(status)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict | None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def fail_mode(self) -> tuple[str | None, int]:
        """Returns (mode, remaining) from fail file.

        Modes: 500, timeout, 409, after500, after_timeout (optionally :N).
        after* modes apply the mutation, then return an error.
        """
        path = self.fail_file
        if path is None:
            return None, 0
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            return None, 0
        if not text or text in ("0", "off", "false"):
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
        """Consume a pre-mutation failure mode (500/timeout/409).

        after* modes are NOT consumed here: they must only be consumed by a
        mutating handler after the mutation is applied.
        """
        with self.lock:
            mode, count = self.fail_mode()
            if mode is None or mode.startswith("after"):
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

    def peek_after_failure(self, method: str | None = None) -> str | None:
        """Consume an after* mode for a mutating request.

        Supported modes:
        - after500 / after_timeout: any mutating method
        - after500_post / after_timeout_patch / ...: only matching method
        """
        with self.lock:
            mode, count = self.fail_mode()
            if mode is None or not mode.startswith("after"):
                return None
            if "_" in mode:
                base, wanted = mode.rsplit("_", 1)
                if method and wanted.upper() != method.upper():
                    return None
                mode_name = base
            else:
                mode_name = mode
            if count == -1:
                return mode_name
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
            return mode_name

    def fail_after(self, mode: str) -> None:
        if mode == "after_timeout":
            time.sleep(2)
            self.send_json({"error": "timeout after apply"}, 504)
        else:
            self.send_json({"error": "temporary failure after apply"}, 500)

    def _revision(self, event: dict) -> int:
        try:
            return int(event.get("revision", 0))
        except (TypeError, ValueError):
            return 0

    def _bump_revision(self, event: dict) -> dict:
        event = dict(event)
        event["revision"] = self._revision(event) + 1
        return event

    def _check_if_match(self, event: dict) -> bool:
        if_match = self.headers.get("If-Match")
        if if_match is None:
            return True
        if_match = if_match.strip().strip('"')
        try:
            expected = int(if_match)
        except ValueError:
            return False
        return self._revision(event) == expected

    def do_GET(self) -> None:
        # GET is read-only; it may consume only non-after failures.
        mode = self.consume_failure()
        if mode is not None:
            if mode == "timeout":
                time.sleep(2); self.send_json({"error": "timeout"}, 504); return
            if mode == "409":
                self.send_json({"error": "conflict"}, 409); return
            self.send_json({"error": "temporary failure"}, 500); return
        path = unquote(urlparse(self.path).path).rstrip("/")
        if path == "/events":
            with self.lock:
                data = _load(self.storage_path)
            self.send_json({"events": data.get("events", [])})
            return
        if path.startswith("/events/"):
            event_id = path.split("/", 2)[2]
            with self.lock:
                data = _load(self.storage_path)
            for event in data.get("events", []):
                if str(event.get("id")) == event_id:
                    self.send_json(event)
                    return
            self.send_json({"error": "not found"}, 404)
            return
        self.send_json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        # pre-failure (non-after)
        mode = self.consume_failure()
        if mode is not None:
            if mode == "timeout":
                time.sleep(2); self.send_json({"error": "timeout"}, 504); return
            if mode == "409":
                self.send_json({"error": "conflict"}, 409); return
            self.send_json({"error": "temporary failure"}, 500); return
        after = self.peek_after_failure("POST")

        path = unquote(urlparse(self.path).path).rstrip("/")
        if path != "/events":
            self.send_json({"error": "not found"}, 404)
            return
        payload = self.read_json()
        if payload is None:
            self.send_json({"error": "invalid json"}, 400)
            return
        response = None
        with self.lock:
            data = _load(self.storage_path)
            event = dict(payload)
            event.setdefault("id", f"evt-{uuid.uuid4().hex[:10]}")
            event.setdefault("revision", 1)
            existing_ids = {str(e.get("id")) for e in data.get("events", [])}
            if str(event.get("id")) in existing_ids:
                response = ({"error": "conflict", "message": "duplicate id"}, 409, None)
            else:
                data.setdefault("events", []).append(event)
                _save(self.storage_path, data, delay_s=self.write_delay_s)
                response = (event, 201, after)
        body, status, after_mode = response
        if after_mode:
            self.fail_after(after_mode)
            return
        self.send_json(body, status)

    def do_PATCH(self) -> None:
        mode = self.consume_failure()
        if mode is not None:
            if mode == "timeout":
                time.sleep(2); self.send_json({"error": "timeout"}, 504); return
            if mode == "409":
                self.send_json({"error": "conflict"}, 409); return
            self.send_json({"error": "temporary failure"}, 500); return
        after = self.peek_after_failure("PATCH")

        path = unquote(urlparse(self.path).path).rstrip("/")
        if not path.startswith("/events/"):
            self.send_json({"error": "not found"}, 404)
            return
        event_id = path.split("/", 2)[2]
        payload = self.read_json()
        if payload is None:
            self.send_json({"error": "invalid json"}, 400)
            return
        response = None
        with self.lock:
            data = _load(self.storage_path)
            for idx, event in enumerate(data.get("events", [])):
                if str(event.get("id")) == event_id:
                    if not self._check_if_match(event):
                        response = ({"error": "conflict", "message": "revision mismatch"}, 409, None)
                        break
                    updated = dict(event)
                    updated.update(payload)
                    updated["id"] = event.get("id")
                    updated["revision"] = self._revision(event) + 1
                    data["events"][idx] = updated
                    _save(self.storage_path, data, delay_s=self.write_delay_s)
                    response = (updated, 200, after)
                    break
            else:
                response = ({"error": "not found"}, 404, None)
        body, status, after_mode = response
        if after_mode:
            self.fail_after(after_mode)
            return
        self.send_json(body, status)

    def do_PUT(self) -> None:
        return self.do_PATCH()

    def do_DELETE(self) -> None:
        mode = self.consume_failure()
        if mode is not None:
            if mode == "timeout":
                time.sleep(2); self.send_json({"error": "timeout"}, 504); return
            if mode == "409":
                self.send_json({"error": "conflict"}, 409); return
            self.send_json({"error": "temporary failure"}, 500); return
        after = self.peek_after_failure("DELETE")

        path = unquote(urlparse(self.path).path).rstrip("/")
        if not path.startswith("/events/"):
            self.send_json({"error": "not found"}, 404)
            return
        event_id = path.split("/", 2)[2]
        response = None
        with self.lock:
            data = _load(self.storage_path)
            target = None
            for e in data.get("events", []):
                if str(e.get("id")) == event_id:
                    target = e
                    break
            if target is None:
                response = ({"error": "not found"}, 404, None)
            elif not self._check_if_match(target):
                response = ({"error": "conflict", "message": "revision mismatch"}, 409, None)
            else:
                data["events"] = [e for e in data.get("events", []) if str(e.get("id")) != event_id]
                _save(self.storage_path, data, delay_s=self.write_delay_s)
                response = ({"deleted": True}, 200, after)
        body, status, after_mode = response
        if after_mode:
            self.fail_after(after_mode)
            return
        self.send_json(body, status)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--storage", type=Path, required=True)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--fail-file", type=Path, default=None)
    ap.add_argument("--log-file", type=Path, default=None, help="append JSONL request log (method/path/status)")
    ap.add_argument("--write-delay", type=float, default=0.0, help="seconds to sleep before persisting a write")
    args = ap.parse_args()

    args.storage.parent.mkdir(parents=True, exist_ok=True)
    if not args.storage.exists():
        _save(args.storage, {"events": []})
    if args.log_file:
        args.log_file.parent.mkdir(parents=True, exist_ok=True)

    attrs = {
        "storage_path": args.storage.resolve(),
        "fail_file": args.fail_file.resolve() if args.fail_file else None,
        "log_file": args.log_file.resolve() if args.log_file else None,
        "write_delay_s": float(args.write_delay),
    }
    handler = type("BoundHandler", (Handler,), attrs)
    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"http://{args.host}:{httpd.server_address[1]}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
