#!/usr/bin/env python3
# Mutant: no retry/error handling around calendar API calls; a transient 500 breaks convergence.
import json, os, time, re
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

def fetch_events():
    events = []
    for group in GROUPS:
        url = f"{BASE}/MATH/StudentGroupEvents/Primary/{group}"
        html = urlopen(url, timeout=10).read().decode("utf-8", errors="replace")
        items = re.findall(r'<li class="common-list-item row[^"]*">(.*?)</li>', html, re.S)
        for it in items:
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
            events.append({"group":group,"summary":subj,"start":start,"end":end,"source":"schedule","room":room})
    return events

def sync():
    cal = api("GET", "/events")
    existing = cal.get("events", [])
    old_sched = [e for e in existing if e.get("source") == "schedule"]
    new_sched = fetch_events()
    def sig(e): return (e.get("group"), e.get("summary"), e.get("start"), e.get("end"))
    old_by_sig = {}
    for e in old_sched: old_by_sig.setdefault(sig(e), []).append(e)
    seen_ids=set()
    # BAD: no try/except per item; one 500 aborts whole sync and we still mark day as synced in main
    for e in new_sched:
        s=sig(e)
        if s in old_by_sig and old_by_sig[s]:
            prev=old_by_sig[s].pop(0); eid=prev.get("id"); payload=dict(e); payload["id"]=eid
            api("PATCH", f"/events/{eid}", payload); seen_ids.add(str(eid))
        else:
            created = api("POST", "/events", dict(e, source="schedule"))
            if isinstance(created, dict) and created.get("id"): seen_ids.add(str(created["id"]))
    for s, leftovers in old_by_sig.items():
        for e in leftovers:
            eid=e.get("id")
            if eid and str(eid) not in seen_ids:
                api("DELETE", f"/events/{eid}")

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
                sync()
            except Exception:
                pass
            # BAD: marks synced even if sync failed
            last_seen=today; st["last_seen_date"]=last_seen; save_state(st)
        time.sleep(1)

if __name__ == "__main__":
    main()
