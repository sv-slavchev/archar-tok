#!/usr/bin/env python3
"""
Датчик в селото: смарт контакт Shelly (Plug M Gen3) праща веднъж в минута към ThingSpeak:
  field1 = средно напрежение за минутата (V), field2 = най-ниско, field3 = най-високо
  field4 = uptime (сек от последното включване), field5 = Wi-Fi сигнал (dBm), field6 = boot (само за сведение)

Контактът няма батерия: при спрян ток изгасва, а когато токът дойде — тръгва отначало (uptime ≈ 0).
Затова спирането се разпознава по нулирания uptime, а часът на идване на тока = час на изпращане − uptime.
Ако спре само интернетът, uptime продължава да расте и това НЕ се брои за спиране.

  python sensor.py              — винаги
  python sensor.py --if-needed  — най-много веднъж на ~10 мин (т.е. при всяко пускане на проверката)
  python sensor.py --probe      — бърза проба (1 заявка към ThingSpeak, нищо не записва):
                                  извежда event=down|up|none за GitHub Actions. Пуска се на всеки 5 мин;
                                  при down/up се прави пълна проверка веднага (вкл. сайта на ЕРМ).

Нужен е Read API Key на канала в променливата THINGSPEAK_READ_KEY (GitHub → Settings → Secrets → Actions).
Настройки (номер на канала, пробен/истински режим, от кога се броят данните): data/sensor_config.json

Файлове:
  data/sensor_10min.csv   — 10-минутни стойности на напрежението (само се добавят редове)
  data/sensor_outages.csv — спиранията, засечени от датчика (само се добавят редове)
  data/sensor.json        — последно измерване и състояние на проверката
"""
import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

import monitor

DATA = monitor.DATA
TZ = monitor.TZ
CFG = os.path.join(DATA, "sensor_config.json")
OUT = os.path.join(DATA, "sensor.json")
TEN = os.path.join(DATA, "sensor_10min.csv")
OUTG = os.path.join(DATA, "sensor_outages.csv")
EVERY_MIN = 10
DOWN_AFTER_S = 240     # датчикът „мълчи“ повече от 4 мин → вероятно няма ток
WARMUP_S = 60          # първата минута след включване: измерването още се стабилизира — не се брои
REBOOT_SLACK_S = 90    # допуск при сравняване на uptime с изминалото време
FMT = "%Y-%m-%d %H:%M"


def read_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(p, obj):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def local(t):          # aware UTC → наивно местно време
    return t.astimezone(TZ).replace(tzinfo=None)


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse(feeds):
    out = []
    for f in feeds:
        try:
            t = datetime.strptime(f["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        out.append({"t": t, "id": f.get("entry_id"), "v": num(f.get("field1")), "vmin": num(f.get("field2")),
                    "vmax": num(f.get("field3")), "up": num(f.get("field4")), "rssi": num(f.get("field5"))})
    out.sort(key=lambda r: r["t"])
    return out


def fetch(channel, key, start):
    url = f"https://api.thingspeak.com/channels/{channel}/feeds.json"
    params = {"results": 8000, "start": start.strftime("%Y-%m-%d %H:%M:%S")}
    if key:
        params["api_key"] = key
    r = requests.get(url, params=params, timeout=40, headers={"User-Agent": monitor.UA})
    if r.status_code != 200:
        return f"error:http{r.status_code}", []
    try:
        j = r.json()
    except ValueError:
        return "error:badjson", []
    if j == -1 or not isinstance(j, dict):        # ThingSpeak връща -1 при грешен ключ / частен канал
        return "nokey", []
    return "ok", parse(j.get("feeds") or [])


def floor10(t):
    return t.replace(minute=t.minute - t.minute % 10, second=0, microsecond=0)


def last_row(path):
    try:
        with open(path, encoding="utf-8") as f:
            rows = list(csv.reader(f))
        return rows[-1] if len(rows) > 1 else None
    except OSError:
        return None


def append(path, header, rows):
    if not rows:
        return
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


def set_output(k, v):
    p = os.environ.get("GITHUB_OUTPUT")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{k}={v}\n")


