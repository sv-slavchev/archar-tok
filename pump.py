#!/usr/bin/env python3
"""
Ток при помпената станция „Добри дол“, от която идва водата за Арчар.

ПС „Добри дол“ е в с. Добри дол, община Лом (ВиК Монтана). Когато там спре токът,
помпите спират и Арчар може да остане без вода (ВиК Монтана: 26.12.2025, 09.10.2021).
Скриптът пита картата на ЕРМ Запад за община Лом (код MON24) и пази прекъсванията
в с. Добри дол в data/pump.json.

  python pump.py              — винаги
  python pump.py --if-needed  — най-много веднъж на ~55 мин, а докато има спрян ток — при всяко пускане

ЕРМ не казва кой трафопост захранва самата станция, затова всяко прекъсване в с. Добри дол
се отбелязва като „възможно спиране на водата“, а не като сигурно.
"""
import json
import os
import sys
from datetime import datetime, timedelta

import monitor

OBSTINA = os.environ.get("PUMP_OBSTINA", "MON24")          # община Лом
VILLAGE = os.environ.get("PUMP_VILLAGE", "ДОБРИ ДОЛ")
# Трафопост(и), който захранва самата помпена станция. Докато е празно, страницата НЕ предупреждава
# за водата — само събира данни. Когато се разбере (напр. от ЕРМ, ВиК или по съвпадение по време
# със съобщение на ВиК Монтана за спрян ток в станцията), впишете кода тук, напр. ["MN_1234"].
PUMP_TPS = [t.strip() for t in os.environ.get("PUMP_TPS", "").split(",") if t.strip()]
OUT = os.path.join(monitor.DATA, "pump.json")
EVERY_MIN = 55
FMT = "%Y-%m-%d %H:%M"


def now():
    return datetime.now(monitor.TZ).replace(tzinfo=None, second=0, microsecond=0)


def load():
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"obstina": OBSTINA, "village": VILLAGE, "since": None, "checked": None, "status": None,
                "current": [], "history": []}


def save(st):
    os.makedirs(monitor.DATA, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


def main():
    st = load()
    t = now()
    if "--if-needed" in sys.argv and st.get("checked") and not st.get("current"):
        try:
            if t - datetime.strptime(st["checked"], FMT) < timedelta(minutes=EVERY_MIN):
                print("ПС Добри дол: проверено скоро.")
                return
        except ValueError:
            pass
    status, recs = monitor.fetch(OBSTINA)
    ts = t.strftime(FMT)
    st["checked"], st["status"] = ts, status
    st["since"] = st.get("since") or ts
    if status not in ("ok", "empty"):
        print("ПС Добри дол: ЕРМ върна", status)       # пазим старото състояние
        save(st)
        return
    here = [r for r in recs if VILLAGE in r["city"].upper()]
    cur = {f'{r["ceo"]}|{r["begin"]}': r for r in here}
    open_ = {f'{c["ceo"]}|{c["begin"]}': c for c in st.get("current", [])}
    # приключили: бяха в списъка, вече ги няма
    for k, c in open_.items():
        if k not in cur:
            st["history"].append({**c, "gone_at": ts})
    st["pump_tps"] = PUMP_TPS
    st["current"] = []
    for k, r in cur.items():
        prev = open_.get(k, {})
        st["current"].append({"ceo": r["ceo"], "city": r["city"], "type": r["type"], "begin": r["begin"],
                              "expected_end": r["expected_end"], "first_seen": prev.get("first_seen", ts), "last_seen": ts})
    st["history"] = st["history"][-300:]
    save(st)
    print(f"ПС Добри дол: {status}; спрян ток сега на {len(st['current'])} трафопоста в с. {VILLAGE.title()}")


if __name__ == "__main__":
    main()
