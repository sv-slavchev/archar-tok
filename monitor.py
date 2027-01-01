#!/usr/bin/env python3
"""
Проверява сайта на ЕРМ Запад за текущи прекъсвания в дадена община
и записва всяко прекъсване (по трафопост) в data/outages.csv.

Пускай го на всеки ~30 минути (GitHub Actions, cron или Task Scheduler).
"""
import csv
import json
import re
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

# ---- Настройки --------------------------------------------------------------
OBSTINA = os.environ.get("ERM_OBSTINA", "VID16")      # община Димово
BASE = "https://info.ermzapad.bg/webint/vok/avplan.php"
TZ = ZoneInfo("Europe/Sofia")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUTAGES = os.path.join(DATA, "outages.csv")
RUNS = os.path.join(DATA, "runs.csv")

FIELDS = ["key", "ceo", "city", "type", "begin", "expected_end",
          "first_seen", "last_seen", "gone_at", "status", "first_expected_end", "exp_changes"]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")


def now_str():
    return datetime.now(TZ).strftime("%d.%m.%Y %H:%M")


def fetch(obstina=OBSTINA):
    """Връща (status, records). status: ok | empty | blocked | limit | error:..."""
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "bg,en;q=0.8"})
    try:
        # 1) отваряме страницата, за да получим бисквитките на защитата (Incapsula)
        page = s.get(BASE, timeout=30)
        # страницата изрежда само общините с текущи прекъсвания — броим ги за цяла Западна България,
        # за да се различи „няма прекъсвания в Арчар“ от „ЕРМ не публикува нищо никъде“
        global PAGE_MUNIS
        PAGE_MUNIS = sorted(set(re.findall(r"show_obstina\(\s*['\"]?([A-Z]{3}\d{2})", page.text or "")) |
                            set(re.findall(r"id=[\"']([A-Z]{3}\d{2})(?:_\w+)?[\"']", page.text or ""))) if page.status_code == 200 else None
        # 2) същата заявка, която прави картата на сайта
        r = s.post(BASE, timeout=60,
                   data={"action": "draw", "gm_obstina": obstina, "lat": 0, "lon": 0},
                   headers={"X-Requested-With": "XMLHttpRequest",
                            "Referer": BASE, "Origin": "https://info.ermzapad.bg"})
    except requests.RequestException as e:
        return f"error:{type(e).__name__}", []
    return parse(r.status_code, r.text)


PAGE_MUNIS = None      # общините, които ЕРМ изрежда на страницата при последната заявка (None = неизвестно)


def save_health(ts, status, n_recs):
    """data/erm_health.json: кога за последно ЕРМ е показвал прекъсване някъде (по страницата или по нашите заявки)."""
    p = os.path.join(DATA, "erm_health.json")
    try:
        with open(p, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        h = {}
    h["checked"] = ts
    if PAGE_MUNIS is not None:
        h["munis"] = PAGE_MUNIS
        if PAGE_MUNIS:
            h["last_any"] = ts
    if status == "ok" and n_recs:
        h["last_any"] = ts
    with open(p, "w", encoding="utf-8") as f:
        json.dump(h, f, ensure_ascii=False, indent=1)


def save_debug(code, text):
    """Пази началото на неочакван отговор, за да се види какво връща сайтът."""
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "last_response.txt"), "w", encoding="utf-8") as f:
        f.write(f"{now_str()}  HTTP {code}  дължина {len(text or '')}\n\n{(text or '')[:3000]}")


def parse(code, text):
    body = (text or "").strip()
    if code != 200:
        return f"error:http{code}", []
    if body == "tomuch":
        return "limit", []
    if not body or body in ("[]", "{}", "null"):
        return "empty", []
    if body.startswith("<"):
        # HTML вместо JSON: защитата е блокирала заявката (или общината няма събития)
        save_debug(code, text)
        low = body.lower()
        if "incapsula" in low or "_incapsula_resource" in low or "captcha" in low:
            return "blocked", []
        return "empty", []
    obj = None
    for cand in (body.lstrip("﻿"), body[body.find("{"): body.rfind("}") + 1]):
        try:
            obj = json.loads(cand)
            break
        except (json.JSONDecodeError, ValueError):
            continue
    if obj is None:
        save_debug(code, text)
        return "error:badjson", []
    items = obj.values() if isinstance(obj, dict) else obj
    recs = []
    for v in items:
        if not isinstance(v, dict) or "begin_event" not in v:
            continue
        recs.append({
            "ceo": (v.get("ceo") or "").strip(),
            "city": (v.get("city_name") or "").strip(),
            "type": (v.get("typedist") or "").strip(),
            "begin": (v.get("begin_event") or "").strip(),
            "expected_end": (v.get("end_event") or "").strip(),
            "_geo": geometry(v),
        })
    return ("ok" if recs else "empty"), recs


