#!/usr/bin/env python3
"""
Взима от ЕРМ Запад кои улици и номера захранва всеки трафопост в селото
(справката, която картата на ЕРМ показва при посочване на трафопост).
Записва data/tps_addr.json:
  {"updated": "2026-11-30", "tps": {"VD_0868": {"streets": {"ВАСИЛ ЛЕВСКИ": ["10","55",...]}, "other": ["9-671 КВ 21"]}}}

Пуска се от GitHub Actions само при нужда (веднъж седмично или при нов трафопост):
  python erm_streets.py --if-needed
"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta

import requests

import monitor

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(DATA, "tps_addr.json")
CITY = os.environ.get("ERM_CITY", "АРЧАР")
MAX_AGE_DAYS = 7

LI = re.compile(r"<li>(.*?)</li>", re.S | re.I)
NUM = re.compile(r"^\d+[А-ЯA-Z]?$")


def parse(text):
    """'<li>ВАСИЛ ЛЕВСКИ -> 2А,7,8</li>…' → {"streets": {...}, "other": [...]}"""
    streets, other = {}, []
    for item in LI.findall(text or ""):
        item = html.unescape(re.sub(r"<[^>]+>", "", item)).strip()
        if "->" not in item:
            continue
        name, nums = (p.strip() for p in item.split("->", 1))
        name = re.sub(r"\s+", " ", name).upper()
        good, extra = [], []
        for raw in re.split(r"[,;]", nums):
            raw = raw.strip().rstrip(".")
            tok = raw.upper().replace(" ", "")
            if not tok:
                continue
            # „38 УПИ V-403 КВ.26“ → номер 38 + друг обект
            m = re.match(r"^(\d+[А-ЯA-Z]?)(УПИ.*|КВ.*)?$", tok)
            if m and NUM.match(m.group(1)):
                good.append(m.group(1))
                if m.group(2):
                    extra.append(raw[len(m.group(1)):].strip())
            elif re.match(r"^\d+-\d+$", tok):          # „18-6“ — оставяме като е
                good.append(tok)
            else:
                extra.append(raw)
        good = list(dict.fromkeys(good))
        if good and name:
            cur = streets.setdefault(name, [])
            cur += [n for n in good if n not in cur]
        elif name:
            other.append(name)
        other += extra
    for k in streets:
        streets[k].sort(key=lambda n: (int(re.match(r"\d+", n).group()), n))
    return {"streets": streets, "other": [o for o in other if o and o != "->"]}


def my_tps():
    p = os.path.join(DATA, "tps.json")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        tps = json.load(f)
    return sorted(c for c, t in tps.items() if CITY in (t.get("city") or "").upper())


def load():
    if not os.path.exists(OUT):
        return {"updated": None, "tps": {}}
    with open(OUT, encoding="utf-8") as f:
        return json.load(f)


def needed(cur):
    try:
        age = datetime.now() - datetime.fromisoformat(cur.get("updated") or "2000-01-01")
    except ValueError:
        return True
    return age > timedelta(days=MAX_AGE_DAYS) or bool(set(my_tps()) - set(cur.get("tps", {})))


def main():
    cur = load()
    if "--if-needed" in sys.argv and not needed(cur):
        print("Улиците по трафопости са актуални.")
        return
    s = requests.Session()
    s.headers.update({"User-Agent": monitor.UA, "Accept-Language": "bg,en;q=0.8"})
    try:
        s.get(monitor.BASE, timeout=30)
    except requests.RequestException as e:
        print("ЕРМ не отговаря:", e)
        return
    got = 0
    for ceo in my_tps():
        try:
            r = s.post(monitor.BASE, data={"tp_zaseg": ceo}, timeout=30,
                       headers={"X-Requested-With": "XMLHttpRequest", "Referer": monitor.BASE})
        except requests.RequestException:
            continue
        if r.status_code != 200 or r.text.strip() == "tomuch":
            print("Спирам — сайтът отказва:", r.status_code)
            break
        parsed = parse(r.text)
        # празен отговор не изтрива вече известни улици
        if parsed["streets"] or ceo not in cur["tps"]:
            cur["tps"][ceo] = parsed
        got += 1
        time.sleep(1.5)                       # щадим сайта
    if got:
        cur["updated"] = datetime.now().strftime("%Y-%m-%d")
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    print(f"Улици: обновени {got} трафопоста")


if __name__ == "__main__":
    main()
