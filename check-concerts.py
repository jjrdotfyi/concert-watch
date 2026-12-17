"""Weekly new-concert check for Indianapolis and the region around it.

Each run pulls every upcoming music event inside a radius of Indianapolis from
Ticketmaster and SeatGeek, merges shows listed on both, compares them to the
saved list in shows.json, and emails the shows that are new since last time.

What gets emailed (rules live in config.json and watchlist.txt):
  1. Artists you play: any show by an artist in watchlist.txt, anywhere in the radius.
  2. Indianapolis area: every new show within metro_miles of downtown.
  3. Regional: new shows farther out whose genre matches regional_genre_keywords.

Settings come from environment variables (GitHub Actions secrets):
  TICKETMASTER_KEY      Ticketmaster Discovery API consumer key
  SEATGEEK_CLIENT_ID    SeatGeek client ID
  SEATGEEK_SECRET       optional SeatGeek client secret
  SMTP_USER             Gmail address that sends the email
  SMTP_PASSWORD         Gmail app password (not your normal password)
  EMAIL_TO              address that receives the email (comma separated for several)
  SMTP_HOST             optional, default smtp.gmail.com
  ALWAYS_EMAIL          optional, "true" sends an email even when nothing is new

Run with --sample to email every current match (capped per section) without
changing shows.json. Useful for previewing rules.
"""

import html as htmllib
import json
import math
import os
import re
import smtplib
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import requests

HERE = Path(__file__).parent
CONFIG_FILE = HERE / "config.json"
WATCH_FILE = HERE / "watchlist.txt"
STATE_FILE = HERE / "shows.json"
WINDOW_DAYS = 14
class MissingKey(Exception):
    """A source has no API key yet. It is skipped quietly, not reported as a failure."""


session = requests.Session()
session.headers.update({"User-Agent": "concert-watch/1.0 (personal weekly email)"})


# ---------------------------------------------------------------- helpers

