#!/usr/bin/env python3
"""
Подготвя данните за страницата със статистика:
  docs/data.json  — всички прекъсвания, трафопостове с очертания, време, проверки
  docs/index.html — копие на site/index.html (самата страница)
  data/incidents.csv — обобщени прекъсвания за основното село (за Excel)
"""
import csv
import json
import os
import shutil
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

CITY = os.environ.get("ERM_CITY", "АРЧАР")
OBSTINA_NAME = os.environ.get("ERM_OBSTINA_NAME", "Димово")
LAT, LON = 43.81, 22.91            # за данните за времето
MERGE_MIN = 20                     # прекъсвания, започнали до 20 мин едно след друго = едно събитие
TZ = ZoneInfo("Europe/Sofia")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
DOCS = os.path.join(HERE, "docs")
SITE = os.path.join(HERE, "site", "index.html")
FMT = "%d.%m.%Y %H:%M"

GUST_KMH = 50      # пориви на вятъра, км/ч
RAIN_MM = 5        # валеж за прозореца, мм
SNOW = set(range(71, 78)) | {85, 86}
STORM = set(range(95, 100))


def dt(s):
    try:
        return datetime.strptime(s, FMT)
    except (TypeError, ValueError):
        return None


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M") if d else None


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def read_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- време (Open-Meteo, безплатно, без ключ) ---------------------------
WEATHER = os.path.join(DATA, "weather.json")


def update_weather():
    cache = read_json(WEATHER, {})
    try:
        r = requests.get("https://api.open-meteo.com/v1/forecast", timeout=30, params={
            "latitude": LAT, "longitude": LON, "past_days": 92, "forecast_days": 1,
            "hourly": "wind_gusts_10m,precipitation,weather_code,temperature_2m",
            "timezone": "Europe/Sofia"})
        r.raise_for_status()
        h = r.json()["hourly"]
        for i, t in enumerate(h["time"]):
            cache[t] = [h["wind_gusts_10m"][i], h["precipitation"][i],
                        h["weather_code"][i], h["temperature_2m"][i]]
        os.makedirs(DATA, exist_ok=True)
        with open(WEATHER, "w", encoding="utf-8") as f:
            json.dump(cache, f, separators=(",", ":"), sort_keys=True)
    except Exception as e:  # времето е допълнително — не спираме отчета
        print("Open-Meteo:", e)
    return cache


def weather_for(cache, start):
    """Времето от 2 часа преди до 1 час след началото."""
    t = start.replace(minute=0) - timedelta(hours=2)
    last = start + timedelta(hours=1)
    gust = rain = 0.0
    codes, temp, found = set(), None, False
    while t <= last:
        v = cache.get(t.strftime("%Y-%m-%dT%H:00"))
        if v and v[0] is not None:
            found = True
            gust = max(gust, v[0] or 0)
            rain += v[1] or 0
            codes.add(v[2])
            temp = v[3] if temp is None else temp
        t += timedelta(hours=1)
    if not found:
        return None
    storm, snow = bool(codes & STORM), bool(codes & SNOW)
    return {"gust": round(gust), "rain": round(rain, 1), "temp": temp,
            "storm": storm, "snow": snow,
            "bad": gust >= GUST_KMH or rain >= RAIN_MM or storm or snow}


# ---------- край на прекъсване --------------------------------------------------
def end_estimate(r, now):
    """Реалният край е между последното „видяно“ и първото „липсва“."""
    if r["status"] == "open":
        return now, None
    last, gone, exp = dt(r["last_seen"]), dt(r["gone_at"]), dt(r["expected_end"])
    if last and gone:
        gap = (gone - last).total_seconds() / 60
        if exp and last <= exp <= gone:
            return exp, gap
        return last + (gone - last) / 2, gap
    return gone or exp or last, None


