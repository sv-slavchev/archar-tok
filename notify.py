#!/usr/bin/env python3
"""
Известия в Telegram канал (пуска се след report.py, чете docs/data.json).

Нужни са:
  - TELEGRAM_BOT_TOKEN — токенът от @BotFather (GitHub → Settings → Secrets → Actions)
  - data/notify_config.json — {"channel": "@име_на_канала", "admin_chat": null, "enabled": {...}}
    Ботът трябва да е администратор на канала с право да публикува.

Какво се праща (всяко само веднъж — помни се в data/notify_state.json):
  power   — ЕРМ показва спрян ток в селото / токът е възстановен (по ЕРМ)
  planned — планирано прекъсване утре (вечерта преди това, след 18:00)
  sensor  — спиране, засечено от датчика в селото (с отметка дали ЕРМ го показва)
  water   — нова авария на водата от ВиК Видин
  voltage — вечерна бележка, ако днес напрежението е падало под 207 V
  monthly — справка за изминалия месец (на 1-во число след 09:00)
  admin   — само до admin_chat: датчикът мълчи над 2 ч

При първо пускане нищо старо не се праща: всяко събитие има „срок на годност“ от няколко часа.
  python notify.py            — пращане
  python notify.py --dry-run  — само отпечатва какво би пратило
"""
import html
import json
import os
import sys
from datetime import datetime, timedelta

import requests

import monitor

DATA = monitor.DATA
TZ = monitor.TZ
ROOT = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(DATA, "notify_config.json")
STATE = os.path.join(DATA, "notify_state.json")
DJ = os.path.join(ROOT, "docs", "data.json")
MON = ["януари", "февруари", "март", "април", "май", "юни", "юли", "август", "септември", "октомври", "ноември", "декември"]
DRY = "--dry-run" in sys.argv