def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def norm(text):
    """Lower case, no accents, & as and, letters and digits only."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("&", " and ").replace("+", " and ").replace("$", "s")
    text = re.sub(r"^the\s+", "", re.sub(r"[^a-z0-9]+", " ", text).strip())
    return text


def miles(lat1, lon1, lat2, lon2):
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def geohash(lat, lon, precision=9):
    chars = "0123456789bcdefghjkmnpqrstuvwxyz"
    lat_r, lon_r = [-90.0, 90.0], [-180.0, 180.0]
    out, bit, ch, even = [], 0, 0, True
    while len(out) < precision:
        rng, val = (lon_r, lon) if even else (lat_r, lat)
        mid = (rng[0] + rng[1]) / 2
        if val >= mid:
            ch |= 1 << (4 - bit)
            rng[0] = mid
        else:
            rng[1] = mid
        even = not even
        bit += 1
        if bit == 5:
            out.append(chars[ch])
            bit, ch = 0, 0
    return "".join(out)


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def get_json(url, params):
    resp = None
    for attempt in range(4):
        try:
            resp = session.get(url, params=params, timeout=60)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (401, 403):
                raise RuntimeError(f"access refused ({resp.status_code}), check the API key")
            if resp.status_code == 429:
                time.sleep(10 * (attempt + 1))
                continue
        except requests.RequestException as exc:
            print(f"  {url} attempt {attempt + 1} failed: {exc}")
        time.sleep(3 * (attempt + 1))
    code = resp.status_code if resp is not None else "no response"
    raise RuntimeError(f"could not load {url} ({code})")


def windows(months_ahead):
    start = date.today()
    end = start + timedelta(days=int(months_ahead * 30.5))
    while start < end:
        stop = min(start + timedelta(days=WINDOW_DAYS), end)
        yield start, stop
        start = stop


# ---------------------------------------------------------------- Ticketmaster

def tm_genres(classifications):
    out = []
    for c in classifications or []:
        for part in ("genre", "subGenre"):
            name = (c.get(part) or {}).get("name", "")
            if name and name.lower() not in ("undefined", "other") and name not in out:
                out.append(name)
    return out


def tm_parse(ev):
    venues = ev.get("_embedded", {}).get("venues") or [{}]
    v = venues[0]
    loc = v.get("location") or {}
    attractions = ev.get("_embedded", {}).get("attractions") or []
    genres = tm_genres(ev.get("classifications"))
    for a in attractions:
        for g in tm_genres(a.get("classifications")):
            if g not in genres:
                genres.append(g)
    start = ev.get("dates", {}).get("start", {})
    prices = [p.get("min") for p in ev.get("priceRanges") or [] if p.get("min") is not None]
    onsale = ev.get("sales", {}).get("public", {}).get("startDateTime", "")
    return {
        "source": "ticketmaster",
        "id": "tm:" + ev["id"],
        "title": clean(ev.get("name")),
        "artists": [clean(a.get("name")) for a in attractions if a.get("name")],
        "date": start.get("localDate", ""),
        "time": (start.get("localTime") or "")[:5],
        "venue": clean(v.get("name")),
        "city": clean((v.get("city") or {}).get("name")),
        "state": (v.get("state") or {}).get("stateCode", ""),
        "lat": num(loc.get("latitude")),
        "lon": num(loc.get("longitude")),
        "url": ev.get("url", ""),
        "genres": genres,
        "price": min(prices) if prices else None,
        "onsale": onsale,
        "status": ev.get("dates", {}).get("status", {}).get("code", ""),
    }


def tm_window(key, cfg, start, stop, found, depth=0):
    home = cfg["home"]
    params = {
        "apikey": key, "classificationName": "music",
        "geoPoint": geohash(home["lat"], home["lon"]), "radius": cfg["max_miles"], "unit": "miles",
        "startDateTime": f"{start.isoformat()}T00:00:00Z", "endDateTime": f"{stop.isoformat()}T00:00:00Z",
        "size": 200, "sort": "date,asc", "locale": "*",
    }
    for page in range(5):  # Ticketmaster serves at most the first 1,000 results of a search
        data = get_json("https://app.ticketmaster.com/discovery/v2/events.json", {**params, "page": page})
        time.sleep(0.25)
        total = data.get("page", {}).get("totalElements", 0)
        if page == 0 and total > 1000 and (stop - start).days > 1 and depth < 6:
            mid = start + (stop - start) / 2
            tm_window(key, cfg, start, mid, found, depth + 1)
            tm_window(key, cfg, mid, stop, found, depth + 1)
            return
        events = data.get("_embedded", {}).get("events", [])
        for ev in events:
            try:
                found[ev["id"]] = tm_parse(ev)
            except Exception as exc:
                print(f"  skipped a Ticketmaster event: {exc}")
        if page + 1 >= data.get("page", {}).get("totalPages", 0):
            break


def fetch_ticketmaster(cfg):
    key = os.environ.get("TICKETMASTER_KEY")
    if not key:
        raise MissingKey("no TICKETMASTER_KEY secret yet, skipped")
    found = {}
    for start, stop in windows(cfg["months_ahead"]):
        tm_window(key, cfg, start, stop, found)
    return list(found.values())


# ---------------------------------------------------------------- SeatGeek

def sg_parse(ev):
    v = ev.get("venue") or {}
    loc = v.get("location") or {}
    performers = sorted(ev.get("performers") or [], key=lambda p: not p.get("primary"))
    genres = []
    for p in performers:
        for g in p.get("genres") or []:
            name = g.get("name") or g.get("slug") or ""
            if name and name not in genres:
                genres.append(name)
    stamp = ev.get("datetime_local") or ""
    return {
        "source": "seatgeek",
        "id": f"sg:{ev['id']}",
        "title": clean(ev.get("short_title") or ev.get("title")),
        "artists": [clean(p.get("name")) for p in performers if p.get("name")],
        "date": stamp[:10],
        "time": "" if ev.get("time_tbd") else stamp[11:16],
        "venue": clean(v.get("name")),
        "city": clean(v.get("city")),
        "state": v.get("state") or "",
        "lat": num(loc.get("lat")),
        "lon": num(loc.get("lon")),
        "url": ev.get("url", ""),
        "genres": genres,
        "price": (ev.get("stats") or {}).get("lowest_price"),
        "onsale": "",
        "status": ev.get("status") or "",
    }


def fetch_seatgeek(cfg):
    cid = os.environ.get("SEATGEEK_CLIENT_ID")
    if not cid:
        raise MissingKey("no SEATGEEK_CLIENT_ID secret yet, skipped")
    home = cfg["home"]
    found = {}
    for start, stop in windows(cfg["months_ahead"]):
        params = {
            "client_id": cid, "lat": home["lat"], "lon": home["lon"], "range": f"{cfg['max_miles']}mi",
            "taxonomies.name": "concert", "per_page": 500, "sort": "datetime_local.asc",
            "datetime_local.gte": f"{start.isoformat()}T00:00:00",
            "datetime_local.lt": f"{stop.isoformat()}T00:00:00",
        }
        if os.environ.get("SEATGEEK_SECRET"):
            params["client_secret"] = os.environ["SEATGEEK_SECRET"]
        for page in range(1, 21):
            data = get_json("https://api.seatgeek.com/2/events", {**params, "page": page})
            time.sleep(0.5)
            events = data.get("events") or []
            for ev in events:
                try:
                    found[ev["id"]] = sg_parse(ev)
                except Exception as exc:
                    print(f"  skipped a SeatGeek event: {exc}")
            if len(events) < params["per_page"]:
                break
    return list(found.values())


# ---------------------------------------------------------------- Songkick (public city pages)

SK_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
LD_JSON = re.compile(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I)


def sk_events_in(page_html):
    """Every schema.org MusicEvent (or festival) in a Songkick page's embedded JSON-LD."""
    found = []
    for block in LD_JSON.findall(page_html):
        try:
            data = json.loads(htmllib.unescape(block.strip()))
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        for item in stack:
            if not isinstance(item, dict):
                continue
            if "@graph" in item:
                stack.extend(item["@graph"])
                continue
            kind = item.get("@type", "")
            kind = " ".join(kind) if isinstance(kind, list) else kind
            if "MusicEvent" in kind or "Festival" in kind:
                found.append(item)
    return found