def build_incidents(rows, now):
    by_city = {}
    for r in rows:
        if dt(r["begin"]):
            by_city.setdefault(r["city"], []).append(r)
    incidents = []
    for city, rs in by_city.items():
        rs.sort(key=lambda r: dt(r["begin"]))
        groups = []
        for r in rs:
            b = dt(r["begin"])
            if groups and b - groups[-1]["begin"] <= timedelta(minutes=MERGE_MIN) \
                    and r["type"] == groups[-1]["type"]:
                groups[-1]["rows"].append(r)
            else:
                groups.append({"begin": b, "type": r["type"], "rows": [r]})
        for g in groups:
            ends, gaps = [], []
            ongoing = any(r["status"] == "open" for r in g["rows"])
            for r in g["rows"]:
                e, gap = end_estimate(r, now)
                if e:
                    ends.append(e)
                if gap is not None:
                    gaps.append(gap)
            end = now if ongoing else max(ends)
            exp = max((dt(r["expected_end"]) for r in g["rows"] if dt(r["expected_end"])), default=None)
            exp0 = max((dt(r.get("first_expected_end") or r["expected_end"]) for r in g["rows"]
                        if dt(r.get("first_expected_end") or r["expected_end"])), default=None)
            changes = []
            for r in g["rows"]:
                for c in (r.get("exp_changes") or "").split(";"):
                    if ">" in c:
                        at, new = c.split(">", 1)
                        if (at, new) not in changes:
                            changes.append((at, new))
            changes.sort(key=lambda x: dt(x[0]) or datetime.min)
            incidents.append({
                "city": city,
                "changes": [[iso(dt(a)), iso(dt(n))] for a, n in changes if dt(a) and dt(n)],
                "b": g["begin"], "e": end, "ongoing": ongoing,
                "hours": round(max((end - g["begin"]).total_seconds() / 3600, 0), 2),
                "planned": g["type"].lower().startswith("планир"),
                "type": g["type"] or "?",
                "exp": exp, "exp0": exp0,
                "prec": round(max(gaps) / 2) if gaps else None,   # точност на края, ± мин
                "tps": sorted({r["ceo"] for r in g["rows"]}),
            })
    incidents.sort(key=lambda i: i["b"])
    return incidents


def zone_from_points(pl, r_m=35):
    try:
        from shapely.geometry import MultiPoint
    except ImportError:
        return None
    lat0, lon0 = pl[0]
    kx, ky = 111320 * 0.7217, 110570
    mp = MultiPoint([((b - lon0) * kx, (a - lat0) * ky) for a, b in pl])
    u = mp.buffer(r_m, quad_segs=4).buffer(15).buffer(-15).simplify(4)
    out = []
    for g in getattr(u, "geoms", [u]):
        if g.area < 200:
            continue
        out.append([[round(lat0 + y / ky, 5), round(lon0 + x / kx, 5)] for x, y in g.exterior.coords])
    return out or None


def pump_block():
    """Ток в с. Добри дол (ПС „Добри дол“): текущи и минали прекъсвания + планирани от графика на ЕРМ."""
    st = read_json(os.path.join(DATA, "pump.json"), None)
    pl = read_json(os.path.join(DATA, "planned.json"), {}) or {}
    pi = pl.get("pump_items", [])
    if not st and not pi:
        return None
    st = st or {}
    def d(s):        # „ДД.ММ.ГГГГ ЧЧ:ММ“ (ЕРМ/графика) → ISO
        try:
            return datetime.strptime(s, "%d.%m.%Y %H:%M").isoformat(timespec="minutes")
        except (TypeError, ValueError):
            return None
    def g(s):        # „ГГГГ-ММ-ДД ЧЧ:ММ“ → ISO
        return s.replace(" ", "T") if s else None
    return {
        "village": st.get("village", "ДОБРИ ДОЛ"), "checked": g(st.get("checked")), "status": st.get("status"), "since": g(st.get("since")),
        "pump_tps": st.get("pump_tps", []),     # празно = не се знае кой ТП захранва станцията → без предупреждение
        "current": [{"b": d(c["begin"]) or g(c["first_seen"]), "exp": d(c.get("expected_end")), "type": c.get("type"), "seen": g(c.get("first_seen")), "tp": c.get("ceo")} for c in st.get("current", [])],
        "history": [{"b": d(c["begin"]) or g(c["first_seen"]), "e": g(c.get("gone_at")), "type": c.get("type"), "tp": c.get("ceo")} for c in st.get("history", [])][-60:],
        "planned": [{"b": d(i["begin"]), "e": d(i["end"]), "seen": d(i["seen"]) if i.get("seen") else None} for i in pi][-30:],
    }


def water_block():
    """Обявените аварии на водата (water.py) — в съкратен вид за страницата."""
    W = read_json(os.path.join(DATA, "water.json"), None)
    if not W:
        return None
    keep = ("id", "pub", "mod", "b", "e", "scope", "area", "cause", "text", "url", "archived", "day", "changed")
    return {
        "status": W.get("status", {}),
        "vidin": [{k: x[k] for k in keep if x.get(k) not in (None, "", False)} for x in W.get("vidin", [])],
        "montana": [{k: x[k] for k in ("id", "date", "kind", "group", "text", "url") if x.get(k)} for x in W.get("montana", [])],
    }



