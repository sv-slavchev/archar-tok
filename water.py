"""Обявени аварии на водата за Арчар.

Източници:
  * ВиК Видин (vik-vidin.com) — WordPress REST, публикации със „Арчар“ / „Добри дол“.
    Дава точен час на публикуване, затова се вижда и колко закъснява съобщението.
  * ВиК Монтана (vikmontana.com) — съобщения за ПС „Добри дол“, от която идва водата.

Резултат: data/water.json. Първото пускане се зарежда от voda/history.json (архив).
Пускане:  python water.py            — винаги
          python water.py --if-needed — ВиК Видин най-много веднъж на 50 мин, ВиК Монтана на 6 ч
"""
import html
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "water.json")
ARCHIVE = os.path.join(ROOT, "voda", "history.json")
VILLAGE = os.environ.get("WATER_VILLAGE", "Арчар")
UA = {"User-Agent": "Mozilla/5.0 (compatible; archar-tok monitor; +https://github.com/sv-slavchev/archar-tok)",
      "Accept": "application/json, text/html;q=0.9"}
SOFIA = timezone(timedelta(hours=2))  # само за „сега“ при --if-needed; датите в данните са местни


def now_local():
    # Europe/Sofia без зависимости: последна неделя на март/октомври
    u = datetime.now(timezone.utc)
    y = u.year
    def last_sun(m):
        d = datetime(y, m, 31 if m in (3, 10) else 30, 1, tzinfo=timezone.utc)
        return d - timedelta(days=(d.weekday() + 1) % 7)
    off = 3 if last_sun(3) <= u < last_sun(10) else 2
    return (u + timedelta(hours=off)).replace(tzinfo=None)


def read_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def get(url, **kw):
    s = requests.Session()
    s.headers.update(UA)
    last = None
    for u in (url, url.replace("https://", "http://", 1)):   # и двата сайта са само по http
        try:
            r = s.get(u, timeout=30, **kw)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = type(e).__name__
    raise RuntimeError(last or "грешка")


def text_of(h):
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h).replace(" ", " ")
    return [re.sub(r"\s+", " ", l).strip(" *") for l in h.split("\n") if l.strip(" *\t")]


# ---------- разбор на текста ----------
CAUSES = [("ps", r"ПС\s*„?\"?Добри|помпена станция|П\.С\."), ("power", r"ел\.?\s*захранв|електро|ЕРМ|ЧЕЗ|без ток"),
          ("main", r"главен"), ("feed", r"довеждащ|напорн|гравитач|магистрал"), ("street", r"улич")]
CAUSE_LABEL = {"ps": "ПС Добри дол", "power": "спрян ток", "main": "главен водопровод", "feed": "довеждащ водопровод",
               "street": "уличен водопровод", "other": "друго"}


def cause_of(t):
    for k, rx in CAUSES:
        if re.search(rx, t, re.I):
            return k
    return "other"


def _area(a):
    return re.split(r"\s+(?:от|в|за периода)\s+\d|\s+от\s+\d|\s*[.(]", a)[0].strip(" ,.–-")


def scope_of(t):
    if re.search(r"частичн|нарушен", t, re.I):
        m = re.search(r"за\s+(Турската махала|[Цц]ентъра[^,–-]*|централната част[^,–-]*|[^,–-]*махала)", t)
        return "part", (_area(m.group(1)) if m else "")
    m = re.search(r"(Турската махала|[Цц]ентъра на селото|централната част на селото|[А-Яа-я]+ махала|ул\.[^,–-]+)", t)
    if m:
        return "part", _area(m.group(1))
    return "whole", ""