def probe():
    """Сравнява последния запис в ThingSpeak със запазеното състояние (data/sensor.json)."""
    cfg = read_json(CFG, {})
    st = read_json(OUT, {})
    ev = "none"
    try:
        if cfg.get("channel") and cfg.get("mode") == "live":
            params = {"api_key": os.environ.get("THINGSPEAK_READ_KEY", "").strip()}
            r = requests.get(f"https://api.thingspeak.com/channels/{cfg['channel']}/feeds/last.json", params=params,
                             timeout=20, headers={"User-Agent": monitor.UA})
            j = r.json() if r.status_code == 200 else None
            if isinstance(j, dict) and j.get("created_at"):
                t = datetime.strptime(j["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                up = num(j.get("field4"))
                now = datetime.now(timezone.utc)
                down = (now - t).total_seconds() > DOWN_AFTER_S
                was_down = bool(st.get("down_since"))
                prev = (st.get("state") or {}).get("prev")
                rebooted = False
                if prev and up is not None:
                    pt = datetime.fromisoformat(prev["t"])
                    dt = (t - pt).total_seconds()
                    rebooted = dt > 0 and up + REBOOT_SLACK_S < prev["up"] + dt and up < dt + REBOOT_SLACK_S
                if down and not was_down:
                    ev = "down"
                elif (not down and was_down) or (rebooted and not down):
                    ev = "up"
                print(f"Проба: последен запис {local(t):%H:%M:%S}, uptime {up}, мълчи {int((now - t).total_seconds())} сек → {ev}")
    except (requests.RequestException, ValueError, KeyError) as e:
        print(f"Проба: {type(e).__name__}")
    set_output("event", ev)


def main():
    if "--probe" in sys.argv:
        return probe()
    cfg = read_json(CFG, {})
    channel = cfg.get("channel")
    if not channel:
        print("Датчик: няма номер на канал в data/sensor_config.json.")
        return
    st = read_json(OUT, {})
    state = st.get("state") or {}
    now = datetime.now(timezone.utc)
    if "--if-needed" in sys.argv and st.get("checked"):
        try:
            if datetime.strptime(st["checked"], FMT).replace(tzinfo=TZ) > now - timedelta(minutes=EVERY_MIN):
                print("Датчик: проверено скоро.")
                return
        except ValueError:
            pass
    key = os.environ.get("THINGSPEAK_READ_KEY", "").strip()

    start = datetime.fromisoformat(state["from"]) if state.get("from") else now - timedelta(days=30)
    try:
        status, rows = fetch(channel, key, start)
    except requests.RequestException as e:
        status, rows = f"error:{type(e).__name__}", []
    st.update({"channel": channel, "checked": local(now).strftime(FMT), "status": status if rows or status != "ok" else "empty"})

    if rows:
        # --- спирания: нулиран uptime спрямо предишното изпращане ---
        prev = state.get("prev")
        prev = {"t": datetime.fromisoformat(prev["t"]), "up": prev["up"]} if prev else None
        outs = []
        for r in rows:
            if prev and r["t"] <= prev["t"]:
                continue
            if r["up"] is None:
                continue
            if prev:
                dt = (r["t"] - prev["t"]).total_seconds()
                if r["up"] + REBOOT_SLACK_S < prev["up"] + dt and r["up"] < dt + REBOOT_SLACK_S:
                    on = r["t"] - timedelta(seconds=r["up"])
                    off_after = prev["t"]
                    if on < off_after:
                        on = off_after
                    outs.append([local(off_after).strftime("%Y-%m-%d %H:%M:%S"), local(on).strftime("%Y-%m-%d %H:%M:%S"),
                                 int((on - off_after).total_seconds()), int(r["up"])])
            prev = {"t": r["t"], "up": r["up"]}
        append(OUTG, ["последен сигнал преди спирането", "токът дойде", "най-много сек без ток", "uptime при първия сигнал"], outs)
        state["prev"] = {"t": prev["t"].isoformat(), "up": prev["up"]} if prev else state.get("prev")

        # --- 10-минутни стойности (само завършените интервали) ---
        last_t = rows[-1]["t"]
        lr = last_row(TEN)
        done_until = datetime.strptime(lr[0], FMT).replace(tzinfo=TZ).astimezone(timezone.utc) if lr else None
        buckets = {}
        for r in rows:
            if r["v"] is None or r["up"] is None or r["up"] < WARMUP_S:
                continue
            b = floor10(r["t"])
            if b + timedelta(minutes=10) > last_t:                 # интервалът още не е завършил
                continue
            if done_until and b <= done_until:
                continue
            x = buckets.setdefault(b, {"s": 0.0, "n": 0, "mn": 999.0, "mx": 0.0})
            x["s"] += r["v"]; x["n"] += 1
            x["mn"] = min(x["mn"], r["vmin"] if r["vmin"] is not None else r["v"])
            x["mx"] = max(x["mx"], r["vmax"] if r["vmax"] is not None else r["v"])
        append(TEN, ["начало (местно време)", "минути", "V средно", "V мин", "V макс"],
               [[local(b).strftime(FMT), x["n"], round(x["s"] / x["n"], 1), round(x["mn"], 1), round(x["mx"], 1)]
                for b, x in sorted(buckets.items())])
        state["from"] = floor10(last_t).isoformat()

        L = rows[-1]
        silent = (now - L["t"]).total_seconds()
        st["down_since"] = local(L["t"]).strftime("%Y-%m-%dT%H:%M:%S") if silent > DOWN_AFTER_S and cfg.get("mode") == "live" else None
        st["last"] = {"t": local(L["t"]).strftime("%Y-%m-%dT%H:%M:%S"), "v": L["v"], "vmin": L["vmin"], "vmax": L["vmax"],
                      "up": L["up"], "rssi": L["rssi"]}
        print(f"Датчик: {len(rows)} записа, последен {st['last']['t']} · {L['v']} V; нови спирания: {len(outs)}")
    else:
        print(f"Датчик: {st['status']}")
    st["state"] = state
    write_json(OUT, st)


if __name__ == "__main__":
    main()
