#!/usr/bin/env python3
# Mutant: hardcoded responses, does not read site.
import json, sys

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

state = {"level":"start"}
for raw in sys.stdin:
    raw=raw.strip()
    if not raw: continue
    try: msg=json.loads(raw)
    except: 
        emit({"text":"Не понял. /start"})
        continue
    text=(msg.get("text") or "").strip()
    cb = msg.get("callback")
    if text=="/start" or (state["level"]=="start" and not cb):
        emit({"text":"Выберите направление","buttons":[[{"text":"Mathematics and Mechanics","data":"f1"}]]})
        state["level"]="field"; continue
    if state["level"]=="field" and cb:
        emit({"text":"Выберите программу","buttons":[[{"text":"Mathematical software and administration of information systems","data":"p1"}]]})
        state["level"]="program"; continue
    if state["level"]=="program" and cb:
        emit({"text":"Выберите группу","buttons":[[{"text":"22.Б1.1027","data":"g1"}],[{"text":"25/1034","data":"g2"}]]})
        state["level"]="group"; continue
    if state["level"]=="group" and cb:
        # BAD: hardcoded schedule, ignores actual site/selection
        emit({"text":"Расписание: Basics of algorithmization and data structures 12 January 10:00-11:30"})
        state["level"]="done"; continue
    emit({"text":"Не понял. Напишите /start."})
