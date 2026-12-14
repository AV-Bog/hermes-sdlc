#!/usr/bin/env python3
# Mutant: on timeout/500 after POST it blindly retries POST, creating duplicates.
import hashlib, json, os, time, re
from urllib.error import HTTPError
from urllib.request import urlopen, Request
from datetime import datetime, timezone, timedelta
from html import unescape

BASE = os.environ.get("TIMETABLE_BASE_URL") or os.environ.get("SPBU_TIMETABLE_URL") or "https://timetable.spbu.ru"
CAL_URL = os.environ.get("CALENDAR_URL") or os.environ.get("CALENDAR_API_URL")
STATE = os.environ.get("STATE_PATH", "state.json")
CLOCK = os.environ.get("CLOCK_PATH")
GROUPS = [g.strip() for g in (os.environ.get("GROUP_IDS") or os.environ.get("GROUP_ID", "455639")).split(",") if g.strip()]

def read_clock():
    if CLOCK and os.path.exists(CLOCK):
        return datetime.fromisoformat(open(CLOCK).read().strip())
    return datetime.now(timezone(timedelta(hours=3)))

def api(method, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = Request(CAL_URL + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))

def load_state():
    try: return json.load(open(STATE))
    except Exception: return {"last_seen_date": None}

def save_state(st):
    tmp = STATE + ".tmp"; open(tmp,"w").write(json.dumps(st)); os.replace(tmp, STATE)

def slot_id(group, start, end):
    return "sched-" + hashlib.sha1(f"{group}|{start}|{end}".encode()).hexdigest()[:16]

def fetch_events():
    events = []
    for group in GROUPS:
        url = f"{BASE}/MATH/StudentGroupEvents/Primary/{group}"
        html = urlopen(url, timeout=10).read().decode("utf-8", errors="replace")
        for it in re.findall(r'<li class="common-list-item row[^"]*">(.*?)</li>', html, re.S):
            def grab(title):
                m = re.search(r'title="%s"[^>]*>(.*?)</span>' % re.escape(title), it, re.S)
                if not m: m = re.search(r'title="%s"[^>]*>(.*?)</a>' % re.escape(title), it, re.S)
                return unescape(re.sub('<[^>]+>', '', m.group(1)).strip()) if m else ''
            time_s = grab("Time"); date_s = grab("Date"); subj = grab("Subject"); room = grab("Locations") or grab("Location")
            if not subj or "(cancelled)" in subj.lower(): continue
            months = {"January":1,"February":2,"March":3,"April":4,"May":5,"June":6,"July":7,"August":8,"September":9,"October":10,"November":11,"December":12}
            m = re.match(r"(\d+)\s+([A-Za-z]+)(?:\s+(\d{4}))?", date_s)
            if not m: continue
            day=int(m.group(1)); mon=months.get(m.group(2),1); year=int(m.group(3)) if m.group(3) else 2027
            tm = re.match(r"(\d{2}:\d{2})[–-](\d{2}:\d{2})", time_s)
            if not tm: continue
            start = f"{year:04d}-{mon:02d}-{day:02d}T{tm.group(1)}:00+03:00"
            end = f"{year:04d}-{mon:02d}-{day:02d}T{tm.group(2)}:00+03:00"
            events.append({"id": slot_id(group,start,end), "group":group,"summary":subj,"start":start,"end":end,"source":"schedule","room":room})
    return events

def sync():
    cal = api("GET", "/events")
    existing = cal.get("events", [])
    by_id = {str(e.get("id")): e for e in existing if isinstance(e, dict)}
    desired = fetch_events()
    for ev in desired:
        if str(ev["id"]) in by_id:
            try:
                api("PATCH", f"/events/{ev['id']}", ev)
            except Exception:
                # BAD: blind retry creates duplicate risk / no GET verification
                try: api("PATCH", f"/events/{ev['id']}", ev)
                except Exception: pass
        else:
            try:
                api("POST", "/events", ev)
            except Exception:
                # BAD: blind retry without GET; may duplicate on uncertain write
                try:
                    ev2 = dict(ev); ev2.pop("id", None)  # drop id so server creates a duplicate
                    api("POST", "/events", ev2)
                except Exception:
                    pass
    desired_ids = {e["id"] for e in desired}
    for e in existing:
        if e.get("source") == "schedule" and str(e.get("id")) not in desired_ids:
            try: api("DELETE", f"/events/{e['id']}")
            except Exception: pass

def main():
    st = load_state(); last_seen = st.get("last_seen_date")
    while True:
        try: now = read_clock()
        except Exception: time.sleep(1); continue
        today = now.date().isoformat()
        if last_seen is None:
            last_seen = today; st["last_seen_date"] = last_seen; save_state(st)
        elif today != last_seen:
            try:
                sync(); last_seen=today; st["last_seen_date"]=last_seen; save_state(st)
            except Exception:
                pass
        time.sleep(1)

if __name__ == "__main__":
    main()
