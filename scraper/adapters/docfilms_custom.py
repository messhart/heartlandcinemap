"""Adapter for Doc Films (University of Chicago) — docfilms.org.

Doc Films is a student-run repertory society. Its hand-built PHP site is a
quarter-by-quarter program. Probed 2026-12-03:

- /calendar/ (listings_url) links the current quarter's series pages:
  /calendar/{2026fall}/{series-slug}.
- Each series page: <h1>Series Name</h1>, then one block per screening:
    div.screening#screening-N
      h2   "Floating Clouds (1955)"
      h3   "Mikio Naruse · 123m · DCP"            (director · runtime · format)
      h3   "Wednesday, September 30 <a>7:00 PM</a>"  (one or more <a> times)
- Dates carry the weekday but no year. The quarter slug gives an anchor year,
  and we pick the nearby year whose calendar puts that date on the stated
  weekday, so quarters that cross New Year still resolve correctly.
- Ticket links go to tickets.uchicago.edu, but with EMPTY performance_ids, so
  they're useless as deep links. ticket_url is the series page anchor
  (#screening-N), which has the program note and the box-office link.
- robots.txt sets Crawl-delay: 10. PoliteSession honors it, so a run of
  ~13 pages takes about 2 minutes. Past screenings are dropped. Expect gaps
  between quarters: the venue is `seasonal: true`, so 0 showtimes reports as
  "idle", while a calendar with no series links at all raises.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from fetch import PoliteSession
from normalize import localize

SERIES_PATH_RE = re.compile(r"^/calendar/((?:19|20)\d{2})[a-z]+/[^/]+/?$")
TITLE_YEAR_RE = re.compile(r"\s*\(((?:19|20)\d{2})\)\s*$")
DATE_RE = re.compile(
    r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+([A-Z][a-z]+)\s+(\d{1,2})"
)
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*([AP]M)", re.I)
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}
FORMATS = {"dcp": "DCP", "35mm": "35mm", "16mm": "16mm", "70mm": "70mm",
           "digital": "Digital", "vhs": "VHS"}
# catch-all series that aren't programmed themes
GENERIC_SERIES = {"special-screenings", "new-releases"}


def _resolve_year(anchor: int, weekday: str, month: int, day: int) -> int:
    for year in (anchor, anchor + 1, anchor - 1):
        try:
            if WEEKDAYS[date(year, month, day).weekday()] == weekday:
                return year
        except ValueError:  # Feb 29 in a non-leap year
            continue
    return anchor


def _series_urls(session: PoliteSession, listings_url: str) -> list[tuple[str, int]]:
    soup = BeautifulSoup(session.get(listings_url).text, "html.parser")
    out = {}
    for a in soup.select("a[href]"):
        url = urljoin(listings_url, a["href"]).split("#")[0]
        m = SERIES_PATH_RE.match(urlparse(url).path)
        if m:
            out[url.rstrip("/")] = int(m.group(1))
    return sorted(out.items())


def _parse_series_page(html: str, url: str, anchor_year: int, venue: dict,
                       scraped_at: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    series = h1.get_text(" ", strip=True) if h1 and slug not in GENERIC_SERIES else None
    today = datetime.now(ZoneInfo(venue["tz"])).date()

    records = []
    for block in soup.select("div.screening"):
        h2 = block.find("h2")
        if h2 is None:
            continue
        raw_title = h2.get_text(" ", strip=True)
        ym = TITLE_YEAR_RE.search(raw_title)
        title = TITLE_YEAR_RE.sub("", raw_title).strip() or raw_title

        fmt = None
        for h3 in block.find_all("h3"):
            parts = [p.strip() for p in h3.get_text(" ", strip=True).split("·")]
            if len(parts) > 1:
                fmt = FORMATS.get(parts[-1].lower())
                break

        anchor = f"{url}#{block['id']}" if block.get("id") else url
        for h3 in block.find_all("h3"):
            dm = DATE_RE.search(h3.get_text(" ", strip=True))
            if dm is None or dm.group(2) not in MONTHS:
                continue
            month, day = MONTHS[dm.group(2)], int(dm.group(3))
            year = _resolve_year(anchor_year, dm.group(1), month, day)
            if date(year, month, day) < today:
                continue
            for tm in TIME_RE.finditer(h3.get_text(" ", strip=True)):
                hour = int(tm.group(1)) % 12 + (12 if tm.group(3).upper() == "PM" else 0)
                naive = datetime(year, month, day, hour, int(tm.group(2)))
                records.append({
                    "venue_id": venue["id"],
                    "film_title": title,
                    "film_year": int(ym.group(1)) if ym else None,
                    "start": localize(naive, venue["tz"]),
                    "screen": None,
                    "format": fmt,
                    "series": series,
                    "ticket_url": anchor,
                    "sold_out": False,
                    "source_scraped_at": scraped_at,
                })
    return records


def scrape(venue: dict, session: PoliteSession, scraped_at: str) -> list[dict]:
    series = _series_urls(session, venue["listings_url"])
    if not series:
        # the venue is `seasonal: true`, so an empty result reads as "idle";
        # a calendar with no series links at all means the site changed
        raise ValueError("no /calendar/{quarter}/{series} links on the calendar page")
    records: list[dict] = []
    for url, anchor_year in series:
        records.extend(
            _parse_series_page(session.get(url).text, url, anchor_year, venue, scraped_at)
        )
    return records
