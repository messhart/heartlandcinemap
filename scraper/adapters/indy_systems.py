"""Adapter for cinemas on the Indy Systems ticketing platform.

Serves Living Room Theaters (Indianapolis) and the Capitol Theatre
(Cleveland, run by Arthouse Management since Jul 2026). Recognize the
platform by images on indy-systems.imgix.net and a robots.txt that disallows
/ahoy, /graphql and /checkout. Probed 2026-12-04:

- listings_url is the site's /sitemap.xml, which lists every film page at
  /movie/{slug}/ (31 for Living Room, 13 for Capitol). The homepage only
  renders today, and the multi-day data the SPA loads goes through /graphql,
  which robots.txt disallows, so we never call it.
- Each film page server-renders JSON-LD: a Movie node (name, director,
  duration; no release year) and one ScreeningEvent per showing:
    startDate  "2026-12-04T14:30:00-05:00"   (offset included)
    url        /checkout/showing/{slug}/{id}/ (the ticket deep link; we
               link to it but never fetch it, per robots.txt)
    offers.availability  schema.org InStock / SoldOut
  Pages for films with no upcoming showings simply carry no events.

No film year is exposed, so TMDb matching is title-only. enrich.py's
dated-sibling rule covers new releases that other venues list with a year.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from fetch import PoliteSession

LOC_RE = re.compile(r"<loc>\s*([^<\s]+/movie/[^<\s]+)\s*</loc>")


def _movie_urls(session: PoliteSession, sitemap_url: str) -> list[str]:
    origin = "{0.scheme}://{0.netloc}".format(urlparse(sitemap_url))
    urls = {u for u in LOC_RE.findall(session.get(sitemap_url).text) if u.startswith(origin)}
    if not urls:
        raise ValueError("no /movie/ URLs in the sitemap")
    return sorted(urls)


def _ld_nodes(soup: BeautifulSoup):
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        for node in data.get("@graph", [data]) if isinstance(data, dict) else data:
            if isinstance(node, dict):
                yield node


def _parse_movie_page(html: str, url: str, venue: dict, scraped_at: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    nodes = list(_ld_nodes(soup))
    movie = next((n for n in nodes if n.get("@type") == "Movie"), {})
    records = []
    seen = set()
    for ev in nodes:
        if ev.get("@type") != "ScreeningEvent" or not ev.get("startDate"):
            continue
        ticket = ev.get("url") or (ev.get("offers") or {}).get("url") or url
        if ticket in seen:
            continue
        seen.add(ticket)
        title = (movie.get("name") or ev.get("name") or "").strip()
        if not title:
            continue
        availability = (ev.get("offers") or {}).get("availability") or ""
        records.append({
            "venue_id": venue["id"],
            "film_title": title,
            "film_year": None,
            "start": datetime.fromisoformat(ev["startDate"]),
            "screen": None,
            "format": None,
            "series": None,
            "ticket_url": ticket,
            "sold_out": availability.endswith("SoldOut"),
            "source_scraped_at": scraped_at,
            "detail_url": url,
        })
    return records


def scrape(venue: dict, session: PoliteSession, scraped_at: str) -> list[dict]:
    records: list[dict] = []
    for url in _movie_urls(session, venue["listings_url"]):
        records.extend(_parse_movie_page(session.get(url).text, url, venue, scraped_at))
    return records
