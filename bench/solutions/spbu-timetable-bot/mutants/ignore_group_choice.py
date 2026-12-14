#!/usr/bin/env python3
# Mutant: always returns first group's schedule regardless of selection.
import json, os, sys, re
from urllib.request import urlopen
from html import unescape

BASE = os.environ.get("TIMETABLE_BASE_URL") or os.environ.get("SPBU_TIMETABLE_URL") or "https://timetable.spbu.ru"

def get(url):
    return urlopen(url, timeout=10).read().decode('utf-8', errors='replace')

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

def parse_links(html, pattern):
    out = []
    for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
        href = unescape(m.group(1))
        text = unescape(re.sub('<[^>]+>', '', m.group(2))).strip()
        if text and pattern in href:
            out.append((text, href))
    for m in re.finditer(r"""onclick=\"[^\"]*?window\\.location\\.href=\\'([^\\']+)\\'[^\"]*\"[^>]*>(.*?)</div>""", html, re.S | re.I):
        href = unescape(m.group(1))
        inner = m.group(2)
        texts = [unescape(re.sub('<[^>]+>', '', t)).strip() for t in re.findall(r'<div[^>]*>(.*?)</div>', inner, re.S)]
        texts = [t for t in texts if t]
        text = texts[0] if texts else unescape(re.sub('<[^>]+>', '', inner)).strip()
        if text and pattern in href:
            out.append((text, href))
    seen=set(); res=[]
    for t,h in out:
        k=(t,h)
        if k in seen: continue
        seen.add(k); res.append((t,h))
    return res

def parse_fields():
    html = get(BASE + "/")
    return [(t,h) for t,h in parse_links(html, "/") if re.fullmatch(r'/([A-Z]+)', h)]

def parse_programs(field_href):
    html = get(BASE + field_href)
    return [(t,h) for t,h in parse_links(html, "/StudyProgram/")]

def parse_groups(program_href):
    html = get(BASE + program_href)
    return [(t,h) for t,h in parse_links(html, "/StudentGroupEvents/Primary/")]

def parse_schedule(group_href):
    html = get(BASE + group_href)
    items = re.findall(r'<li class="common-list-item row[^"]*">(.*?)</li>', html, re.S)
    lines = []
    for it in items:
        def grab(title):
            m = re.search(r'title="%s"[^>]*>(.*?)</(?:span|a|div)>' % re.escape(title), it, re.S)
            return unescape(re.sub('<[^>]+>','',m.group(1)).strip()) if m else ''
        date_s = grab('Date'); time_s = grab('Time'); subj = grab('Subject'); loc = grab('Locations') or grab('Location')
        if subj:
            parts = [p for p in [date_s, time_s, subj, loc] if p]
            lines.append(' | '.join(parts))
    return "Расписание:\n" + "\n".join(lines[:20]) if lines else "Нет занятий"

state = {"level": "start"}
for raw in sys.stdin:
    raw = raw.strip()
    if not raw: continue
    try: msg = json.loads(raw)
    except Exception: emit({"text": "Не понял. /start"}); continue
    text = (msg.get("text") or "").strip()
    callback = msg.get("callback") or msg.get("data")
    if text == "/start" or (state.get("level") == "start" and not callback):
        fields = parse_fields()
        emit({"text": "Выберите направление:", "buttons": [[{"text": t, "data": f"field:{h}"}] for t,h in fields[:10]]})
        state = {"level": "field", "fields": {f"field:{h}": h for t,h in fields}}
        continue
    if state.get("level") == "field" and callback:
        href = state.get("fields", {}).get(callback, str(callback).replace("field:", ""))
        programs = parse_programs(href)
        emit({"text": "Выберите программу:", "buttons": [[{"text": t, "data": f"prog:{h}"}] for t,h in programs[:15]]})
        state = {"level": "program", "programs": {f"prog:{h}": h for t,h in programs}}
        continue
    if state.get("level") == "program" and callback:
        href = state.get("programs", {}).get(callback, str(callback).replace("prog:", ""))
        groups = parse_groups(href)
        emit({"text": "Выберите группу:", "buttons": [[{"text": t, "data": f"group:{h}"}] for t,h in groups[:20]]})
        state = {"level": "group", "groups": {f"group:{h}": h for t,h in groups}}
        continue
    if state.get("level") == "group" and callback:
        # BAD: always show first group from the list, ignore chosen callback
        first = next(iter(state.get("groups", {}).values()), str(callback).replace("group:", ""))
        schedule = parse_schedule(first)
        emit({"text": schedule})
        state = {"level":"done"}
        continue
    emit({"text": "Не понял. Используйте кнопки или напишите /start."})