def sensor_block(incidents):
    """Датчикът в селото (sensor.py): последно измерване, 10-минутно напрежение, засечени спирания."""
    cfg = read_json(os.path.join(DATA, "sensor_config.json"), None)
    if not cfg or not cfg.get("channel"):
        return None
    st = read_json(os.path.join(DATA, "sensor.json"), {}) or {}
    since = cfg.get("since") if cfg.get("mode") == "live" else None
    ten = [r for r in read_csv(os.path.join(DATA, "sensor_10min.csv")) if not since or r["начало (местно време)"] >= since]
    # по дни: мин/средно/макс и колко 10-минутни интервала са извън нормата 207–253 V (БДС EN 50160)
    days = {}
    for r in ten:
        try:
            v, mn, mx = float(r["V средно"]), float(r["V мин"]), float(r["V макс"])
        except (KeyError, ValueError):
            continue
        d = days.setdefault(r["начало (местно време)"][:10], {"n": 0, "s": 0.0, "mn": 999.0, "mx": 0.0, "lo": 0, "hi": 0, "amn": 999.0})
        d["n"] += 1; d["s"] += v; d["mn"] = min(d["mn"], mn); d["mx"] = max(d["mx"], mx); d["amn"] = min(d["amn"], v)
        d["lo"] += v < 207; d["hi"] += v > 253
    daily = [{"d": k, "n": x["n"], "avg": round(x["s"] / x["n"], 1), "min": x["mn"], "max": x["mx"], "avg_min": x["amn"],
              "lo": x["lo"], "hi": x["hi"]} for k, x in sorted(days.items())]
    recent = [[r["начало (местно време)"].replace(" ", "T"), float(r["V средно"]), float(r["V мин"]), float(r["V макс"])]
              for r in ten[-72 * 6:]]                                   # последните ~72 ч
    tp = cfg.get("tp")      # трафопостът на датчика (ако е известен) — тогава се търси прекъсване точно на него
    main_inc = [(dt(i["b"].replace("T", " ")), dt((i.get("e") or i["b"]).replace("T", " ")) if not i.get("ongoing") else datetime.now())
                for i in incidents if CITY in (i.get("city") or "").upper() and i.get("b")
                and (not tp or tp in (i.get("tps") or []))]
    outs = []
    for r in read_csv(os.path.join(DATA, "sensor_outages.csv")):
        off, on = r["последен сигнал преди спирането"], r["токът дойде"]
        if since and on < since:            # since може да е дата или „ГГГГ-ММ-ДД ЧЧ:ММ“
            continue
        if any(on.startswith(x) for x in cfg.get("ignore") or []):   # проби (изваден контакт) — по часа на идване
            continue
        a, b = datetime.strptime(off, "%Y-%m-%d %H:%M:%S"), datetime.strptime(on, "%Y-%m-%d %H:%M:%S")
        erm = any(x and y and x - timedelta(minutes=30) <= b and a <= y + timedelta(minutes=30) for x, y in main_inc)
        outs.append({"off": off.replace(" ", "T"), "on": on.replace(" ", "T"), "sec": int(r["най-много сек без ток"]), "erm": erm})
    return {"channel": cfg["channel"], "mode": cfg.get("mode", "test"), "since": since, "place": cfg.get("place", ""), "tp": cfg.get("tp"),
            "checked": (st.get("checked") or "").replace(" ", "T") or None, "status": st.get("status"),
            "last": st.get("last"), "daily": daily, "recent": recent, "outages": outs}


def erm_health(runs):
    """Кога за последно ЕРМ е показвал прекъсване (в Димово по нашите проверки или където и да е по страницата им)."""
    h = read_json(os.path.join(DATA, "erm_health.json"), {}) or {}
    cands = [dt(r["checked_at"]) for r in runs if r.get("status") == "ok" and r.get("records") not in ("0", "", None)]
    la = h.get("last_any")
    if la:
        try:
            cands.append(datetime.strptime(la, "%d.%m.%Y %H:%M"))
        except ValueError:
            pass
    cands = [c for c in cands if c]
    return {"last_any": iso(max(cands)) if cands else None, "munis": h.get("munis")}

