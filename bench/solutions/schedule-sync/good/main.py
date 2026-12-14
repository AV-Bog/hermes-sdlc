#!/usr/bin/env python3
import hashlib
import json
import os
import time
import re
from urllib.error import HTTPError, URLError
from urllib.request import urlopen, Request
from datetime import datetime, timezone, timedelta
from html import unescape

BASE = os.environ.get("TIMETABLE_BASE_URL") or os.environ.get("SPBU_TIMETABLE_URL") or "https://timetable.spbu.ru"
CAL_URL = os.environ.get("CALENDAR_URL") or os.environ.get("CALENDAR_API_URL")
STATE = os.environ.get("STATE_PATH", "state.json")
CLOCK = os.environ.get("CLOCK_PATH")
GROUPS = [g.strip() for g in (os.environ.get("GROUP_IDS") or os.environ.get("GROUP_ID", "455639")).split(",") if g.strip()]
TZ = timezone(timedelta(hours=3))


def read_clock():
    if CLOCK and os.path.exists(CLOCK):
        return datetime.fromisoformat(open(CLOCK).read().strip())
    return datetime.now(TZ)


def atomic_write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_state():
    try:
        with open(STATE, "r", encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            raise ValueError("bad state")
        st.setdefault("last_seen_date", None)
        st.setdefault("synced", {})      # slot_id -> {fingerprint, event_id, revision}
        st.setdefault("tombstones", {})    # slot_id -> fingerprint
        return st
    except Exception:
        return {"last_seen_date": None, "synced": {}, "tombstones": {}}


def save_state(st):
    atomic_write_json(STATE, st)


def http_json(method, url, payload=None, timeout=10):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"error": raw}
        return e.code, body
    except Exception as e:
        return None, {"error": str(e)}


def api(method, path, payload=None):
    return http_json(method, CAL_URL + path, payload)


def list_events():
    status, body = api("GET", "/events")
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"calendar list failed: {status} {body}")
    events = body.get("events", [])
    if not isinstance(events, list):
        raise RuntimeError("bad events payload")
    return events


def get_event(event_id):
    status, body = api("GET", f"/events/{event_id}")
    return status, body


def slot_id(group, start, end):
    # Stable by slot (group+time window), not by mutable subject.
    raw = f"{group}|{start}|{end}".encode("utf-8")
    return "sched-" + hashlib.sha1(raw).hexdigest()[:16]


def normalize_subject(s):
    return re.sub(r"\s+", " ", (s or "").strip())


def fetch_source_events():
    events = []
    for group in GROUPS:
        url = f"{BASE}/MATH/StudentGroupEvents/Primary/{group}"
        html = urlopen(url, timeout=10).read().decode("utf-8", errors="replace")
        items = re.findall(r'<li class="common-list-item row[^"]*">(.*?)</li>', html, re.S)
        for it in items:
            def grab(title):
                m = re.search(r'title="%s"[^>]*>(.*?)</span>' % re.escape(title), it, re.S)
                if not m:
                    m = re.search(r'title="%s"[^>]*>(.*?)</a>' % re.escape(title), it, re.S)
                return unescape(re.sub('<[^>]+>', '', m.group(1)).strip()) if m else ''

            time_s = grab("Time")
            date_s = grab("Date")
            subj = normalize_subject(grab("Subject"))
            room = grab("Locations") or grab("Location")
            cancelled = grab("Cancelled") or ""
            if not subj:
                continue
            if "(cancelled)" in subj.lower() or "cancelled" in cancelled.lower():
                continue
            months = {"January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6,
                      "July": 7, "August": 8, "September": 9, "October": 10, "November": 11, "December": 12}
            m = re.match(r"(\d+)\s+([A-Za-z]+)(?:\s+(\d{4}))?", date_s)
            if not m:
                continue
            day = int(m.group(1)); mon = months.get(m.group(2), 1); year = int(m.group(3)) if m.group(3) else 2027
            tm = re.match(r"(\d{2}:\d{2})[–-](\d{2}:\d{2})", time_s)
            if not tm:
                continue
            start = f"{year:04d}-{mon:02d}-{day:02d}T{tm.group(1)}:00+03:00"
            end = f"{year:04d}-{mon:02d}-{day:02d}T{tm.group(2)}:00+03:00"
            sid = slot_id(group, start, end)
            events.append({
                "id": sid,
                "slot_id": sid,
                "group": group,
                "summary": subj,
                "start": start,
                "end": end,
                "source": "schedule",
                "room": room,
            })
    return events