def read_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def P(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def t(d):
    return d.strftime("%H:%M")


def dm(d):
    return d.strftime("%d.%m")


def dur(h):
    m = round(h * 60)
    if m < 60:
        return f"{m} мин"
    return f"{m // 60} ч {m % 60:02d} мин" if m % 60 else f"{m // 60} ч"


def sec(s):
    return f"до {s} сек" if s < 90 else dur(s / 3600)


def num(v):
    return ("%.1f" % v).replace(".", ",")


def pl(n, one, many):
    return f"{n} {one if n == 1 else many}"


def site_url():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        o, r = repo.split("/", 1)
        return f"https://{o.lower()}.github.io/{r}/"
    return ""


def send(token, chat, text):
    if DRY or not token:
        print(f"--- до {chat} ---\n{text}\n")
        return True
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=20,
                          data={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"})
        ok = r.status_code == 200 and r.json().get("ok")
        if not ok:
            print(f"Telegram: {r.status_code} {r.text[:200]}", file=sys.stderr)
        return ok
    except requests.RequestException as e:
        print(f"Telegram: {type(e).__name__}", file=sys.stderr)
        return False


def events(D, now, on):
    """Връща списък (ключ, до_кого, текст). до_кого: 'ch' (каналът) или 'admin'."""
    out = []
    city = (D.get("city") or "").upper()
    place = (D.get("city") or "").title()
    url = site_url()
    link = f'\n<a href="{url}">Повече на страницата</a>' if url else ""
    main = [i for i in D.get("incidents", []) if city in (i.get("city") or "").upper()]
    ntp = len([1 for t_ in (D.get("tps") or {}).values() if city in (t_.get("city") or "").upper()]) or 14

    # --- ток по ЕРМ ---
    if on("power"):
        for i in main:
            b = P(i["b"])
            if not b:
                continue
            kind = "планирано прекъсване" if i.get("planned") else "авария"
            whole = "цялото село" if len(i.get("tps", [])) >= ntp * .85 else f"{len(i.get('tps', []))} от {ntp} трафопоста"
            if now - b < timedelta(hours=6):
                exp = P(i.get("exp"))
                out.append((f"pw-on-{i['b']}", "ch",
                            f"⚡ <b>Спрян ток в {place}</b> ({kind}) от {t(b)} — {whole}."
                            + (f"\nОчакван край по ЕРМ: {t(exp)}{' (' + dm(exp) + ')' if exp.date() != b.date() else ''}." if exp else "") + link))
            if not i.get("ongoing"):
                e = P(i.get("e"))
                if e and now - e < timedelta(hours=6):
                    out.append((f"pw-off-{i['b']}", "ch", f"✅ <b>Токът в {place} е възстановен</b> около {t(e)} (по ЕРМ), след {dur(i.get('h') or 0)}."))

    # --- планирано утре ---
    if on("planned") and now.hour >= 18:
        tomorrow = (now + timedelta(days=1)).date()
        notices = D.get("erm_notices") or []
        for p in D.get("planned") or []:
            b, e = P(p.get("b")), P(p.get("e"))
            if not b or city not in (p.get("city") or "").upper() or b.date() != tomorrow:
                continue
            day = b.date().isoformat()
            stop = any(n.get("from") and n.get("to") and n["from"] <= day <= n["to"] for n in notices)
            restr = any(n.get("restrict") and n.get("active") is not False and (n.get("published") or "") <= day
                        and (not n.get("from") or day < n["from"]) for n in notices)
            extra = ("\nЕРМ е спрял плановите ремонти за този период — вероятно ще бъде отменено." if stop else
                     "\nЕРМ ограничава плановите ремонти до неотложните — може да бъде отменено." if restr else "")
            out.append((f"plan-{p['b']}", "ch", f"🗓 <b>Утре ({dm(b)}) планирано прекъсване</b> в {place}: {t(b)}–{t(e) if e else '…'}.{extra}{link}"))

    S = D.get("sensor")
    live = S and S.get("mode") == "live"
    # --- датчик: известява само за по-дълги спирания (кратките „пуска-спира“ остават за статистиката) ---
    if on("sensor") and live:
        ongoing = [i for i in main if i.get("ongoing")]
        ds = P(S.get("down_since"))
        if ds and now - ds < timedelta(hours=6):
            erm_txt = ""
            if ongoing:
                exp = P(ongoing[-1].get("exp"))
                erm_txt = f"\nЕРМ показва {'планирано прекъсване' if ongoing[-1].get('planned') else 'авария'}" + (f", очакван край {t(exp)}." if exp else ".")
            else:
                erm_txt = "\nЕРМ все още не показва прекъсване в справката си."
            out.append((f"down-{S['down_since']}", "ch",
                        f"⚠️ <b>Вероятно спрян ток в {place}</b> — датчикът в селото не отговаря от {t(ds)}.{erm_txt}{link}"))
        for o in S.get("outages", []):
            a, b = P(o["off"]), P(o["on"])
            if not b or now - b > timedelta(hours=3):
                continue
            if o.get("test") or o.get("erm") or o.get("sec", 0) < 300:      # обявено от ЕРМ (идва тяхното известие) или кратко спиране
                continue
            out.append((f"sens-{o['on']}", "ch",
                        f"✅ <b>Токът дойде</b> в {b.strftime('%H:%M')} (по датчика в селото) — без ток около {sec(o['sec'])}, от {t(a)}.\n<b>ЕРМ не е обявявал</b> това прекъсване."))

    # --- напрежение под нормата днес ---
    if on("voltage") and live and now.hour >= 22:
        today = now.date().isoformat()
        d = next((x for x in S.get("daily", []) if x["d"] == today), None)
        if d and d.get("lo"):
            out.append((f"volt-{today}", "ch",
                        f"🔻 <b>Ниско напрежение днес</b>: под 207 V общо около {dur(d['lo'] / 6)}; "
                        f"най-ниско 10-мин. средно {num(d['avg_min'])} V, моментно {num(d['min'])} V (норма 207–253 V)."))

    # --- вода ---
    if on("water"):
        for w in (D.get("water") or {}).get("vidin") or []:
            pub = P(w.get("pub"))
            if not pub or now - pub > timedelta(hours=6) or w.get("archived"):
                continue
            b, e = P(w.get("b")), P(w.get("e"))
            scope = {"whole": "цялото село", "part": "част от селото" + (f" ({w['area']})" if w.get("area") else "")}.get(w.get("scope"), "")
            when = (f"{t(b)}–{t(e)}" if b and e else f"до {t(e)}" if e else f"от {t(b)}" if b else "")
            out.append((f"water-{w.get('pub')}", "ch",
                        f"💧 <b>Авария на водата</b> в {place}{' — ' + scope if scope else ''}{', ' + when if when else ''}."
                        + (f"\n{html.escape((w.get('text') or '')[:300])}" if w.get("text") else "")))

    # --- месечна справка ---
    if on("monthly") and now.day == 1 and now.hour >= 9:
        last = (now.replace(day=1) - timedelta(days=1))
        m0 = last.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        m1 = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        L = [i for i in main if P(i["b"]) and m0 <= P(i["b"]) < m1]
        u = [i for i in L if not i.get("planned")]
        hrs = sum(i.get("h") or 0 for i in L)
        longest = max(L, key=lambda i: i.get("h") or 0, default=None)
        lines = [f"📊 <b>{place} — {MON[m0.month - 1]} {m0.year}</b>",
                 f"Прекъсвания по ЕРМ: <b>{len(L)}</b> ({pl(len(u), 'авария', 'аварии')}, {pl(len(L) - len(u), 'планирано', 'планирани')}), общо без ток {dur(hrs)}."]
        if longest:
            lines.append(f"Най-дълго: {dur(longest.get('h') or 0)} на {dm(P(longest['b']))}.")
        if live:
            so = [o for o in S.get("outages", []) if not o.get("test") and P(o["on"]) and m0 <= P(o["on"]) < m1]
            un = [o for o in so if not o.get("erm")]
            dd = [x for x in S.get("daily", []) if m0.date().isoformat() <= x["d"] < m1.date().isoformat()]
            lines.append((f"Датчикът в селото: <b>{pl(len(so), 'реално спиране', 'реални спирания')}</b>, от тях <b>{len(un)}</b> необявени от ЕРМ." if so else "Датчикът в селото: не е засякъл спирания."))
            if dd:
                n = sum(x["n"] for x in dd)
                bad = sum(x["lo"] + x["hi"] for x in dd)
                lo_days = sum(1 for x in dd if x["lo"])
                lines.append(f"Напрежение: средно {num(sum(x['avg'] * x['n'] for x in dd) / n)} V, най-ниско {num(min(x['avg_min'] for x in dd))} V; "
                             f"в нормата {num(100 * (1 - bad / n))}% от времето" + (f", под 207 V в {pl(lo_days, 'ден', 'дни')}." if lo_days else "."))
        if url:
            lines.append(f'<a href="{url}report.html?from={m0.date()}&to={(m1 - timedelta(days=1)).date()}">Справка и чернова на жалба за месеца</a>')
        out.append((f"month-{m0:%Y-%m}", "ch", "\n".join(lines)))

    # --- датчикът мълчи (само до администратора) ---
    if on("admin") and live and S.get("last"):
        lt, chk = P(S["last"]["t"]), P(S.get("checked")) or now
        if lt and chk - lt > timedelta(hours=2):
            out.append((f"sensoff-{S['last']['t']}", "admin",
                        f"⚠️ Датчикът в {place} мълчи от {dm(lt)} {t(lt)} — спрян ток, Wi-Fi или контактът е изваден."))
    return out


def main():
    cfg = read_json(CFG, {})
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chan, admin = cfg.get("channel"), cfg.get("admin_chat")
    if not chan and not DRY:
        print("Известия: няма канал в data/notify_config.json.")
        return
    if not token and not DRY:
        print("Известия: липсва TELEGRAM_BOT_TOKEN.")
        return
    D = read_json(DJ, None)
    if not D:
        print("Известия: няма docs/data.json.")
        return
    en = cfg.get("enabled") or {}
    on = lambda k: en.get(k, True)
    now = datetime.now(TZ).replace(tzinfo=None)
    st = read_json(STATE, {"sent": []})
    sent = list(st.get("sent", []))
    n = 0
    for key, to, text in events(D, now, on):
        if key in sent:
            continue
        chat = chan if to == "ch" else admin
        if not chat:
            continue
        if send(token, chat, text):
            sent.append(key)
            n += 1
    if not DRY:
        st["sent"] = sent[-500:]
        st["checked"] = now.strftime("%Y-%m-%d %H:%M")
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
    print(f"Известия: изпратени {n}.")


if __name__ == "__main__":
    main()