def sk_parse(ev):
    loc = ev.get("location") or {}
    if isinstance(loc, list):
        loc = loc[0] if loc else {}
    addr = loc.get("address") or {}
    if isinstance(addr, str):
        addr = {"addressLocality": addr}
    geo = loc.get("geo") or {}
    performers = ev.get("performer") or []
    if isinstance(performers, dict):
        performers = [performers]
    names, genres = [], []
    for p in performers:
        if p.get("name") and p["name"] not in names:
            names.append(clean(p["name"]))
        g = p.get("genre") or []
        for name in ([g] if isinstance(g, str) else g):
            name = name.replace("_", " ").replace(" and ", " & ")
            if name and name not in genres:
                genres.append(name)
    url = (ev.get("url") or "").split("?")[0]
    m = re.search(r"/(?:concerts|id)/(\d+)", url)
    start = ev.get("startDate") or ""
    status = str(ev.get("eventStatus") or "").rsplit("/", 1)[-1]
    title = " + ".join(names[:3]) if names else clean(ev.get("name"))
    return {
        "source": "songkick",
        "id": "sk:" + (m.group(1) if m else url),
        "title": title,
        "artists": names,
        "date": start[:10],
        "time": start[11:16] if len(start) > 10 else "",
        "venue": clean(loc.get("name")),
        "city": clean(addr.get("addressLocality")),
        "state": addr.get("addressRegion") or "",
        "lat": num(geo.get("latitude")),
        "lon": num(geo.get("longitude")),
        "url": url,
        "genres": genres,
        "price": None,
        "onsale": "",
        "status": "cancelled" if "Cancel" in status else ("postponed" if "Postpon" in status else ""),
    }


