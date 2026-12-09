"""Avengers: Doomsday show watcher for Coimbatore (District.in + cinepolisindia.com) -> Telegram.

Runs every 5 minutes on this PC (Task Scheduler) and on GitHub Actions. Alerts when:
  * a watched date opens for booking,
  * a new show at/after MIN_TIME appears on a watched date,
  * an evening show that was sold out gets seats again (if ALERT_ON_SEATS).
State is kept in state.json next to this file so you are only told once.
"""
import json, os, re, sys, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---- settings -------------------------------------------------------------
WATCH_DATES = ["2026-12-17"]          # add "2026-12-18" ... as needed
MIN_TIME = "18:00"                    # only shows starting at/after this time
MAX_TIME = "22:00"                    # ...and at/before this time (10:55 PM is too late)
ALERT_ON_SEATS = True                 # alert when a sold-out evening show frees seats
NTFY_TOPIC = "doomsday-cbe-7q4x9k2m"  # subscribe to this topic in the ntfy app
MOVIE_URL = "https://www.district.in/movies/avengers-doomsday-movie-tickets-in-coimbatore-MV176735"
IGNORE = ["Miraj"]                    # theatres to skip (text in District's cinema name)
ONLY = ["Fun Cinema Republic Mall"]   # if set, watch only these theatres (others sold out)
# Priority theatres: own urgent alert + their booking page opens in the browser.
# key = text in District's cinema name, value = cinema page
PRIORITY = {
    "Fun Cinema Republic Mall": "https://www.district.in/movies/cinepolis-fun-cinema-republic-mall-peelamedu-coimbatore-CD135",
}
# ---------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
STATE = HERE / "state.json"
LOG = HERE / "alert.log"
IST = timezone(timedelta(hours=5, minutes=30))
CLOUD = bool(os.getenv("GITHUB_ACTIONS"))
LOCAL_DESKTOP = os.name == "nt" and not CLOUD
CINEPOLIS_EVERY_MIN = 15     # Cinepolis rate-limits; check it at most this often
CINEPOLIS_BACKOFF_MIN = 60   # after a 403/429, leave it alone this long
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def log(msg):
    line = f"{datetime.now(IST):%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-IN,en"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def popup(title, body):
    """Windows fallback: beep + message box (non-blocking)."""
    import subprocess
    esc = lambda t: t.replace("'", "''")
    ps = ("[console]::beep(880,400);[console]::beep(880,400);Add-Type -AssemblyName PresentationFramework;"
          f"[System.Windows.MessageBox]::Show('{esc(body)}','{esc(title)}')")
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def load_config():
    """config.json (kept out of the script): whatsapp_phone, whatsapp_apikey, telegram_token, telegram_chat_id."""
    p = HERE / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    for key in ("telegram_token", "telegram_chat_id"):
        if os.getenv(key.upper()):
            cfg[key] = os.environ[key.upper()]
    return cfg


def _whatsapp(cfg, text):
    # CallMeBot: https://www.callmebot.com/blog/free-api-whatsapp-messages/
    from urllib.parse import urlencode
    q = urlencode({"phone": cfg["whatsapp_phone"], "text": text, "apikey": cfg["whatsapp_apikey"]})
    with urllib.request.urlopen(f"https://api.callmebot.com/whatsapp.php?{q}", timeout=40) as r:
        out = r.read().decode("utf-8", "replace")
    if r.status != 200 or "ERROR" in out.upper():
        raise RuntimeError(out[:200])