def window(t, day):
    """(начало, край) като 'YYYY-MM-DDTHH:MM' по текста „от 09:00 до 15:00 часа“ / „до 17:00“."""
    tm = r"(\d{1,2})[:.,](\d{2})"
    m = re.search(rf"на\s+(\d\d)\.(\d\d)\.(\d{{4}}).{{0,20}}?от\s+{tm}.{{0,20}}?до\s+{tm}.{{0,25}}?на\s+(\d\d)\.(\d\d)\.(\d{{4}})", t)
    if m:
        g = m.groups()
        return (f"{g[2]}-{g[1]}-{g[0]}T{int(g[3]):02d}:{g[4]}", f"{g[9]}-{g[8]}-{g[7]}T{int(g[5]):02d}:{g[6]}")
    m = re.search(rf"от\s+{tm}\s*(?:ч\.?|часа)?\s*до\s+{tm}", t)
    if m:
        b = f"{day}T{int(m.group(1)):02d}:{m.group(2)}"
        e = f"{day}T{int(m.group(3)):02d}:{m.group(4)}"
        if e <= b:
            e = (datetime.fromisoformat(e) + timedelta(days=1)).isoformat(timespec="minutes")
        return b, e
    m = re.search(rf"до\s+{tm}", t) or re.search(r"до\s+(\d{1,2})\s*(?:ч|часа)", t)
    if m:
        hh = int(m.group(1)); mm = m.group(2) if m.lastindex >= 2 else "00"
        return None, f"{day}T{hh:02d}:{mm}"
    return None, None


def archar_part(lines):
    """Частта от публикацията за Арчар: заглавен ред „с. Арчар“ + текста до следващото село."""
    out, on = [], False
    head = re.compile(r"^(с\.|гр\.|село|град|група)\s*\S", re.I)
    for l in lines:
        if re.search(VILLAGE, l):
            on = True
            rest = re.sub(rf"^(с\.|село)?\s*{VILLAGE}\s*", "", l).strip(" –-:")
            if rest:
                out.append(rest)
            continue
        if on:
            if head.match(l) and len(l) < 40:
                break
            out.append(l)
            if len(" ".join(out)) > 400:
                break
    return " ".join(out).strip()


# ---------- ВиК Видин ----------
def fetch_vidin():
    base = "https://vik-vidin.com/wp-json/wp/v2/posts"
    seen, items = set(), []
    for q in (VILLAGE, "Добри дол"):
        r = get(base, params={"search": q, "per_page": 50, "_fields": "id,date,modified,link,title,content,categories"})
        for p in r.json():
            if p["id"] in seen:
                continue
            seen.add(p["id"])
            lines = text_of(p["content"]["rendered"])
            full = " ".join(lines)
            if not re.search(VILLAGE, full):
                continue                      # „Добри дол“ без Арчар — не е за нас
            part = archar_part(lines) or full[:400]
            if re.search(r"дезинфекц", part + p["title"]["rendered"], re.I):
                continue
            pub = p["date"][:16]
            b, e = window(part, pub[:10])
            sc, area = scope_of(part)
            items.append({"src": "vidin", "id": p["id"], "pub": pub, "mod": p["modified"][:16],
                          "b": b, "e": e, "scope": sc, "area": area, "cause": cause_of(part),
                          "text": part, "url": f"https://vik-vidin.com/?p={p['id']}",
                          "notice": p["categories"] == [5]})
    return items


# ---------- ВиК Монтана (ПС „Добри дол“) ----------
MON_RX = re.compile(r"Добри\s*[дД]ол|Сливата|Замфир|Орсоя|прилежащ|община Лом", re.I)


def mon_group(t):
    if re.search(r"електр|ЕРМ|ЧЕЗ|ел\.\s*захр", t, re.I):
        return "power"
    if re.search(r"ПС|П\.С\.|помпена станция|напорн", t) and re.search(r"Добри\s*[дД]ол", t, re.I):
        return "ps"
    if re.search(r"^.{0,40}с\.\s*Добри\s*[дД]ол", t):
        return "dd_village"
    return "lom"


def fetch_montana(pages=2):
    items = []
    for kind in ("breakdown", "repair"):
        for pg in range(1, pages + 1):
            r = get(f"http://vikmontana.com/bg/messages/{kind}.html", params={"page": pg})
            r.encoding = "utf-8"
            for blk in re.findall(r'<div class="list-item">(.*?)<div class="clear">', r.text, re.S):
                title = " ".join(text_of(re.search(r"<h2>(.*?)</h2>", blk, re.S).group(1))) if "<h2>" in blk else ""
                d = re.search(r"(\d\d)\.(\d\d)\.(\d{4})", blk)
                body = re.search(r'list-item-text">(.*?)<a ', blk, re.S)
                url = re.search(r'href="([^"]+/\d+\.html)"', blk)
                t = " ".join(text_of(body.group(1))) if body else ""
                if not d or not MON_RX.search(title + " " + t):
                    continue
                items.append({"src": "montana", "id": int(re.search(r"/(\d+)\.html", url.group(1)).group(1)) if url else None,
                              "date": f"{d.group(3)}-{d.group(2)}-{d.group(1)}", "kind": "авария" if kind == "breakdown" else "планов ремонт",
                              "group": mon_group(title + " " + t), "title": title, "text": t,
                              "url": url.group(1) if url else None})
    return items


