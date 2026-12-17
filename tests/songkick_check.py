"""Offline test of the Songkick reader with a fake city page shaped like Songkick's embedded JSON-LD."""
import importlib.util
import json
import shutil
import tempfile
from datetime import date, timedelta
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
work = Path(tempfile.mkdtemp())
for f in ("check-concerts.py", "config.json", "watchlist.txt"):
    shutil.copy(SRC / f, work / f)
spec = importlib.util.spec_from_file_location("cc", work / "check-concerts.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

d = lambda n: (date.today() + timedelta(days=n)).isoformat()


def ev(eid, names, day, venue, city, region, lat, lon, genres=("indie_alternative",), status="EventScheduled"):
    return {"@context": "http://schema.org", "@type": "MusicEvent", "name": f"{names[0]} @ {venue}",
            "url": f"https://www.songkick.com/concerts/{eid}-x?utm_medium=organic&utm_source=microformat",
            "startDate": d(day) + "T20:00:00", "eventStatus": f"https://schema.org/{status}",
            "location": {"@type": "Place", "name": venue,
                         "address": {"@type": "PostalAddress", "addressLocality": city, "addressRegion": region,
                                     "addressCountry": "US"},
                         "geo": {"@type": "GeoCoordinates", "latitude": lat, "longitude": lon}},
            "performer": [{"@type": "MusicGroup", "name": n, "genre": list(genres)} for n in names]}


def page(events):
    blocks = "".join(f'<li><div class="microformat"><script type="application/ld+json">{json.dumps([e])}</script></div></li>'
                     for e in events)
    return f"<html><body><ul>{blocks}</ul></body></html>"


PAGES = {
    "25521-us-indianapolis": [[ev(1, ["Florry"], 5, "State Street Pub", "Indianapolis", "IN", 39.77, -86.13),
                               ev(2, ["Healer Showcase", "Local Band"], 9, "Healer", "Indianapolis", "IN", 39.75, -86.14,
                                  genres=())],
                              [ev(3, ["Wednesday", "Truth Club"], 40, "Metro", "Chicago", "IL", 41.95, -87.66)]],
    "9426-us-chicago": [[ev(3, ["Wednesday", "Truth Club"], 40, "Metro", "Chicago", "IL", 41.95, -87.66),
                         ev(4, ["Some Rapper"], 12, "Thalia Hall", "Chicago", "IL", 41.86, -87.66, genres=("hip_hop",)),
                         ev(5, ["Country Guy"], 13, "Joe's", "Chicago", "IL", 41.91, -87.65, genres=("country",)),
                         ev(6, ["Gone Band"], 14, "Metro", "Chicago", "IL", 41.95, -87.66, status="EventCancelled")]],
}


class Resp:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


class FakeSession:
    calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        slug = url.rsplit("/", 1)[-1]
        n = (params or {}).get("page", 1)
        self.calls.append((slug, n))
        pages = PAGES.get(slug, [])
        return Resp(200, page(pages[n - 1]) if n <= len(pages) else page([]))


cc.session = FakeSession()
cc.time.sleep = lambda s: None
cc.CFG["songkick_metros"] = ["25521-us-indianapolis", "9426-us-chicago"]
shows = cc.fetch_songkick(cc.CFG)
print("parsed", len(shows), "events; page requests:", FakeSession.calls)
for s in shows:
    print(" ", s["id"], s["date"], s["title"], "|", s["venue"], s["city"], s["state"], s["genres"], s["status"])

merged = cc.merge([shows])
acts = cc.load_watchlist()
for key, s in merged.items():
    print("  ->", s["title"], cc.classify(s, cc.CFG, acts))