def fetch_songkick(cfg):
    metros = cfg.get("songkick_metros") or []
    if not metros:
        raise MissingKey("no songkick_metros in config.json, skipped")
    last_day = (date.today() + timedelta(days=int(cfg["months_ahead"] * 30.5))).isoformat()
    found, empty = {}, []
    for slug in metros:
        before = len(found)
        for page in range(1, 120):
            url = f"https://www.songkick.com/en/metro-areas/{slug}"
            resp = None
            for attempt in range(3):
                try:
                    resp = session.get(url, params={"page": page}, headers=SK_HEADERS, timeout=60)
                    if resp.status_code in (200, 404):
                        break
                except requests.RequestException as exc:
                    print(f"  {slug} page {page} attempt {attempt + 1} failed: {exc}")
                time.sleep(5 * (attempt + 1))
            if resp is None or resp.status_code != 200:
                code = resp.status_code if resp is not None else "no response"
                if page == 1:
                    raise RuntimeError(f"Songkick refused {slug} ({code})")
                break
            events = sk_events_in(resp.text)
            if page == 1 and not events:
                DEBUG = HERE / "debug"
                DEBUG.mkdir(exist_ok=True)
                (DEBUG / f"songkick-{slug}.html").write_text(resp.text[:600000], encoding="utf-8")
            new = 0
            for ev in events:
                try:
                    show = sk_parse(ev)
                except Exception as exc:
                    print(f"  skipped a Songkick event: {exc}")
                    continue
                if not show["date"] or show["date"] > last_day:
                    continue
                if show["id"] not in found:
                    found[show["id"]] = show
                    new += 1
            if not new:  # past the last page, or the rest is beyond months_ahead
                break
            time.sleep(1.5)
        got = len(found) - before
        print(f"  songkick {slug}: {got}")
        if not got:
            empty.append(slug)
    if empty and len(empty) == len(metros):
        raise RuntimeError("no events read from any Songkick city page; the page layout may have changed")
    for slug in empty:
        skipped.append(f"Songkick: no events read for {slug}. That city page may have changed.")
    return list(found.values())


SOURCES = {
    "ticketmaster": {"label": "Ticketmaster", "fetch": fetch_ticketmaster},
    "seatgeek": {"label": "SeatGeek", "fetch": fetch_seatgeek},
    "songkick": {"label": "Songkick", "fetch": fetch_songkick},
}


# ---------------------------------------------------------------- merging and rules

def headliner(show):
    if show["artists"]:
        return show["artists"][0]
    return re.split(r"\s+(?:-|–|—|:|with|w/|\+|feat\.?|ft\.?)\s+|:\s", show["title"], maxsplit=1, flags=re.I)[0]


def show_key(show):
    return f"{show['date']}|{norm(headliner(show))}|{norm(show['city'])}"


def merge(lists):
    shows = {}
    for show in [s for lst in lists for s in lst]:
        if not show["date"]:
            continue
        key = show_key(show)
        if key not in shows:
            shows[key] = {**show, "ids": [show["id"]], "sources": [show["source"]], "key": key}
            continue
        m = shows[key]
        m["ids"].append(show["id"])
        if show["source"] not in m["sources"]:
            m["sources"].append(show["source"])
        for g in show["genres"]:
            if g not in m["genres"]:
                m["genres"].append(g)
        for a in show["artists"]:
            if a not in m["artists"]:
                m["artists"].append(a)
        prices = [p for p in (m["price"], show["price"]) if p is not None]
        m["price"] = min(prices) if prices else None
        for field in ("onsale", "time", "lat", "lon", "url"):
            if not m.get(field) and show.get(field):
                m[field] = show[field]
    return shows


def load_watchlist():
    acts = []
    if not WATCH_FILE.exists():
        return acts
    for line in WATCH_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        names = [n.strip() for n in line.split("|") if n.strip()]
        acts.append((names[0], {norm(n) for n in names if norm(n)}))
    return acts


def watch_match(show, acts):
    names = {norm(a) for a in show["artists"]}
    # the act named before any ":", " - ", " with ", "w/" in the title, e.g. "Wednesday: The Bleeds Tour"
    title_act = norm(re.split(r"\s+(?:-|–|—|with|w/|\+|and friends|feat\.?|ft\.?)\s+|:|,|\(|\|",
                              show["title"], maxsplit=1, flags=re.I)[0])
    for display, aliases in acts:
        if names & aliases or title_act in aliases:
            return display
    return None


def genre_text(show):
    return " ".join(show["genres"]).lower()


def classify(show, cfg, acts):
    """Return (section, reason) or None if the show should not be emailed."""
    status = str(show.get("status", "")).lower()
    if "cancel" in status or "postpon" in status:
        return None
    text = norm(show["title"])
    if any(norm(k) and norm(k) in text for k in cfg["skip_title_keywords"]):
        return None
    home = cfg["home"]
    dist = None
    if show.get("lat") is not None and show.get("lon") is not None:
        dist = miles(home["lat"], home["lon"], show["lat"], show["lon"])
        if dist > cfg["max_miles"] + 5:
            return None
    show["miles"] = round(dist) if dist is not None else None
    hit = watch_match(show, acts)
    if hit:
        return "watch", hit
    if dist is not None and dist <= cfg["metro_miles"]:
        return "metro", ""
    if dist is None and show["city"].lower() in ("indianapolis", "carmel", "noblesville", "fishers", "zionsville"):
        return "metro", ""
    gtext = genre_text(show)
    if not gtext:
        return ("regional", "") if cfg.get("regional_include_untagged") else None
    for kw in cfg["regional_genre_keywords"]:
        if re.search(r"(?<![a-z])" + re.escape(kw.lower()) + r"(?![a-z])", gtext):
            return "regional", kw
    return None


