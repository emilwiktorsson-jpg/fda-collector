#!/usr/bin/env python3
"""hansa_watch – tät bevakning av Hansa Biopharma (HNSA) inför FDA-beskedet om imlifidase (PDUFA 2026-12-19).

Ett varv per anrop (slingan ligger i .github/workflows/hansa.yml):
  1. Hansas pressmeddelanden via Cision (engelska + svenska) – den officiella kanalen, kontrolleras varje varv.
  2. Hansas egen pressida – reserv om Cision släpar.
  3. Google Nyheter (Hansa, imlifidase, Simtra/Halle) – vart NEWS_EVERY:e varv; fångar medier, analytiker, rykten.
FDA:s egna flöden bevakas redan av collector.py (imlifidase finns i pdufa-calendar.csv).

Nya poster → ntfy-notis direkt. Tillstånd i data/hansa-seen.json. Första körningen notifierar inget gammalt.
Inga order läggs. Notisen är information, inte en köp- eller säljrekommendation.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import unicodedata
import zoneinfo

import feedparser
import requests

DATA = os.environ.get("DATA_DIR", "data")
STATE = os.path.join(DATA, "hansa-seen.json")
ERRLOG = os.path.join(DATA, "hansa-errors.log")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
PASS = int(os.environ.get("PASS", "1"))               # varvnummer från slingan
NEWS_EVERY = int(os.environ.get("NEWS_EVERY", "5"))   # Google Nyheter vart N:e varv
NEWS_MAX_AGE_H = 12                                   # äldre artiklar notifieras inte
NEWS_MAX_PER_PASS = 4                                 # fler än så buntas i en notis
PDUFA = dt.date(2026, 12, 19)
SE = zoneinfo.ZoneInfo("Europe/Stockholm")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

CISION = [("en", "https://news.cision.com/hansa-biopharma-ab/ListItems?format=rss"),
          ("sv", "https://news.cision.com/se/hansa-biopharma-ab/ListItems?format=rss")]
SITE = "https://www.hansabiopharma.com/media/press-releases/"
SITE_LINK = re.compile(r'href="(/media/press-releases/20\d\d/([a-z0-9-]+)/)"')
GNEWS = "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={gl}:{lang}"
NEWS_QUERIES = [("%22Hansa+Biopharma%22+when:1d", "sv", "SE", "sv"),
                ("%22Hansa+Biopharma%22+when:1d", "en-US", "US", "en"),
                ("imlifidase+when:1d", "en-US", "US", "en"),
                ("Simtra+(Halle+OR+FDA)+when:1d", "en-US", "US", "en")]

# --- klassning av pressmeddelanden (titel + ingress, båda språken) ---
CRL = re.compile(r"complete response|\bCRL\b|komplett svarsbrev|inte godkän|not approv|declin\w+ to approve|"
                 r"refus\w+ to (file|approve)", re.I)
DELAY = re.compile(r"(PDUFA|action date|måldatum|review|granskning)\W.{0,80}(extend|delay|postpon|förläng|senarel|skjut)|"
                   r"(extend|delay|postpon|förläng|senarel|skjut)\w*.{0,80}(PDUFA|action date|måldatum|review period)|"
                   r"major amendment", re.I | re.S)
APPROVED = re.compile(r"FDA approv(es|ed|al of|al for)|approv(ed|al) by the (U\.?S\.? )?(FDA|Food and Drug)|"
                      r"(receiv|grant|obtain|secur)\w+ (U\.?S\.? )?(FDA )?(marketing |accelerated |full )?approval|"
                      r"FDA (har )?godkän|godkän\w* av (den amerikanska läkemedelsmyndigheten|FDA)|"
                      r"(amerikanska läkemedelsmyndigheten|FDA).{0,40}(har godkänt|godkänner)|"
                      r"(erhåll|få)\w* (FDA[- ])?godkännande", re.I | re.S)
NOT_DECISION = re.compile(r"PDUFA[- ]dat|måldatum|ansökan om|application for|submission|submits|lämna\w* in|accept(s|ed|erat)",
                          re.I)
MANUF = re.compile(r"Simtra|\bHalle\b|manufactur|tillverk|inspection|inspektion|form 483|warning letter|\bGMP\b|"
                   r"contaminat|kontaminer|supply|leverans", re.I)
FDA_ISH = re.compile(r"\bFDA\b|Food and Drug|PDUFA|\bBLA\b|läkemedelsmyndighet|regulator", re.I)
CAPITAL = re.compile(r"share issue|rights issue|directed issue|offering|nyemission|riktad emission|företrädesemission|"
                     r"convertible|konvertib|loan facility|lånefacilitet", re.I)
ROUTINE = re.compile(r"to participate|participating in|presenting at|deltar i|presenterar vid|conference call|"
                     r"telefonkonferens|bjuder in till|to host", re.I)
# --- nyhetsartiklar ---
RELEVANT = re.compile(r"hansa bio|\bhansa\b|imlifidase|idefirix|simtra", re.I)
HOT = re.compile(r"\bFDA\b|simtra|\bhalle\b|dementi|kommenter|bemöt|svarar|godkän|approv|\bCRL\b|complete response|"
                 r"handelsstopp|halt|PDUFA|tillverk|manufactur|inspekt|inspection|483|warning letter|rusar|rasar", re.I)

S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "sv,en;q=0.8"})


def now():
    return dt.datetime.now(dt.timezone.utc)


def log_error(msg):
    print("FEL:", msg, file=sys.stderr)
    try:
        with open(ERRLOG, "a", encoding="utf-8") as f:
            f.write(f"{now().isoformat(timespec='seconds')} {msg}\n")
    except OSError:
        pass


def fetch(url):
    r = S.get(url, timeout=20)
    r.raise_for_status()
    return r


def slug(text, n=60):
    t = unicodedata.normalize("NFKD", html.unescape(text)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:n]


def strip(t):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t or ""))).strip()


def se_time(t):
    return t.astimezone(SE).strftime("%Y-%m-%d %H:%M:%S")


def market_line(t=None):
    """Nasdaq Stockholm: vardagar 09:00–17:30 svensk tid (helgdagar beaktas inte)."""
    t = (t or now()).astimezone(SE)
    hm = t.hour * 60 + t.minute
    if t.weekday() < 5 and 9 * 60 <= hm < 17 * 60 + 30:
        return "Stockholmsbörsen är ÖPPEN – HNSA kan handlas nu."
    d = t
    if not (t.weekday() < 5 and hm < 9 * 60):
        d = t + dt.timedelta(days=1)
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
    day = "idag" if d.date() == t.date() else ["mån", "tis", "ons", "tors", "fre", "lör", "sön"][d.weekday()] + d.strftime(" %d/%m")
    return f"Stockholmsbörsen är STÄNGD – öppnar {day} 09:00. Första kurs sätts i öppningsauktionen."


def notify(title, body, priority=3, tags="", click=""):
    print(f"NOTIS [{priority}] {title}: {body[:200]}")
    if not NTFY_TOPIC:
        print("  (NTFY_TOPIC saknas – ingen notis skickad)")
        return True
    for a, b in (("Å", "A"), ("Ä", "A"), ("Ö", "O"), ("å", "a"), ("ä", "a"), ("ö", "o"), ("–", "-")):
        title = title.replace(a, b)
    h = {"Title": title.encode("ascii", "ignore").decode(), "Priority": str(priority)}
    if tags:
        h["Tags"] = tags
    if click:
        h["Click"] = click
    for _ in range(2):
        try:
            r = requests.post(f"https://ntfy.sh/{NTFY_TOPIC}", data=body.encode("utf-8"), headers=h, timeout=20)
            if r.status_code < 300:
                return True
            log_error(f"ntfy: HTTP {r.status_code}")
        except requests.RequestException as e:
            log_error(f"ntfy: {e}")
    return False


def classify(text):
    """Returnerar (etikett, prioritet, taggar, förklaring)."""
    if CRL.search(text):
        return "CRL / EJ GODKANT", 5, "rotating_light,red_circle", "Ser ut som ett NEJ eller komplett svarsbrev från FDA."
    if DELAY.search(text):
        return "FORSENING", 5, "rotating_light,yellow_circle", "Ser ut som att FDA-beskedet skjuts upp."
    if APPROVED.search(text) and not NOT_DECISION.search(text):
        return "GODKANT", 5, "rotating_light,green_circle", "Ser ut som ett FDA-GODKÄNNANDE."
    if MANUF.search(text):
        return "TILLVERKNING", 5, "rotating_light,factory", "Rör tillverkningen (Simtra/Halle, inspektion eller leverans)."
    if FDA_ISH.search(text):
        return "FDA-NYHET", 5, "rotating_light", "Nämner FDA men kunde inte klassas automatiskt – läs själv."
    if CAPITAL.search(text):
        return "KAPITAL", 5, "rotating_light,moneybag", "Rör finansiering (emission eller lån)."
    if ROUTINE.search(text):
        return "rutin", 2, "calendar", "Rutinmeddelande (deltagande/presentation)."
    return "PRESSMEDDELANDE", 4, "newspaper", "Nytt pressmeddelande, ej om FDA enligt rubriken."


def load():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"seen": {}, "init": False, "fails": {}, "alive": ""}


def save(st):
    # håll filen liten: nyhetsnycklar äldre än 14 dagar rensas, pressmeddelanden behålls
    cut = (now() - dt.timedelta(days=14)).isoformat()
    st["seen"] = {k: v for k, v in st["seen"].items() if not k.startswith("n:") or v >= cut}
    os.makedirs(DATA, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=0, sort_keys=True)
    os.replace(tmp, STATE)


def source_ok(st, name, ok, err=""):
    """En notis när en källa har fallerat 15 varv i rad, och en när den är tillbaka."""
    f = st.setdefault("fails", {})
    if ok:
        if f.get(name, 0) >= 15:
            notify("hansa-watch: kalla tillbaka", f"{name} svarar igen.", 2, "white_check_mark")
        f[name] = 0
        return
    f[name] = f.get(name, 0) + 1
    log_error(f"{name}: {err}")
    if f[name] == 15:
        notify("hansa-watch: kalla nere", f"{name} har inte svarat på 15 kontroller i rad ({err[:120]}). "
               "Övriga källor bevakas som vanligt.", 4, "warning")


def press(st, quiet):
    """Cision (en, sv) + egna pressidan. Returnerar antal nya."""
    new = 0
    for lang, url in CISION:
        try:
            feed = feedparser.parse(fetch(url).content)
            if not feed.entries:
                raise ValueError("tomt flöde")
            source_ok(st, f"Cision {lang}", True)
        except Exception as e:  # noqa: BLE001 – ett fel får inte stoppa övriga källor
            source_ok(st, f"Cision {lang}", False, str(e))
            continue
        for e in feed.entries:
            title = strip(e.get("title", ""))
            pub = dt.datetime(*e.published_parsed[:6], tzinfo=dt.timezone.utc) if e.get("published_parsed") else None
            k_time = "pr:" + (pub.isoformat() if pub else slug(title))
            k_slug = "slug:" + slug(title)
            if k_time in st["seen"] or (lang == "en" and k_slug in st["seen"]):
                st["seen"].setdefault(k_time, now().isoformat())
                st["seen"].setdefault(k_slug, now().isoformat())
                continue
            st["seen"][k_time] = st["seen"][k_slug] = now().isoformat()
            new += 1
            if quiet:
                continue
            text = title + " " + strip(e.get("summary", ""))[:1500]
            label, prio, tags, why = classify(text)
            body = (f"{title}\n\n{why}\n"
                    f"Publicerat: {se_time(pub) if pub else 'okänt'} (svensk tid)\n"
                    f"Upptäckt:   {se_time(now())}\n"
                    f"{market_line()}\n"
                    f"Källa: Hansas pressmeddelande via Cision ({lang}). Dagar till PDUFA: {(PDUFA - now().astimezone(SE).date()).days}")
            notify(f"HNSA {label}", body, prio, tags, e.get("link", ""))
    try:
        page = fetch(SITE).text
        links = SITE_LINK.findall(page)
        if not links:
            raise ValueError("inga länkar på pressidan")
        source_ok(st, "hansabiopharma.com", True)
        for path, s in links:
            k = "slug:" + s[:60]
            if k in st["seen"]:
                continue
            st["seen"][k] = now().isoformat()
            new += 1
            if quiet:
                continue
            title = s.replace("-", " ")
            label, prio, tags, why = classify(title)
            body = (f"{title}\n\n{why}\nUpptäckt: {se_time(now())} (svensk tid) på Hansas egen pressida, före Cision.\n"
                    f"{market_line()}")
            notify(f"HNSA {label}", body, prio, tags, "https://www.hansabiopharma.com" + path)
    except Exception as e:  # noqa: BLE001
        source_ok(st, "hansabiopharma.com", False, str(e))
    return new


def news(st, quiet):
    """Google Nyheter. Returnerar antal nya."""
    fresh = []
    for q, hl, gl, lang in NEWS_QUERIES:
        name = f"Google Nyheter {q.split('+when')[0]} {gl}"
        try:
            feed = feedparser.parse(fetch(GNEWS.format(q=q, hl=hl, gl=gl, lang=lang)).content)
            source_ok(st, name, True)
        except Exception as e:  # noqa: BLE001
            source_ok(st, name, False, str(e))
            continue
        for e in feed.entries:
            title = strip(e.get("title", ""))
            if not RELEVANT.search(title + " " + strip(e.get("summary", ""))):
                continue
            head = re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", title)  # ta bort " - Källa" sist i rubriken
            k = "n:" + slug(head, 70)
            if k in st["seen"]:
                continue
            st["seen"][k] = now().isoformat()
            pub = dt.datetime(*e.published_parsed[:6], tzinfo=dt.timezone.utc) if e.get("published_parsed") else None
            if quiet or not pub or now() - pub > dt.timedelta(hours=NEWS_MAX_AGE_H):
                continue
            src = strip(getattr(e.get("source", {}), "get", lambda *_: "")("title", "")) or "okänd källa"
            fresh.append((pub, title, src, e.get("link", ""), bool(HOT.search(title))))
    fresh.sort(key=lambda x: (not x[4], -x[0].timestamp()))
    for pub, title, src, link, hot in fresh[:NEWS_MAX_PER_PASS]:
        body = (f"{title}\n\nKälla: {src} (medier/analytiker – inte bolagets egen information)\n"
                f"Publicerat: {se_time(pub)} · Upptäckt: {se_time(now())} (svensk tid)\n{market_line()}")
        notify("HNSA nyhet" + (" (FDA/fabrik)" if hot else ""), body, 4 if hot else 3, "newspaper", link)
    rest = fresh[NEWS_MAX_PER_PASS:]
    if rest:
        notify(f"HNSA: {len(rest)} artiklar till", "\n".join(f"• {t} ({s})" for _, t, s, _, _ in rest[:12]), 3, "newspaper")
    return len(fresh)


def alive(st):
    """En tyst notis per dygn (efter 08:00 svensk tid) så att det syns att bevakningen lever."""
    t = now().astimezone(SE)
    if t.hour < 8 or st.get("alive") == t.date().isoformat():
        return False
    st["alive"] = t.date().isoformat()
    days = (PDUFA - t.date()).days
    when = f"{days} dagar kvar till PDUFA 19 dec (en lördag – besked kan komma tidigare)" if days >= 0 else "PDUFA-datumet har passerat"
    down = [k for k, v in st.get("fails", {}).items() if v >= 15]
    notify("hansa-watch lever", f"Bevakningen av Hansa Biopharma är igång. {when}."
           + (f"\nKällor nere: {', '.join(down)}" if down else ""), 2, "eyes")
    return True


def main():
    st = load()
    first = not st.get("init")
    changed = press(st, first) > 0
    if first or PASS % NEWS_EVERY == 1 or NEWS_EVERY == 1:
        changed = news(st, first) > 0 or changed
    if first:
        st["init"] = True
        st["alive"] = now().astimezone(SE).date().isoformat()
        notify("hansa-watch igang", "Bevakning av Hansa Biopharma startad: pressmeddelanden (Cision + egna sidan) varje minut, "
               "nyheter om Hansa/imlifidase/Simtra var femte minut. Notis med högsta prioritet vid FDA-besked, "
               "försening eller nyhet om tillverkningen.\n" + market_line(), 3, "eyes")
        changed = True
    changed = alive(st) or changed
    if changed or any(v in (1, 15) for v in st.get("fails", {}).values()):
        save(st)
    print(f"{now().isoformat(timespec='seconds')} varv {PASS}: {'nytt' if changed else 'inget nytt'}")


if __name__ == "__main__":
    main()