# ---------- архив ----------
def from_archive():
    a = read_json(ARCHIVE, {})
    v = []
    for x in a.get("vik_vidin", []):
        if x.get("id") == 16911:     # предварителното съобщение за 09.01 — същата авария като 16914
            continue
        d = x["date"]
        b = f"{d}T{x['start']}" if x.get("start") else None
        e = x.get("end")
        if e:
            e = (datetime.fromisoformat(f"{d}T{e[:-2]}") + timedelta(days=1)).isoformat(timespec="minutes") if e.endswith("+1") else f"{d}T{e}"
        v.append({"src": "vidin", "id": x.get("id"), "pub": (x.get("published") or "")[:16] or None,
                  "mod": (x.get("modified") or "")[:16] or None, "b": b, "e": e,
                  "scope": "whole" if x.get("scope") == "цяло" else ("part" if x.get("scope", "").startswith("частично") or x.get("scope") == "нарушено" else "unknown"),
                  "area": (re.search(r"\((.*)\)", x.get("scope", "")) or [None, ""])[1],
                  "cause": cause_of(x.get("cause", "") + " " + x.get("text", "")), "text": x["text"],
                  "url": x.get("url"), "archived": bool(x.get("archived")), "day": d})
    m = [{"src": "montana", "id": int(re.search(r"/(\d+)\.html", x["url"]).group(1)), "date": x["date"], "kind": x["kind"],
          "group": x["group"], "title": "", "text": x["text"], "url": x["url"]} for x in a.get("vik_montana_dobri_dol", [])]
    return v, m


def merge(old, new, key=lambda x: (x["src"], x["id"]) if x.get("id") else (x["src"], x.get("day") or x.get("date"), x.get("text", "")[:40])):
    idx = {key(x): i for i, x in enumerate(old)}
    for x in new:
        k = key(x)
        if k in idx:
            prev = old[idx[k]]
            if prev.get("mod") and x.get("mod") and x["mod"] != prev["mod"]:
                x["changed"] = (prev.get("changed") or 0) + 1      # ВиК е редактирал съобщението
            old[idx[k]] = {**prev, **x}
        else:
            old.append(x)
            idx[k] = len(old) - 1
    return old


def main():
    if_needed = "--if-needed" in sys.argv
    W = read_json(OUT, None)
    if W is None:
        v, m = from_archive()
        W = {"village": VILLAGE, "since": None, "vidin": v, "montana": m, "status": {}}
    st = W.setdefault("status", {})
    now = now_local()

    def due(name, minutes):
        last = st.get(name, {}).get("tried")
        return not if_needed or not last or now - datetime.fromisoformat(last) >= timedelta(minutes=minutes)

    for name, fn, mins in (("vidin", fetch_vidin, 50), ("montana", fetch_montana, 360)):
        if not due(name, mins):
            continue
        s = st.setdefault(name, {})
        s["tried"] = now.isoformat(timespec="minutes")
        try:
            got = fn()
            for x in got:
                if name == "vidin":
                    x["day"] = (x["b"] or x["e"] or x["pub"])[:10]
            W[name] = merge(W.get(name, []), got)
            s.update(ok=s["tried"], error=None, last=len(got))
            print(f"{name}: {len(got)} публикации")
        except Exception as e:          # сайтът е недостъпен — пазим старите данни
            s["error"] = f"{type(e).__name__}: {e}"[:200]
            print(f"{name}: грешка — {s['error']}")
    W["vidin"].sort(key=lambda x: x.get("b") or x.get("e") or x.get("pub") or "", reverse=True)
    W["montana"].sort(key=lambda x: x["date"], reverse=True)
    if not W.get("since"):
        W["since"] = now.isoformat(timespec="minutes")
    os.makedirs(DATA, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(W, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