def _telegram(cfg, text):
    data = json.dumps({"chat_id": cfg["telegram_chat_id"], "text": text,
                       "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{cfg['telegram_token']}/sendMessage",
                                 data=data, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).read()


def push(title, body, click=None, priority="high"):
    cfg = load_config()
    title += " (cloud)" if CLOUD else " (PC)"
    text = f"{title}\n\n{body}" + (f"\n\nBook: {click}" if click else "")
    channels = []
    if cfg.get("whatsapp_phone") and cfg.get("whatsapp_apikey"):
        channels.append(("whatsapp", lambda: _whatsapp(cfg, text)))
    if cfg.get("telegram_token") and cfg.get("telegram_chat_id"):
        channels.append(("telegram", lambda: _telegram(cfg, text)))
    if not channels and not CLOUD:
        channels.append(("ntfy", lambda: _ntfy(title, body, click, priority)))
    sent = False
    for name, send in channels:
        try:
            send()
            log(f"sent via {name}")
            sent = True
        except Exception as e:
            log(f"{name} failed ({e!r})")
    if LOCAL_DESKTOP and (not sent or priority == "urgent"):
        popup(title, body)  # always also pop up on this PC for urgent alerts


def telegram_setup():
    """After messaging your bot once, print your chat_id."""
    cfg = load_config()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{cfg['telegram_token']}/getUpdates", timeout=30) as r:
        upd = json.loads(r.read())
    ids = {u["message"]["chat"]["id"] for u in upd.get("result", []) if "message" in u}
    print("chat ids:", ids or "none - send your bot any message first")


def _ntfy(title, body, click=None, priority="high"):
    headers = {"Title": title.encode("utf-8"), "Priority": priority, "Tags": "movie_camera"}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(f"https://ntfy.sh/{NTFY_TOPIC}", data=body.encode("utf-8"),
                                 headers=headers, method="POST")
    urllib.request.urlopen(req, timeout=30).read()


def parse(html):
    """Return (open_dates, selected_date, {sid: session}) from a District movie page."""
    dates = json.loads(re.search(r'"showDates":(\[[^\]]*\])', html).group(1))
    selected = re.search(r'"selectedShowDate":"([^"]*)"', html).group(1)
    dec = json.JSONDecoder()
    sessions = {}
    for m in re.finditer(r'"sessions":\[', html):
        names = re.findall(r'"name":"([^"]+)"', html[max(0, m.start() - 4000):m.start()])
        cinema = names[-1] if names else "?"
        arr, _ = dec.raw_decode(html, m.end() - 1)
        for s in arr:
            sid = f'{s.get("cid")}-{s.get("sid")}'
            seats = sum(a.get("sAvail", 0) or 0 for a in s.get("areas", []))
            sessions[sid] = {
                "cinema": cinema.replace(", Coimbatore", ""),
                "date": s.get("showDate"),
                "time": (s.get("showTimeLocal") or "")[11:16],
                "text": s.get("showTimeText"),
                "seats": seats,
            }
    return dates, selected, sessions


CINEPOLIS_API = "https://api.cinepolisindia.com/api"
CINEPOLIS_CITY = 39  # Coimbatore


def cinepolis_sessions(d):
    """Doomsday sessions on cinepolisindia.com (Fun Republic Mall) for date d."""
    get = lambda p: json.loads(urllib.request.urlopen(urllib.request.Request(
        f"{CINEPOLIS_API}/{p}", headers={"User-Agent": UA, "Origin": "https://cinepolisindia.com"}), timeout=30).read())
    movies = [m for m in get(f"movies/now-playing/?city_id={CINEPOLIS_CITY}")["data"] if "DOOMSDAY" in m["Title"].upper()]
    out = {}
    for m in movies:
        mid = m["ID"]
        version = m["Title"].upper().split("DOOMSDAY", 1)[1].strip()  # e.g. "(3D) (ENG)"
        data = get(f"movies/show-times/{mid}/?show_date={d}&movie_id={mid}&isVip=N&city_id={CINEPOLIS_CITY}")["data"]
        for c in data:
            for sc in c.get("Screens", []):
                for s in sc.get("ShowTimes", []):
                    if s.get("SessionBusinessDate", "")[:10] != d or not s.get("AllowTicketSales"):
                        continue
                    hhmm = s["Showtime"][11:16]  # API's clock time is local (IST) despite the Z
                    out[f'cin-{s["CinemaId"]}-{s["SessionId"]}'] = {
                        "cinema": f"Cinepolis Fun Cinema Republic Mall {version} [cinepolisindia.com]"
                                  if s["CinemaId"] == "743" else s.get("CinemaName", "Cinepolis"),
                        "date": d,
                        "time": hhmm,
                        "text": datetime.strptime(hhmm, "%H:%M").strftime("%I:%M %p"),
                        "seats": s.get("SeatsAvailable") or 0,
                        "url": f"https://cinepolisindia.com/movie-details/{mid}",
                    }
    return out


def main():
    state = json.loads(STATE.read_text()) if STATE.exists() else {"dates": [], "sessions": {}}
    first_run = not STATE.exists()
    alerts, summary, open_urls = [], [], []
    today = datetime.now(IST).strftime("%Y-%m-%d")
    if today > max(WATCH_DATES):
        log("all watched dates are past; nothing to do")
        return
    now_ts = time.time()
    cinepolis_due = now_ts >= state.get("cinepolis_next", 0)

    try:
        open_dates, _, _ = parse(fetch(MOVIE_URL))
    except Exception as e:
        open_dates = None
        log(f"district unavailable: {e!r}")

    for d in WATCH_DATES:
        sessions = {}
        if open_dates is None:
            pass
        elif d not in open_dates:
            log(f"{d}: District not open yet (open: {', '.join(open_dates)})")
        else:
            if d not in state["dates"]:
                state["dates"].append(d)
                if not first_run:
                    alerts.append(f"BOOKING OPEN for {d}!")
            try:
                _, selected, sessions = parse(fetch(f"{MOVIE_URL}?fromdate={d}"))
                if selected != d:
                    log(f"{d}: District page returned {selected}, skipping it")
                    sessions = {}
            except Exception as e:
                log(f"district error: {e!r}")
        if cinepolis_due:
            try:
                sessions.update(cinepolis_sessions(d))
                state["cinepolis_next"] = now_ts + CINEPOLIS_EVERY_MIN * 60 - 30
            except urllib.error.HTTPError as e:
                wait = CINEPOLIS_BACKOFF_MIN if e.code in (403, 429) else 5
                state["cinepolis_next"] = now_ts + wait * 60
                log(f"cinepolis refused ({e.code}); next try in {wait} min")
            except Exception as e:
                log(f"cinepolis error: {e!r}")
        evening = {k: v for k, v in sessions.items() if v["date"] == d and MIN_TIME <= v["time"] <= MAX_TIME
                   and not any(x.lower() in v["cinema"].lower() for x in IGNORE)
                   and (not ONLY or any(x.lower() in v["cinema"].lower() for x in ONLY))}
        new, freed = [], []
        for k, v in evening.items():
            old = state["sessions"].get(k)
            if old is None:
                if not first_run:
                    new.append(v)
            elif ALERT_ON_SEATS and old["seats"] == 0 and v["seats"] > 0:
                freed.append(v)
            state["sessions"][k] = v
        fmt = lambda v: f'{v["text"]} {v["cinema"]} ({v["seats"]} seats)'
        for key, page in PRIORITY.items():
            hits = [v for v in new + freed if key in v["cinema"]]
            if hits:
                alerts.insert(0, f"*** {key.upper()} EVENING SHOWS OPEN ({d}) ***\n" + "\n".join(fmt(v) for v in hits))
                open_urls.extend(v["url"] for v in hits if v.get("url"))
                if any(not v.get("url") for v in hits):
                    open_urls.append(f"{page}?fromdate={d}")
        is_pri = lambda v: any(k in v["cinema"] for k in PRIORITY)
        new_rest = [v for v in new if not is_pri(v)]
        freed_rest = [v for v in freed if not is_pri(v)]
        if new_rest:
            alerts.append(f"{d} new evening shows:\n" + "\n".join(fmt(v) for v in sorted(new_rest, key=lambda x: x["time"])))
        if freed_rest:
            alerts.append(f"{d} seats back:\n" + "\n".join(fmt(v) for v in freed_rest))
        if first_run:
            shows = sorted(evening.values(), key=lambda x: (x["time"], x["cinema"]))
            summary.append(f"{d}:\n" + ("\n".join(fmt(v) for v in shows) if shows else "no shows in this time window yet"))
        log(f"{d}: {len(evening)} evening shows, {len(new)} new, {len(freed)} freed")

    STATE.write_text(json.dumps(state, indent=1))
    if alerts:
        body = "\n\n".join(alerts)
        log("ALERT: " + body.replace("\n", " | "))
        push("Avengers: Doomsday - Coimbatore", body, click=(open_urls or [MOVIE_URL])[0], priority="urgent")
        import webbrowser
        for u in [] if not LOCAL_DESKTOP else dict.fromkeys(open_urls or [f"{MOVIE_URL}?fromdate={WATCH_DATES[0]}"]):
            webbrowser.open(u)  # booking page ready - pick seats and pay
    elif first_run:
        push("Doomsday watcher running", f"Watching {', '.join(ONLY) or 'all theatres'}, shows {MIN_TIME}-{MAX_TIME}.\n\n" + "\n\n".join(summary) +
             "\n\nYou'll be pinged with seat counts on new shows or when sold-out shows free up seats.", click=MOVIE_URL, priority="default")


if __name__ == "__main__":
    if "--telegram-setup" in sys.argv:
        telegram_setup()
        sys.exit()
    if "--test" in sys.argv:
        push("Test alert", "If you see this, Doomsday alerts will reach your phone.", click=MOVIE_URL)
        print("test push sent")
        sys.exit()
    for attempt in range(3):
        try:
            main()
            break
        except Exception as e:
            log(f"error: {e!r}")
            time.sleep(20)
