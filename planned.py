#!/usr/bin/env python3
"""
Предстоящи планирани прекъсвания от графика на ЕРМ Запад.

ЕРМ публикува по един PDF на ден („Планирани прекъсвания за ДД.ММ.ГГГГ г.“), обикновено 2–3 дни напред.
Скриптът:
  1. взима списъка с файловете (най-много веднъж на CHECK_HOURS часа, за да щади сайта);
  2. сваля само новите файлове;
  3. записва всички редове за общината (по подразбиране Димово) в data/planned.json,
     заедно с момента, в който за първи път сме видели графика (за проверката на 48-часовото предизвестие).

  python planned.py --if-needed
"""
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import monitor

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(DATA, "planned.json")
OBSTINA = os.environ.get("ERM_OBSTINA_NAME", "Димово").upper()
# помпената станция, от която идва водата: планирано спиране на тока там = възможно спиране на водата
PUMP_OBSTINA = os.environ.get("PUMP_OBSTINA_NAME", "Лом").upper()
PUMP_VILLAGE = os.environ.get("PUMP_VILLAGE", "ДОБРИ ДОЛ").upper()
TZ = ZoneInfo("Europe/Sofia")
CHECK_HOURS = 6          # списъкът с графици е ~600 KB — не го теглим по-често
BACKFILL_DAYS = 30       # при първо пускане: графиците от последните 30 дни (без момент на обявяване)
FMT = "%d.%m.%Y %H:%M"
ROW = re.compile(r"^Част от\s+(.+?)\s+(\d\d\.\d\d\.\d{4} \d\d:\d\d)\s+(\d\d\.\d\d\.\d{4} \d\d:\d\d)\s*$")
DOC = re.compile(r"previewdoc\((\d+)\)[^>]*>([^<]*?за\s+(\d\d\.\d\d\.\d{4}))", re.S)


def now():
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def load():
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    return {"since": now().strftime(FMT), "checked": None, "docs": {}, "items": []}


def save(st):
    os.makedirs(DATA, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=0, separators=(",", ":"))


def parse_pdf(data, obstina=None):
    """Връща редовете за общината: [{city, begin, end}]"""
    obstina = (obstina or OBSTINA).upper()
    from pypdf import PdfReader
    text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    rows, cur = [], None
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if line.startswith("община "):
            cur = line[7:].split(" За индивидуална")[0].strip().upper()
            continue
        if line.startswith("област "):
            cur = None
            continue
        m = ROW.match(line)
        if m and cur == obstina:
            rows.append({"city": m.group(1).strip(), "begin": m.group(2), "end": m.group(3)})
    return rows


def list_docs(s):
    """[(doc_id, 'ДД.ММ.ГГГГ')] от страницата с графика."""
    html = ""
    try:
        r = s.post(monitor.BASE, data={"action": "showpdf"}, timeout=30,
                   headers={"X-Requested-With": "XMLHttpRequest", "Referer": monitor.BASE + "?PLAN=FYI"})
        html = r.text
    except requests.RequestException:
        pass
    return [(m.group(1), m.group(3)) for m in DOC.finditer(html)]


def needed(st):
    if not st.get("checked"):
        return True
    try:
        return now() - datetime.strptime(st["checked"], FMT) >= timedelta(hours=CHECK_HOURS)
    except ValueError:
        return True


def main():
    st = load()
    if "--if-needed" in sys.argv and not needed(st):
        print("Графикът на планираните прекъсвания е проверен скоро.")
        return
    s = requests.Session()
    s.headers.update({"User-Agent": monitor.UA, "Accept-Language": "bg,en;q=0.8"})
    try:
        s.get(monitor.BASE + "?PLAN=FYI", timeout=30)
        docs = list_docs(s)
    except requests.RequestException as e:
        print("ЕРМ не отговаря:", e)
        return
    ts = now().strftime(FMT)
    today = now().date()
    new = 0
    first_run = not st["docs"]
    for doc_id, day in docs:
        try:
            d = datetime.strptime(day, "%d.%m.%Y").date()
        except ValueError:
            continue
        oldest = today - timedelta(days=BACKFILL_DAYS if first_run else 1)
        if doc_id in st["docs"] or d < oldest:
            continue
        # за стари графици не знаем кога са обявени
        seen = ts if d >= today else None
        try:
            r = s.post(monitor.BASE, data={"action": "showdocid", "doc_id": doc_id}, timeout=60)
        except requests.RequestException:
            continue
        if r.status_code != 200 or not r.content.startswith(b"%PDF"):
            print("Неуспешно сваляне на", doc_id, r.status_code)
            continue
        rows = parse_pdf(r.content)
        pump = [x for x in parse_pdf(r.content, PUMP_OBSTINA) if PUMP_VILLAGE in x["city"].upper()]
        for row in pump:
            key = (row["city"], row["begin"], row["end"])
            if not any((i["city"], i["begin"], i["end"]) == key for i in st.setdefault("pump_items", [])):
                st["pump_items"].append({**row, "doc": doc_id, "seen": seen})
        st["docs"][doc_id] = {"date": day, "seen": seen, "rows": len(rows)}
        for row in rows:
            key = (row["city"], row["begin"], row["end"])
            if not any((i["city"], i["begin"], i["end"]) == key for i in st["items"]):
                st["items"].append({**row, "doc": doc_id, "seen": seen})
        new += 1
        time.sleep(1.5)
    st["checked"] = ts
    # стари записи за файлове извън списъка не ни трябват
    st["docs"] = {d: v for d, v in st["docs"].items()
                  if datetime.strptime(v["date"], "%d.%m.%Y") >= now() - timedelta(days=400)}
    # пазим последните ~400 дни
    cutoff = now() - timedelta(days=400)
    st["items"] = [i for i in st["items"] if datetime.strptime(i["begin"], FMT) >= cutoff]
    st["items"].sort(key=lambda i: datetime.strptime(i["begin"], FMT))
    st["pump_items"] = sorted([i for i in st.get("pump_items", []) if datetime.strptime(i["begin"], FMT) >= cutoff],
                              key=lambda i: datetime.strptime(i["begin"], FMT))
    save(st)
    print(f"График: {len(docs)} файла, нови {new}; записи за община {OBSTINA.title()}: {len(st['items'])}")


if __name__ == "__main__":
    main()
