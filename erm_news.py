#!/usr/bin/env python3
"""
Съобщения на ЕРМ Запад, които засягат планираните прекъсвания — например
„ЕРМ Запад спира плановите ремонти по мрежата до 10 януари 2027 г.“ (07.12.2026).

Чете началната страница ermzapad.bg (каруселът с важни съобщения), отваря съобщенията,
в чието заглавие се говори за спиране/ограничаване на плановите ремонти, и вади периода
„От ДД.ММ.ГГГГ г. до ДД.ММ.ГГГГ г.“. Резултат: data/erm_notice.json.

  python erm_news.py              — винаги
  python erm_news.py --if-needed  — най-много веднъж на 6 ч
"""
import html
import json
import os
import re
import sys
from datetime import datetime, timedelta

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "erm_notice.json")
HOME = "https://ermzapad.bg/bg/"
UA = {"User-Agent": "Mozilla/5.0 (compatible; outage-monitor)", "Accept-Language": "bg"}
EVERY_H = 6
TITLE_RX = re.compile(r"(спира|преустановява|ограничава|отменя).{0,40}(планов|ремонт)", re.I)
D = r"(\d{1,2})\.(\d{1,2})\.(\d{4})"


def iso(m, i=0):
    return f"{m.group(3 + i)}-{int(m.group(2 + i)):02d}-{int(m.group(1 + i)):02d}"


def text_of(h):
    h = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</h\d>|</li>", "\n", h)
    return [re.sub(r"\s+", " ", html.unescape(x)).strip() for x in re.sub(r"<[^>]+>", " ", h).split("\n") if x.strip()]


def parse_notice(url, title, s):
    r = s.get(url, timeout=30)
    r.raise_for_status()
    lines = text_of(r.text)
    body = next((l for l in lines if re.search(r"От\s+" + D, l)), "") or next((l for l in lines if "ремонт" in l and len(l) > 80), "")
    pub = re.search(D, body) or re.search(r"(\d{2})\.(\d{2})\.(\d{4})\s*г\.\s*[–-]", " ".join(lines))
    per = re.search(r"[Оо]т\s+" + D + r"\s*г?\.?\s*до\s+" + D, body)
    full = " ".join(lines)
    return {
        "title": title, "url": url,
        "published": iso(pub) if pub else None,
        "from": iso(per) if per else None, "to": iso(per, 3) if per else None,
        # „ограничава до минимум … единствено неотложни“ — важи веднага (от публикуването)
        "restrict": bool(re.search(r"до минимум|единствено неотложни|само неотложни", full)),
        "text": body[:400],
    }


def main():
    try:
        with open(OUT, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {"checked": None, "status": None, "notices": []}
    now = datetime.now()
    if "--if-needed" in sys.argv and st.get("checked"):
        try:
            if now - datetime.fromisoformat(st["checked"]) < timedelta(hours=EVERY_H):
                print("ЕРМ съобщения: проверено скоро.")
                return
        except ValueError:
            pass
    st["checked"] = now.isoformat(timespec="minutes")
    s = requests.Session()
    s.headers.update(UA)
    try:
        r = s.get(HOME, timeout=30)
        r.raise_for_status()
        found = {}
        for blk in [c[:2500] for c in r.text.split('class="reason-info__content')[1:]]:   # всяко съобщение от карусела
            t = re.search(r'reason-info__title">(.*?)<', blk, re.S)
            a = re.search(r'href="([^"]+)"', blk)
            if t and a and TITLE_RX.search(html.unescape(t.group(1))):
                found[a.group(1)] = re.sub(r"\s+", " ", html.unescape(t.group(1))).strip()
        known = {n["url"]: n for n in st.get("notices", [])}
        for url, title in found.items():
            if url not in known:
                known[url] = parse_notice(url, title, s)
            known[url]["active"] = True                 # още е на началната страница
        for url, n in known.items():
            if url not in found:
                n["active"] = False
        st["notices"] = sorted(known.values(), key=lambda n: n.get("published") or "", reverse=True)[:20]
        st["status"] = "ok"
        print(f"ЕРМ съобщения: {len(found)} за плановите ремонти на началната страница")
    except Exception as e:                               # сайтът не отговаря — пазим старото
        st["status"] = f"{type(e).__name__}: {e}"[:200]
        print("ЕРМ съобщения: грешка —", st["status"])
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
