"""Adapter for Alamo Drafthouse cinemas — drafthouse.com.

drafthouse.com is a JS app, but it loads each market's whole schedule from
one JSON document. listings_url is that document, probed 2026-12-04:

    https://drafthouse.com/s/mother/v2/schedule/market/{market-slug}

robots.txt allows everything. One request per venue, and the payload covers
~2 months:
  data.market[0].cinemas[]   id, slug ("wrigleyville"), address, timeZoneName
  data.presentations[]       slug, show.title ("Black Christmas (1974)"),
                             superTitle.superTitle ("Movie Parties"),
                             presentationAttributeSlugs (first-run, ...)
  data.sessions[]            cinemaId, sessionId, presentationSlug,
                             showTimeClt (cinema-local wall clock), status
                             (ONSALE / SOLDOUT / ...), screenNumber,
                             sessionAttributeSlugs ("35MM", "70MM", ...),
                             isHidden

A market can hold several cinemas. The registry entry's `venue_match` is the
cinema slug to keep. Without it, the market must have exactly one cinema.
ticket_url is the app's own seat-selection route,
/{market}/ticketing/{cinemaId}/{sessionId}.

Alamo is mostly first-run. Everything is listed (repertory and Movie
Parties are flagged through `series`). Repertory titles carry the year
in parentheses, which we split out for TMDb.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

from fetch import PoliteSession
from normalize import localize

TITLE_YEAR_RE = re.compile(r"\s*\(((?:19|20)\d{2})\)\s*$")
FORMAT_ATTRS = {"35MM": "35mm", "70MM": "70mm", "16MM": "16mm"}


def scrape(venue: dict, session: PoliteSession, scraped_at: str) -> list[dict]:
    url = venue["listings_url"]
    market_slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    data = session.get(url).json()["data"]

    cinemas = data["market"][0]["cinemas"]
    want = (venue.get("venue_match") or "").casefold()
    if want:
        cinemas = [c for c in cinemas if c["slug"].casefold() == want]
    if len(cinemas) != 1:
        raise ValueError(f"expected one cinema for {want or market_slug!r}, got "
                         f"{[c['slug'] for c in data['market'][0]['cinemas']]}")
    cinema_id = cinemas[0]["id"]

    presentations = {p["slug"]: p for p in data["presentations"]}
    now = datetime.now().astimezone()
    records = []
    for s in data["sessions"]:
        if s["cinemaId"] != cinema_id or s.get("isHidden"):
            continue
        pres = presentations.get(s["presentationSlug"])
        if pres is None:
            continue
        raw_title = pres["show"]["title"].strip()
        ym = TITLE_YEAR_RE.search(raw_title)
        title = TITLE_YEAR_RE.sub("", raw_title).strip() or raw_title
        start = localize(datetime.fromisoformat(s["showTimeClt"]), venue["tz"])
        if start < now:
            continue
        super_title = (pres.get("superTitle") or {}).get("superTitle")
        fmt = next((FORMAT_ATTRS[a] for a in s.get("sessionAttributeSlugs", [])
                    if a in FORMAT_ATTRS), None)
        records.append({
            "venue_id": venue["id"],
            "film_title": title,
            "film_year": int(ym.group(1)) if ym else None,
            "start": start,
            "screen": f"Screen {s['screenNumber']}" if s.get("screenNumber") else None,
            "format": fmt,
            "series": super_title,
            "ticket_url": f"https://drafthouse.com/{market_slug}/ticketing/"
                          f"{cinema_id}/{s['sessionId']}",
            "sold_out": s.get("status") == "SOLDOUT",
            "source_scraped_at": scraped_at,
            "detail_url": f"https://drafthouse.com/{market_slug}/show/{pres['slug']}",
        })
    return records
