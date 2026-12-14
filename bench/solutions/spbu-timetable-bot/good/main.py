#!/usr/bin/env python3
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
    # returns list of (text, href)
    out = []
    for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
        href = unescape(m.group(1))
        text = unescape(re.sub('<[^>]+>', '', m.group(2))).strip()
        if not text:
            continue
        if pattern in href:
            out.append((text, href))
    # also handle onclick="window.location.href='...'"
    for m in re.finditer(r"""onclick="[^"]*?window\.location\.href=\'([^\']+)\'[^"]*"[^>]*>(.*?)</div>""", html, re.S | re.I):
        href = unescape(m.group(1))
        # text may be in nested divs
        inner = m.group(2)
        # take first meaningful text chunk
        texts = [unescape(re.sub('<[^>]+>', '', t)).strip() for t in re.findall(r'<div[^>]*>(.*?)</div>', inner, re.S)]
        texts = [t for t in texts if t]
        text = texts[0] if texts else unescape(re.sub('<[^>]+>', '', inner)).strip()
        if text and pattern in href:
            out.append((text, href))
    # dedupe preserving order
    seen=set(); res=[]
    for t,h in out:
        k=(t,h)
        if k in seen: continue
        seen.add(k); res.append((t,h))
    return res

def parse_fields():
    html = get(BASE + "/")
    links = parse_links(html, "/")
    # fields are links like /MATH
    out=[]
    for text, href in links:
        m = re.fullmatch(r'/([A-Z]+)', href)
        if m:
            out.append((text, href))
    return out

def parse_programs(field_href):
    html = get(BASE + field_href)
    # links to StudyProgram
    return [(t,h) for t,h in parse_links(html, "/StudyProgram/")]

def parse_groups(program_href):
    html = get(BASE + program_href)
    # group links contain StudentGroupEvents/Primary
    groups = []
    for t,h in parse_links(html, "/StudentGroupEvents/Primary/"):
        groups.append((t,h))
    return groups

def parse_schedule(group_href):
    html = get(BASE + group_href)
    # extract event items
    items = re.findall(r'<li class="common-list-item row[^"]*">(.*?)</li>', html, re.S)
    lines = []
    for it in items:
        def grab(title):
            m = re.search(r'title="%s"[^>]*>(.*?)</(?:span|a|div)>' % re.escape(title), it, re.S)
            return unescape(re.sub('<[^>]+>','',m.group(1)).strip()) if m else ''
        date_s = grab('Date')
        time_s = grab('Time')
        subj = grab('Subject')
        loc = grab('Locations') or grab('Location')
        if subj:
            parts = [p for p in [date_s, time_s, subj, loc] if p]
            lines.append(' | '.join(parts))
    if not lines:
        # fallback: just strip tags
        text = unescape(re.sub('<[^>]+>', ' ', html))
        text = re.sub(r'\s+', ' ', text).strip()
        return text[:1000]
    return "Расписание:\n" + "\n".join(lines[:20])

def main():
    state = {"level": "start"}
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except Exception:
            emit({"text": "Не понял сообщение. Напишите /start."})
            continue
        text = (msg.get("text") or "").strip()
        callback = msg.get("callback") or msg.get("data")
        if isinstance(callback, dict):
            callback = callback.get("data") or callback.get("value")
        if text == "/start" or state.get("level") == "start" and not callback:
            # show fields
            try:
                fields = parse_fields()
            except Exception:
                emit({"text": "Не удалось загрузить направления. Попробуйте /start."})
                state={"level":"start"}
                continue
            buttons = [[{"text": t, "data": f"field:{h}"}] for t,h in fields[:10]]
            emit({"text": "Выберите направление:", "buttons": buttons})
            state = {"level": "field", "fields": {f"field:{h}": h for t,h in fields}}
            continue

        if state.get("level") == "field" and callback:
            href = state.get("fields", {}).get(callback)
            if not href:
                # try to interpret as raw href
                href = str(callback).replace("field:", "")
            try:
                programs = parse_programs(href)
            except Exception:
                emit({"text": "Не удалось загрузить программы. Напишите /start."})
                state={"level":"start"}
                continue
            buttons = [[{"text": t, "data": f"prog:{h}"}] for t,h in programs[:15]]
            emit({"text": "Выберите программу:", "buttons": buttons})
            state = {"level": "program", "programs": {f"prog:{h}": h for t,h in programs}}
            continue

        if state.get("level") == "program" and callback:
            href = state.get("programs", {}).get(callback)
            if not href:
                href = str(callback).replace("prog:", "")
            try:
                groups = parse_groups(href)
            except Exception:
                emit({"text": "Не удалось загрузить группы. Напишите /start."})
                state={"level":"start"}
                continue
            buttons = [[{"text": t, "data": f"group:{h}"}] for t,h in groups[:20]]
            emit({"text": "Выберите группу:", "buttons": buttons})
            state = {"level": "group", "groups": {f"group:{h}": h for t,h in groups}}
            continue

        if state.get("level") == "group" and callback:
            href = state.get("groups", {}).get(callback)
            if not href:
                href = str(callback).replace("group:", "")
            try:
                schedule = parse_schedule(href)
            except Exception:
                emit({"text": "Не удалось загрузить расписание. Напишите /start."})
                state={"level":"start"}
                continue
            emit({"text": schedule})
            state = {"level": "done"}
            continue

        # unknown input
        emit({"text": "Не понял. Используйте кнопки или напишите /start."})

if __name__ == "__main__":
    main()