def hub_for(show, cfg):
    if show.get("lat") is None:
        return f"{show['city']}, {show['state']}".strip(", ")
    best = None
    for h in cfg["hubs"]:
        d = miles(h["lat"], h["lon"], show["lat"], show["lon"])
        if d <= cfg["hub_miles"] and (best is None or d < best[0]):
            best = (d, h["name"])
    return best[1] if best else "Other cities"


# ---------------------------------------------------------------- saved list

def load_state():
    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text())
        state.setdefault("sources", {})
        state.setdefault("shows", {})
        return state
    return {"sources": {}, "shows": {}}


def save_state(state):
    today = date.today().isoformat()
    state["shows"] = {k: v for k, v in sorted(state["shows"].items()) if v.get("date", today) >= today}
    state["last_checked"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state["show_count"] = len(state["shows"])
    STATE_FILE.write_text(json.dumps(state, indent=0, ensure_ascii=False, sort_keys=True) + "\n")


# ---------------------------------------------------------------- email

def fmt_date(d):
    try:
        return datetime.strptime(d, "%Y-%m-%d").strftime("%a %b %-d")
    except ValueError:
        return d


def fmt_time(t):
    try:
        return datetime.strptime(t, "%H:%M").strftime("%-I:%M %p").lower().replace(":00", "")
    except ValueError:
        return ""


def fmt_onsale(stamp):
    """Ticketmaster public on-sale time, shown only when it is still in the future."""
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if when <= datetime.now(timezone.utc):
        return ""
    local = when - timedelta(hours=5)  # Eastern standard time; close enough for a heads-up
    clock = local.strftime("%-I:%M %p").replace(":00 ", " ").lower()
    return f"On sale {local.strftime('%a %b %-d')}, {clock}"


def row_html(s, show_genre):
    e = htmllib.escape
    facts = [e(s["venue"]), e(", ".join(x for x in (s["city"], s["state"]) if x))]
    if s.get("miles") is not None and s["miles"] > 5:
        facts.append(f"{s['miles']} mi")
    if show_genre and s["genres"]:
        facts.append(e(" / ".join(s["genres"][:2])))
    if s.get("price"):
        facts.append(f"from ${s['price']:,.0f}")
    onsale = fmt_onsale(s.get("onsale", ""))
    badge = ""
    if onsale:
        badge = (f"<span style='background:#FBAE40;color:#16202B;font-size:11px;font-weight:bold;"
                 f"padding:1px 6px;border-radius:3px;margin-left:6px'>{e(onsale)}</span>")
    extra = ""
    if s["artists"][1:]:
        extra = f"<div style='font-size:12px;color:#5A6472'>with {e(', '.join(s['artists'][1:4]))}</div>"
    when = fmt_date(s["date"]) + (f"<br><span style='color:#5A6472'>{fmt_time(s['time'])}</span>" if fmt_time(s["time"]) else "")
    return ("<tr>"
            f"<td style='width:84px;vertical-align:top;padding:6px 8px 6px 0;font-size:13px;font-weight:bold;color:#07214E'>{when}</td>"
            "<td style='vertical-align:top;padding:6px 0;border-bottom:1px solid #E1E2E9'>"
            f"<a href='{e(s['url'])}' style='color:#325EAE;font-weight:bold;font-size:14px;text-decoration:none'>{e(s['title'])}</a>{badge}"
            f"{extra}<div style='font-size:13px;color:#16202B;margin-top:2px'>{' &nbsp;·&nbsp; '.join(f for f in facts if f)}</div>"
            "</td></tr>")


def row_text(s):
    bits = [fmt_date(s["date"]), s["title"], s["venue"], ", ".join(x for x in (s["city"], s["state"]) if x)]
    if s.get("miles") is not None and s["miles"] > 5:
        bits.append(f"{s['miles']} mi")
    onsale = fmt_onsale(s.get("onsale", ""))
    if onsale:
        bits.append(onsale)
    return "- " + " | ".join(b for b in bits if b) + f"\n  {s['url']}"


def render(groups, notes, intro):
    """groups: list of (heading, subheading, shows, show_genre)."""
    e = htmllib.escape
    font = "font-family:Aptos,'Segoe UI',Arial,sans-serif;color:#16202B"
    parts = [f"<div style=\"{font};max-width:680px\">", f"<p style='margin:0 0 4px;font-size:15px'>{intro}</p>"]
    text = [re.sub(r"<[^>]+>", "", intro)]
    for heading, sub, shows, show_genre in groups:
        if heading:
            parts.append(f"<h3 style='color:#07214E;font-size:17px;margin:24px 0 4px;border-bottom:2px solid #07214E;"
                         f"padding-bottom:4px'>{e(heading)}</h3>")
            text.append(f"\n== {heading}")
        if sub:
            parts.append(f"<div style='font-size:14px;font-weight:bold;color:#108FC2;margin:14px 0 2px'>"
                         f"{e(sub)} ({len(shows)})</div>")
            text.append(f"\n{sub} ({len(shows)})")
        parts.append("<table role='presentation' cellpadding='0' cellspacing='0' style='width:100%'>")
        for s in sorted(shows, key=lambda x: (x["date"], x.get("time") or "")):
            parts.append(row_html(s, show_genre))
            text.append(row_text(s))
        parts.append("</table>")
    if notes:
        parts.append("<p style='color:#5A6472;font-size:12px;margin-top:24px;border-top:1px solid #E1E2E9;"
                     "padding-top:8px'>" + "<br>".join(e(n) for n in notes) + "</p>")
        text.append("\n" + "\n".join(notes))
    parts.append("</div>")
    return "".join(parts), "\n".join(text) + "\n"


def build_groups(picked, cfg, cap=None):
    def trim(lst):
        lst = sorted(lst, key=lambda x: (x["date"], x.get("time") or ""))
        return lst[:cap] if cap else lst
    groups = []
    watch = [s for s in picked if s["section"] == "watch"]
    metro = [s for s in picked if s["section"] == "metro"]
    regional = [s for s in picked if s["section"] == "regional"]
    if watch:
        groups.append(("Artists you play", "Anywhere in the radius", trim(watch), False))
    if metro:
        groups.append(("Indianapolis area", f"Within {cfg['metro_miles']} miles", trim(metro), True))
    if regional:
        by_hub = {}
        for s in regional:
            by_hub.setdefault(hub_for(s, cfg), []).append(s)
        home = cfg["home"]
        order = {h["name"]: miles(home["lat"], home["lon"], h["lat"], h["lon"]) for h in cfg["hubs"]}
        first = True
        for hub in sorted(by_hub, key=lambda h: order.get(h, 999)):
            groups.append(("Regional, matching your genres" if first else "", hub, trim(by_hub[hub]), True))
            first = False
    return groups


def send_email(subject, html, text):
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")
    to = os.environ.get("EMAIL_TO") or user
    if not (user and password):
        print(f"Email settings missing, printing instead:\n{subject}\n{text}")
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.attach(MIMEText(text, "plain"))
    msg.attach(MIMEText(html, "html"))
    with smtplib.SMTP_SSL(os.environ.get("SMTP_HOST", "smtp.gmail.com"), 465, timeout=60) as s:
        s.login(user, password)
        s.sendmail(user, [a.strip() for a in to.split(",")], msg.as_string())
    print(f"Email sent to {to}")


# ---------------------------------------------------------------- main

skipped = []


def collect(state, problems):
    """Fetch every source. Returns (lists, sources that ran fine)."""
    lists, ok = [], []
    for name, src in SOURCES.items():
        label = src["label"]
        try:
            shows = src["fetch"](CFG)
        except MissingKey as exc:
            skipped.append(f"{label}: {exc}.")
            continue
        except Exception as exc:
            problems.append(f"{label}: check failed ({exc}).")
            continue
        last = state["sources"].get(name, {}).get("count", 0)
        if not shows or (last and len(shows) < 0.5 * last):
            problems.append(f"{label}: found {len(shows)} shows vs {last} last time. "
                            "It may have blocked the check or changed its format. Skipped this week.")
            continue
        print(f"  {label}: {len(shows)} events")
        lists.append(shows)
        ok.append(name)
    return lists, ok


def venue_summary(shows):
    counts = {}
    for s in shows:
        if s["section_hint"] == "metro":
            counts[s["venue"]] = counts.get(s["venue"], 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])
    return "Indy-area venues in the data: " + ", ".join(f"{v} ({n})" for v, n in top[:60]) + "." if top else ""