# ---- очертания на зоната на всеки трафопост (за картата) ---------------------
def _hull(pts):
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def geometry(v):
    try:
        lat, lon = float(v.get("lat")), float(v.get("lon"))
    except (TypeError, ValueError):
        return None
    pts = []
    for k, q in (v.get("points") or {}).items():
        if k != "cnt" and isinstance(q, dict):
            try:
                pts.append((float(q["lat"]), float(q["lon"])))
            except (KeyError, TypeError, ValueError):
                pass
    if pts:
        # някои точки в системата на ЕРМ са с грешни координати (на десетки км) — махаме ги
        mlat = sorted(p[0] for p in pts)[len(pts) // 2]
        mlon = sorted(p[1] for p in pts)[len(pts) // 2]
        pts = [p for p in pts if ((p[0] - mlat) * 111) ** 2 + ((p[1] - mlon) * 80.5) ** 2 <= 1.44]
    hull = [[round(a, 5), round(b, 5)] for a, b in _hull(pts)]
    return {"lat": round(lat, 5), "lon": round(lon, 5), "hull": hull if len(hull) >= 3 else [],
            "_pts": [[round(a, 5), round(b, 5)] for a, b in pts]}


def save_geometry(recs):
    path = os.path.join(DATA, "tps.json")
    tps = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            tps = json.load(f)
    changed = False
    for r in recs:
        g = r.get("_geo")
        if not g or not r["ceo"]:
            continue
        old = tps.get(r["ceo"])
        geo = {k: v for k, v in g.items() if not k.startswith("_")}
        # пазим най-подробното очертание, което сме виждали
        if old is None or len(geo["hull"]) > len(old.get("hull", [])):
            tps[r["ceo"]] = {"city": r["city"], **geo}
            changed = True
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(tps, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    save_points(recs)


MAX_POINTS = 2000      # на трафопост


def save_points(recs):
    """Координати на електромерите по трафопост (от картата на ЕРМ) → data/tps_points.json.
    Натрупват се от всяко прекъсване; без адреси, само местоположение."""
    path = os.path.join(DATA, "tps_points.json")
    pts = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            pts = json.load(f)
    changed = False
    for r in recs:
        g = r.get("_geo") or {}
        new = g.get("_pts") or []
        if not new or not r["ceo"]:
            continue
        cur = pts.setdefault(r["ceo"], [])
        seen = {(a, b) for a, b in cur}
        add = [p for p in new if (p[0], p[1]) not in seen]
        if add:
            cur.extend(add)
            del cur[MAX_POINTS:]
            changed = True
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(pts, f, separators=(",", ":"), sort_keys=True)


def load():
    if not os.path.exists(OUTAGES):
        return {}
    with open(OUTAGES, encoding="utf-8", newline="") as f:
        return {row["key"]: row for row in csv.DictReader(f)}


def save(rows):
    os.makedirs(DATA, exist_ok=True)
    def sortkey(r):
        try:
            return datetime.strptime(r["begin"], "%d.%m.%Y %H:%M")
        except ValueError:
            return datetime.min
    with open(OUTAGES, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in sorted(rows.values(), key=sortkey):
            w.writerow({k: r.get(k, "") for k in FIELDS})


def log_run(status, n):
    os.makedirs(DATA, exist_ok=True)
    new = not os.path.exists(RUNS)
    with open(RUNS, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["checked_at", "status", "records"])
        w.writerow([now_str(), status, n])


def update(rows, status, recs, ts):
    """Обновява състоянието. Затваря само ако проверката е успешна."""
    if status not in ("ok", "empty"):
        return rows  # не знаем нищо — не пипаме отворените записи
    seen = set()
    for r in recs:
        key = f'{r["ceo"]}|{r["begin"]}'
        seen.add(key)
        row = rows.get(key)
        if row is None:
            row = {k: v for k, v in r.items() if not k.startswith("_")}
            row.update(key=key, first_seen=ts, gone_at="", first_expected_end=r["expected_end"])
            rows[key] = row
        if not row.get("first_expected_end"):
            row["first_expected_end"] = row.get("expected_end") or r["expected_end"]
        # всяка промяна на обявения край: „кога>нов час“, разделени с ;
        if row.get("expected_end") and r["expected_end"] and r["expected_end"] != row["expected_end"]:
            ch = [c for c in (row.get("exp_changes") or "").split(";") if c]
            ch.append(f'{ts}>{r["expected_end"]}')
            row["exp_changes"] = ";".join(ch)
        row.update(expected_end=r["expected_end"], type=r["type"],
                   city=r["city"], last_seen=ts, status="open", gone_at="")
    for key, row in rows.items():
        if row.get("status") == "open" and key not in seen:
            row["status"] = "closed"
            row["gone_at"] = ts
    return rows


def set_output(name, value):
    """Предава резултат към следващите стъпки в GitHub Actions."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def has_open(rows):
    city = os.environ.get("ERM_CITY", "АРЧАР").upper()
    return any(r.get("status") == "open" and city in r.get("city", "").upper()
               for r in rows.values())


def minutes_since_last_run():
    if not os.path.exists(RUNS):
        return None
    with open(RUNS, encoding="utf-8") as f:
        lines = [l for l in f.read().splitlines() if l.strip()]
    if len(lines) < 2:
        return None
    try:
        last = datetime.strptime(lines[-1].split(",")[0], "%d.%m.%Y %H:%M").replace(tzinfo=TZ)
    except ValueError:
        return None
    return (datetime.now(TZ) - last).total_seconds() / 60


NORMAL_MIN = 28     # без прекъсване: питаме сайта най-много веднъж на ~30 мин
BUSY_MIN = 13       # при прекъсване / планирано / мълчащ датчик: на ~15 мин


def in_planned_window(t=None):
    """Тече ли (или предстои до 15 мин) обявено планирано прекъсване за селото по графика на ЕРМ.
    ЕРМ често показва планираното на картата чак след началото (24.11: обявено 09:00, на картата 09:50),
    затова през целия прозорец проверяваме на 15 мин, както при текущо прекъсване."""
    city = os.environ.get("ERM_CITY", "АРЧАР").upper()
    try:
        with open(os.path.join(DATA, "planned.json"), encoding="utf-8") as f:
            items = json.load(f).get("items", [])
    except (OSError, ValueError):
        return False
    t = t or datetime.now(TZ).replace(tzinfo=None)
    for i in items:
        if city not in i.get("city", "").upper():
            continue
        try:
            b = datetime.strptime(i["begin"], "%d.%m.%Y %H:%M")
            e = datetime.strptime(i["end"], "%d.%m.%Y %H:%M")
        except (KeyError, ValueError):
            continue
        if b - timedelta(minutes=15) <= t <= e + timedelta(hours=1):
            return True
    return False


def sensor_down():
    """Датчикът в селото мълчи (по последната пълна проверка) — тогава ЕРМ се пита на 15 мин, както при прекъсване."""
    try:
        with open(os.path.join(DATA, "sensor.json"), encoding="utf-8") as f:
            return bool(json.load(f).get("down_since"))
    except (OSError, ValueError):
        return False


def main():
    # --auto: пуска се на всеки 15 мин; пита сайта винаги, докато тече прекъсване или прозорец
    # на обявено планирано прекъсване, иначе само ако от последната проверка са минали поне NORMAL_MIN минути.
    ev = os.environ.get("SENSOR_EVENT", "")
    if ev in ("down", "up"):
        print(f"Датчикът в селото: {'мълчи — вероятно спрян ток' if ev == 'down' else 'отново работи'} → проверявам веднага.")
    elif "--auto" in sys.argv:
        # пуска се на всеки 5 мин; сайтът на ЕРМ се пита на ~15 мин при прекъсване / прозорец на планирано /
        # мълчащ датчик, иначе на ~30 мин — както досега, за да не ни блокират
        busy = has_open(load()) or in_planned_window() or sensor_down()
        m = minutes_since_last_run()
        limit = BUSY_MIN if busy else NORMAL_MIN
        if m is not None and m < limit:
            print(f"{'Тече прекъсване' if busy else 'Няма текущо прекъсване'}, последна проверка преди {m:.0f} мин — пропускам.")
            set_output("skipped", "true")
            return
    set_output("skipped", "false")
    ts = now_str()
    status, recs = fetch()
    if status == "ok":
        save_geometry(recs)
    rows = update(load(), status, recs, ts)
    save(rows)
    log_run(status, len(recs))
    save_health(ts, status, len(recs))
    print(f"{ts}  {status}  записи: {len(recs)}" + (f"  · общини с прекъсвания на страницата: {len(PAGE_MUNIS)}" if PAGE_MUNIS is not None else ""))
    if status == "blocked":
        print("Сайтът блокира заявката (защита от ботове). Виж README.", file=sys.stderr)


if __name__ == "__main__":
    main()