def main():
    now = datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)
    rows = read_csv(os.path.join(DATA, "outages.csv"))
    runs = read_csv(os.path.join(DATA, "runs.csv"))
    tps = read_json(os.path.join(DATA, "tps.json"), {})
    cache = update_weather()
    incidents = build_incidents(rows, now)

    # трафопостове, видени в записите, но без очертание (напр. стари записи)
    for r in rows:
        if r["ceo"] and r["ceo"] not in tps:
            tps[r["ceo"]] = {"city": r["city"], "lat": None, "lon": None, "hull": []}

    out_inc = []
    for i in incidents:
        w = weather_for(cache, i["b"])
        delay = None
        if not i["ongoing"] and i["exp0"]:
            delay = round((i["e"] - i["exp0"]).total_seconds() / 60)
        out_inc.append({
            "city": i["city"], "b": iso(i["b"]), "e": iso(i["e"]), "ongoing": i["ongoing"],
            "h": i["hours"], "planned": i["planned"], "exp": iso(i["exp"]), "exp0": iso(i["exp0"]),
            "delay": delay, "prec": i["prec"], "tps": i["tps"], "w": w, "ch": i["changes"],
        })

    ok_runs = [r for r in runs if r["status"] in ("ok", "empty")]
    per_day = Counter(dt(r["checked_at"]).strftime("%Y-%m-%d") for r in ok_runs if dt(r["checked_at"]))
    last = runs[-1] if runs else None
    # зони по реалните електромери: всяка точка ± 35 м, слети и изгладени (по-точно от изпъкналата обвивка)
    points = read_json(os.path.join(DATA, "tps_points.json"), {})
    main_points = {}
    for c, pl in points.items():
        t = tps.get(c)
        if not t or len(pl) < 3:
            continue
        if CITY in (t.get("city") or "").upper():
            main_points[c] = pl
        z = zone_from_points(pl)
        if z:
            tps[c] = {**t, "zone": z}
    streets = read_json(os.path.join(DATA, "tps_streets.json"), {})
    for c, names in streets.items():
        if c in tps:
            tps[c] = {**tps[c], "streets": names}
    village = read_json(os.path.join(DATA, "village.json"), {})
    addr = read_json(os.path.join(DATA, "tps_addr.json"), {})
    plan = read_json(os.path.join(DATA, "planned.json"), {})
    planned_items = [{"city": i["city"], "b": iso(dt(i["begin"])), "e": iso(dt(i["end"])),
                      "seen": iso(dt(i["seen"])) if i.get("seen") else None}
                     for i in plan.get("items", []) if dt(i.get("begin")) and dt(i.get("end"))]
    data = {
        "generated": iso(now),
        "outline": village.get("outline"),
        "addr": {c: v.get("streets", {}) for c, v in addr.get("tps", {}).items()},
        "addr_updated": addr.get("updated"),
        "planned": planned_items,
        "points": main_points,
        "history": read_json(os.path.join(DATA, "history.json"), {}).get("periods", []),
        "planned_since": iso(dt(plan.get("since"))) if plan.get("since") else None,
        "planned_checked": iso(dt(plan.get("checked"))) if plan.get("checked") else None,
        "city": CITY, "obstina": OBSTINA_NAME,
        "first_check": iso(dt(runs[0]["checked_at"])) if runs else None,
        "last_check": {"at": iso(dt(last["checked_at"])), "status": last["status"]} if last else None,
        "checks": {"total": len(runs), "ok": len(ok_runs), "per_day": per_day},
        "thresholds": {"gust": GUST_KMH, "rain": RAIN_MM},
        "tps": tps,
        "incidents": out_inc,
        "water": water_block(),
        "pump": pump_block(),
        "sensor": sensor_block(out_inc),
        "erm_health": erm_health(runs),
        "telegram": (read_json(os.path.join(DATA, "notify_config.json"), {}) or {}).get("channel"),
        # съобщения на ЕРМ, че спира/ограничава плановите ремонти (erm_news.py)
        "erm_notices": (read_json(os.path.join(DATA, "erm_notice.json"), {}) or {}).get("notices", []),
    }
    os.makedirs(DOCS, exist_ok=True)
    with open(os.path.join(DOCS, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    # всички файлове от site/ (страници, икони, manifest, sw.js)
    site_dir = os.path.dirname(SITE)
    if os.path.isdir(site_dir):
        for fn in os.listdir(site_dir):
            if os.path.isfile(os.path.join(site_dir, fn)) and not fn.startswith("."):
                shutil.copyfile(os.path.join(site_dir, fn), os.path.join(DOCS, fn))

    # CSV за Excel — само основното село
    with open(os.path.join(DATA, "incidents.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["начало", "край (оценка)", "продължава", "часове", "вид", "брой ТП",
                    "трафопостове", "обявен край", "закъснение мин", "пориви км/ч", "валеж мм", "лошо време"])
        for i in out_inc:
            if CITY not in i["city"].upper():
                continue
            wt = i["w"] or {}
            w.writerow([i["b"].replace("T", " "), i["e"].replace("T", " "), "да" if i["ongoing"] else "",
                        i["h"], "планирано" if i["planned"] else "непланирано", len(i["tps"]),
                        " ".join(i["tps"]), (i["exp0"] or "").replace("T", " "),
                        "" if i["delay"] is None else i["delay"],
                        wt.get("gust", ""), wt.get("rain", ""),
                        {True: "да", False: "не"}.get(wt.get("bad"), "")])
    n = sum(1 for i in out_inc if CITY in i["city"].upper())
    print(f"{n} прекъсвания в {CITY} ({len(out_inc)} в общината); docs/data.json е обновен")


if __name__ == "__main__":
    main()
