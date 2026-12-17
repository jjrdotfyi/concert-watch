"""Offline test: fake Ticketmaster and SeatGeek responses, two runs, check what gets emailed."""
import importlib.util
import json
import os
import shutil
import sys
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
V = {  # name, city, state, lat, lon
    "vogue": ("The Vogue", "Indianapolis", "IN", 39.8686, -86.1424),
    "ruoff": ("Ruoff Music Center", "Noblesville", "IN", 39.9800, -86.0270),
    "metro": ("Metro", "Chicago", "IL", 41.9497, -87.6588),
    "majestic": ("Majestic Theatre", "Detroit", "MI", 42.3500, -83.0600),
    "bogarts": ("Bogart's", "Cincinnati", "OH", 39.1290, -84.5100),
    "pineknob": ("Pine Knob Music Theatre", "Clarkston", "MI", 42.7458, -83.3780),
    "nash": ("Ryman Auditorium", "Nashville", "TN", 36.1612, -86.7785),
    "minneapolis": ("First Avenue", "Minneapolis", "MN", 44.9781, -93.2760),
}


def tm(eid, name, artists, day, venue, genre=("Rock", "Alternative Rock"), onsale_days=-3, status="onsale"):
    n, c, s, la, lo = V[venue]
    onsale = (date.today() + timedelta(days=onsale_days)).isoformat() + "T15:00:00Z"
    return cc.tm_parse({
        "id": eid, "name": name, "url": f"https://tm.example/{eid}",
        "dates": {"start": {"localDate": d(day), "localTime": "20:00:00"}, "status": {"code": status}},
        "classifications": [{"segment": {"name": "Music"}, "genre": {"name": genre[0]}, "subGenre": {"name": genre[1]}}],
        "priceRanges": [{"min": 35.5}], "sales": {"public": {"startDateTime": onsale}},
        "_embedded": {"venues": [{"name": n, "city": {"name": c}, "state": {"stateCode": s},
                                  "location": {"latitude": str(la), "longitude": str(lo)}}],
                      "attractions": [{"name": a} for a in artists]}})


def sg(eid, title, performers, day, venue, genres=("indie",)):
    n, c, s, la, lo = V[venue]
    return cc.sg_parse({
        "id": eid, "short_title": title, "url": f"https://sg.example/{eid}", "datetime_local": d(day) + "T19:30:00",
        "venue": {"name": n + " - Main Room", "city": c, "state": s, "location": {"lat": la, "lon": lo}},
        "performers": [{"name": p, "primary": i == 0, "genres": [{"name": g, "slug": g} for g in genres]}
                       for i, p in enumerate(performers)],
        "stats": {"lowest_price": 42}})


week1_tm = [
    tm("A1", "Wednesday", ["Wednesday", "Truth Club"], 40, "metro"),
    tm("A2", "Some Country Act", ["Some Country Act"], 30, "ruoff", genre=("Country", "Country")),
    tm("A3", "Parking: Some Country Act", [], 30, "ruoff"),
]
week1_sg = [sg(101, "Wednesday", ["Wednesday"], 40, "metro")]

week2_tm = week1_tm + [
    tm("B1", "Danny Brown: Stardust Tour", ["Danny Brown"], 60, "majestic", genre=("Hip-Hop/Rap", "Hip-Hop/Rap"), onsale_days=2),
    tm("B2", "Jazz Trio Night", ["Jazz Trio"], 20, "vogue", genre=("Jazz", "Jazz")),
    tm("B3", "Random Indie Band", ["Random Indie Band"], 25, "bogarts", genre=("Rock", "Indie Rock")),
    tm("B4", "Big Country Star", ["Big Country Star"], 26, "bogarts", genre=("Country", "Country")),
    tm("B5", "Pine Knob Rap Show", ["Some Rapper"], 70, "pineknob", genre=("Hip-Hop/Rap", "Hip-Hop/Rap")),
    tm("B6", "Cancelled Band", ["Cancelled Band"], 33, "vogue", status="cancelled"),
    tm("B7", "Ryman R&B", ["Soul Singer"], 50, "nash", genre=("R&B", "Soul")),
    tm("B8", "Too Far Band", ["Too Far Band"], 50, "minneapolis", genre=("Rock", "Indie Rock")),
    tm("C1", "Viagra Boys - Live at Metro", [], 45, "metro", genre=("Undefined", "Undefined")),
    tm("B9", "Holidays in United States", ["Holidays in United States"], 80, "minneapolis"),
]
week2_sg = week1_sg + [
    sg(102, "Danny Brown", ["Danny Brown", "Bruiser Wolf"], 60, "majestic", genres=("hip-hop",)),
    sg(103, "Venus Envy", ["Venus Envy"], 22, "metro", genres=("pop",)),
    sg(104, "Local Punks", ["Local Punks"], 15, "vogue", genres=("punk",)),
    sg(105, "Untagged Act", ["Untagged Act"], 16, "metro", genres=()),
]

os.environ.pop("SMTP_USER", None)
cc.SOURCES.pop("songkick")  # covered by tests/songkick_check.py
for wk, (t, s) in enumerate([(week1_tm, week1_sg), (week2_tm, week2_sg)], 1):
    cc.SOURCES["ticketmaster"]["fetch"] = lambda cfg, t=t: t
    cc.SOURCES["seatgeek"]["fetch"] = lambda cfg, s=s: s
    print(f"\n######## week {wk}")
    cc.main()

state = json.loads((work / "shows.json").read_text())
print("\nsaved shows:", state["show_count"], "| sources:", state["sources"])
print("email preview:", work / "last-email.html")
