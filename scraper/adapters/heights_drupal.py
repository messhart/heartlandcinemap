"""Adapter for The Heights Theater (Columbia Heights, MN) — heightstheater.com.

The Heights left Veezi around Aug 2026 for a Drupal site built by Nicer
Collaborative (<meta name="Generator" content="Nicer Collaborative">), with its
own ticketing at /order/add-tickets/{id}/nojs. Probed 2026-12-03:

- Film links (/films-and-events/{slug}) appear on /now-showing, /coming-soon
  and the month grid at /calendar (listings_url). Together they cover the
  current month and everything announced beyond it.
- Each film page server-renders everything we need:
    h1                                  title
    p.year-runtime-format > span        "Year: 2015", "Run Time: 118 min",
                                        "Film Format: DCP" (labels are
                                        visually-hidden <label>s)
    p.part_of a                         series ("Coal or Candy")
    section#showtimes a[href*=add-tickets]
        time[datetime="2026-12-13 18:30"]  local wall-clock start
  Each showtime is rendered twice (button + "Buy Tickets" link), so we dedupe
  on the add-tickets id.

Pages carry no sold-out state that we've seen, so sold_out stays False. The
ticket link is the film page (the add-tickets URL opens a modal fragment).
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from fetch import PoliteSession
from normalize import localize

FILM_PATH_RE = re.compile(r"^/films-and-events/[^/?#]+/?$")
TICKET_ID_RE = re.compile(r"/order/add-tickets/(\d+)")
YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")


def _film_urls(session: PoliteSession, listings_url: str) -> list[str]:
    origin = "{0.scheme}://{0.netloc}".format(urlparse(listings_url))
    urls = set()
    for page in (listings_url, urljoin(origin, "/now-showing"), urljoin(origin, "/coming-soon")):
        soup = BeautifulSoup(session.get(page).text, "html.parser")
        for a in soup.select("a[href]"):
            path = urlparse(urljoin(origin, a["href"])).path
            if FILM_PATH_RE.match(path):
                urls.add(urljoin(origin, path.rstrip("/")))
    return sorted(urls)


def _detail(soup: BeautifulSoup, label: str) -> str | None:
    """Text of the p.year-runtime-format span whose hidden label starts with `label`."""
    for span in soup.select("p.year-runtime-format span"):
        lab = span.find("label")
        if lab and lab.get_text(strip=True).startswith(label):
            lab.extract()
            return span.get_text(" ", strip=True) or None
    return None


def _parse_film_page(html: str, url: str, venue: dict, scraped_at: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    if h1 is None:
        return []
    title = h1.get_text(" ", strip=True)
    year_text = _detail(soup, "Year")
    year_match = YEAR_RE.search(year_text or "")
    fmt = _detail(soup, "Film Format")
    series_el = soup.select_one("p.part_of a")
    series = series_el.get_text(" ", strip=True) if series_el else None

    section = soup.select_one("section#showtimes") or soup
    seen: set[str] = set()
    records = []
    for a in section.select('a[href*="/order/add-tickets/"]'):
        tid = TICKET_ID_RE.search(a["href"])
        time_el = a.find("time", attrs={"datetime": True})
        if tid is None or time_el is None or tid.group(1) in seen:
            continue
        seen.add(tid.group(1))
        naive = datetime.strptime(time_el["datetime"].strip(), "%Y-%m-%d %H:%M")
        records.append({
            "venue_id": venue["id"],
            "film_title": title,
            "film_year": int(year_match.group(1)) if year_match else None,
            "start": localize(naive, venue["tz"]),
            "screen": None,          # single screen
            "format": fmt,
            "series": series,
            "ticket_url": url,
            "sold_out": False,
            "source_scraped_at": scraped_at,
        })
    return records


def scrape(venue: dict, session: PoliteSession, scraped_at: str) -> list[dict]:
    records: list[dict] = []
    for url in _film_urls(session, venue["listings_url"]):
        records.extend(_parse_film_page(session.get(url).text, url, venue, scraped_at))
    return records