def main():
    sample = "--sample" in sys.argv
    today = date.today().isoformat()
    state = load_state()
    acts = load_watchlist()
    problems, notes = [], []

    lists, ok = collect(state, problems)
    shows = merge(lists)
    established = {n for n in ok if n in state["sources"]}
    seen_ids = {i for v in state["shows"].values() for i in v.get("ids", [])}

    picked = []
    for key, s in shows.items():
        result = classify(s, CFG, acts)
        s["section_hint"] = "metro" if s.get("miles") is not None and s["miles"] <= CFG["metro_miles"] else ""
        is_new = key not in state["shows"] and not (set(s["ids"]) & seen_ids)
        from_known_source = bool(set(s["sources"]) & established)
        if result and (sample or (is_new and from_known_source)):
            s["section"], s["reason"] = result
            picked.append(s)

    for name in ok:
        count = sum(1 for lst in lists for x in lst if x["source"] == name)
        info = state["sources"].setdefault(name, {"first_run": today})
        info.update({"last_ok": today, "count": count})
        if name not in established:
            notes.append(f"Started tracking {SOURCES[name]['label']}: {count} upcoming events saved. "
                         "Alerts for its shows start next week.")

    if not sample:
        for key, s in shows.items():
            entry = state["shows"].setdefault(key, {"first_seen": today, "date": s["date"],
                                                    "title": s["title"], "ids": []})
            entry["ids"] = sorted(set(entry["ids"]) | set(s["ids"]))
        save_state(state)

    notes.extend(skipped)
    counts = {sec: sum(1 for s in picked if s["section"] == sec) for sec in ("watch", "metro", "regional")}
    total = len(picked)
    for name in ok:
        notes.append(f"{SOURCES[name]['label']}: {state['sources'][name]['count']} upcoming music events checked.")
    notes.append(f"{len(shows)} distinct shows after merging sources. Radius {CFG['max_miles']} miles "
                 f"(straight line) from {CFG['home']['name']}.")
    if sample or any(n.startswith("Started tracking") for n in notes):
        vs = venue_summary(list(shows.values()))
        if vs:
            notes.append(vs)

    cap = 40 if sample else None
    groups = build_groups(picked, CFG, cap)
    if sample:
        intro = (f"<b>Sample.</b> Every show that matches your rules right now: {counts['watch']} by artists you play, "
                 f"{counts['metro']} in the Indy area, {counts['regional']} regional. Each list shows the first 40 by date.")
        subject = "Concert watch: sample of current matches"
    else:
        intro = (f"<b>{total} new show{'s' if total != 1 else ''}</b> announced since last week: "
                 f"{counts['watch']} by artists you play, {counts['metro']} in the Indy area, "
                 f"{counts['regional']} regional.")
        if total:
            subject = (f"Concert watch: {total} new show{'s' if total != 1 else ''}"
                       + (f", {counts['watch']} by artists you play" if counts["watch"] else ""))
        elif problems:
            subject = "Concert watch: check needs attention"
        elif notes and notes[0].startswith("Started tracking"):
            subject = "Concert watch: baseline saved"
            intro = "<b>Baseline saved.</b> Every show on sale today is now on file. Next week's email lists only new announcements."
        else:
            subject = "Concert watch: nothing new this week"

    wants = sample or total or problems or subject.endswith("baseline saved") or \
        os.environ.get("ALWAYS_EMAIL", "").lower() == "true"
    if wants:
        html, text = render(groups, problems + notes, intro)
        (HERE / "last-email.html").write_text(html, encoding="utf-8")
        send_email(subject, html, text)

    if not ok:
        if skipped and not problems:
            print("No source has an API key yet: " + " ".join(skipped))
            return
        sys.exit(1)


CFG = json.loads(CONFIG_FILE.read_text())

if __name__ == "__main__":
    main()