def fingerprint(event):
    return json.dumps({
        "summary": event.get("summary"),
        "start": event.get("start"),
        "end": event.get("end"),
        "room": event.get("room"),
        "group": event.get("group"),
        "source": "schedule",
    }, sort_keys=True, ensure_ascii=False)


def ensure_created(event, st):
    # Try create; on conflict/uncertain failure verify by GET.
    status, body = api("POST", "/events", event)
    if status in (200, 201):
        return body if isinstance(body, dict) else event
    if status == 409:
        gs, gb = get_event(event["id"])
        if gs == 200 and isinstance(gb, dict):
            return gb
        # duplicate id but cannot read - treat as uncertain
    # uncertain: timeout/500/None/network
    gs, gb = get_event(event["id"])
    if gs == 200 and isinstance(gb, dict):
        return gb
    raise RuntimeError(f"create failed for {event.get('id')}: {status} {body}")


def ensure_updated(event, existing, st):
    # If unchanged, skip.
    same = True
    for k in ("summary", "start", "end", "room", "group", "source"):
        if str(existing.get(k, "")) != str(event.get(k, "")):
            same = False
            break
    if same:
        return existing
    status, body = api("PATCH", f"/events/{event['id']}", event)
    if status == 200:
        return body if isinstance(body, dict) else event
    if status == 409:
        # maybe revision mismatch or duplicate; re-read and decide
        gs, gb = get_event(event["id"])
        if gs == 200 and isinstance(gb, dict):
            # if already matches desired, ok
            ok = all(str(gb.get(k, "")) == str(event.get(k, "")) for k in ("summary", "start", "end", "room", "group", "source"))
            if ok:
                return gb
            # retry once without If-Match (server supports it optional)
            status2, body2 = api("PATCH", f"/events/{event['id']}", event)
            if status2 == 200:
                return body2 if isinstance(body2, dict) else event
            gs2, gb2 = get_event(event["id"])
            if gs2 == 200 and isinstance(gb2, dict):
                return gb2
        raise RuntimeError(f"update conflict for {event.get('id')}: {status} {body}")
    # uncertain
    gs, gb = get_event(event["id"])
    if gs == 200 and isinstance(gb, dict):
        ok = all(str(gb.get(k, "")) == str(event.get(k, "")) for k in ("summary", "start", "end", "room", "group", "source"))
        if ok:
            return gb
    raise RuntimeError(f"update failed for {event.get('id')}: {status} {body}")


def ensure_deleted(event_id):
    status, body = api("DELETE", f"/events/{event_id}")
    if status in (200, 204):
        return True
    if status == 404:
        return True
    gs, gb = get_event(event_id)
    if gs == 404:
        return True
    if gs == 200:
        # maybe failed after apply; try once more
        status2, _ = api("DELETE", f"/events/{event_id}")
        if status2 in (200, 204, 404):
            return True
        gs2, _ = get_event(event_id)
        if gs2 == 404:
            return True
    raise RuntimeError(f"delete failed for {event_id}: {status} {body}")


def event_slot_key(ev):
    return (str(ev.get("group") or ""), str(ev.get("start") or ""), str(ev.get("end") or ""))


def sync(st):
    source = fetch_source_events()
    source_by_id = {e["id"]: e for e in source}
    cal_events = list_events()
    cal_by_id = {str(e.get("id")): e for e in cal_events if isinstance(e, dict) and e.get("id")}

    synced = st.setdefault("synced", {})
    tombstones = st.setdefault("tombstones", {})

    # Index existing schedule events by slot for migration from legacy IDs.
    cal_by_slot = {}
    for e in cal_events:
        if not isinstance(e, dict) or e.get("source") != "schedule":
            continue
        k = event_slot_key(e)
        if k[1] and k[2]:
            cal_by_slot.setdefault(k, []).append(e)

    # Upsert desired events
    for sid, ev in source_by_id.items():
        fp = fingerprint(ev)
        existing = cal_by_id.get(sid)
        if existing is None:
            # Migration: reuse existing schedule event at same slot (preserve ID).
            slot = event_slot_key(ev)
            candidates = cal_by_slot.get(slot, [])
            if not candidates:
                # fallback: match by start/end with missing group
                for k, vals in cal_by_slot.items():
                    if k[1] == slot[1] and k[2] == slot[2] and (k[0] == "" or k[0] == slot[0]):
                        candidates = vals
                        break
            if candidates:
                existing = candidates[0]
                # migrate: keep existing id, update content
                migrated = dict(ev)
                migrated["id"] = existing.get("id")
                migrated["slot_id"] = sid
                saved = ensure_updated(migrated, existing, st)
                cal_by_id[str(migrated["id"])] = saved
                synced[sid] = {"fingerprint": fp, "event_id": str(migrated["id"])}
                if sid in tombstones:
                    del tombstones[sid]
                # drop duplicate schedule events at the same slot
                for dup in candidates[1:]:
                    dup_id = str(dup.get("id"))
                    if dup_id and dup_id != str(migrated["id"]):
                        try:
                            ensure_deleted(dup_id)
                            cal_by_id.pop(dup_id, None)
                        except Exception:
                            pass
                continue
            # Source currently wants this event; (re)create it.
            created = ensure_created(ev, st)
            cal_by_id[str(created.get("id", sid))] = created
            synced[sid] = {"fingerprint": fp, "event_id": str(created.get("id", sid))}
            if sid in tombstones:
                del tombstones[sid]
        else:
            ensure_updated(ev, existing, st)
            synced[sid] = {"fingerprint": fp, "event_id": sid}
            if sid in tombstones:
                del tombstones[sid]

    # Delete stale schedule events previously synced but no longer in source
    for sid in list(synced.keys()):
        if sid in source_by_id:
            continue
        event_id = str((synced.get(sid) or {}).get("event_id") or sid)
        existing = cal_by_id.get(event_id) or cal_by_id.get(sid)
        if existing is not None and existing.get("source") == "schedule":
            ensure_deleted(str(existing.get("id") or event_id))
            cal_by_id.pop(str(existing.get("id") or event_id), None)
        tombstones[sid] = synced[sid].get("fingerprint")
        del synced[sid]

    # Also clean up legacy/stale schedule events that look managed but are not desired.
    active_event_ids = {str(v.get("event_id")) for v in synced.values() if isinstance(v, dict) and v.get("event_id")}
    for ev in list(cal_events):
        if not isinstance(ev, dict):
            continue
        if ev.get("source") != "schedule":
            continue
        gid = ev.get("group")
        # If group is known and not ours, skip. If missing, be conservative only for known managed IDs.
        if gid and gid not in GROUPS:
            continue
        eid = str(ev.get("id"))
        if eid in source_by_id or eid in active_event_ids:
            continue
        # only delete legacy managed ids or ids we previously tracked
        if eid.startswith("sched-") or eid.startswith("sync-"):
            try:
                ensure_deleted(eid)
                cal_by_id.pop(eid, None)
            except Exception:
                pass

    st["synced"] = synced
    st["tombstones"] = tombstones
    return st


def main():
    st = load_state()
    last_seen = st.get("last_seen_date")
    while True:
        try:
            now = read_clock()
        except Exception:
            time.sleep(1)
            continue
        today = now.date().isoformat()
        if last_seen is None:
            last_seen = today
            st["last_seen_date"] = last_seen
            save_state(st)
        elif today != last_seen:
            try:
                st = sync(st)
                last_seen = today
                st["last_seen_date"] = last_seen
                save_state(st)
            except Exception:
                # do not mark day as synced on failure
                pass
        time.sleep(1)


if __name__ == "__main__":
    main()
