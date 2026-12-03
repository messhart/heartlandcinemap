"""Adapter for venue sites that sell through Elevent ticket-button widgets.

Serves Kan-Kan (Indianapolis) and should serve other Elevent-backed venues.
Two page layouts are understood; both list events at /events/{slug} and both
server-render <elevent-ticket-button-widget showtime="..."> elements.

1. WordPress + Elevent plugin (Kan-Kan until ~Oct 2026, probed 2026-07-05):
   <div class="date" data-date="YYYY-MM-DD"> blocks of widgets with
   class="available" when on sale and a <button>7:30 PM</button> label.

2. Elevent's Next.js site template (Kan-Kan since ~Oct 2026, probed
   2026-12-03; listings_url is now the homepage, which links every upcoming
   event; /calendar is client-rendered and links only a handful):
   - each widget carries modal-header="TITLE - [Fri, ]Dec 4 1:50 PM @ Theater 2"
     (no year), and every widget appears twice (by-screen and by-date views),
     so we dedupe on the showtime id;
   - the React Server Components payload in the page holds the same
     showtimes as JSON ({"eleventId": <showtime id>, "startDateTime":
     "$D2026-12-04T18:50:00.000Z", ..., "hasPublicTicketsOnSale": true}).
     We use it for the exact UTC start (it has the year) and the on-sale
     flag. If the payload format drifts, we fall back to the modal-header
     date with the year rolled forward from today (as in veezi.py).

The Elevent widget API (widget.goelevent.com) only handles cart/checkout —
there is NO public schedule endpoint, so static HTML is the right fetch
method, not the API.

Notes:
- Event titles carry structure we split out best-effort (see parse_title):
  "AUTUMN SONATA (1978)"                      -> title + film_year
  "DAVID LYNCH DIRECTS: 'MULHOLLAND DRIVE'"   -> series + title
  "'BLADE' VHS SCREENING"                     -> title + format
  "A/V CLUB: 'EVIL DEAD II (1987)' W/GUEST"   -> series + title + year
  When in doubt we keep the raw title — the event page is always linked.
- ticket_url is the venue's own event page (checkout hands off to Elevent).
- sold_out: layout 1 reads the widget's class ('available' means on sale);
  layout 2 reads capacitySoldOutPercentage >= 100 from the payload (not sold
  out when absent).
- Venues may list non-film events (e.g. bar trivia); we do not filter — the
  venue's upcoming-events calendar is taken as its programming.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from fetch import PoliteSession
from normalize import localize

YEAR_RE = re.compile(r"\(((?:19|20)\d{2})\)")
# parenthetical presentation tags that aren't part of the film title
FORMAT_PAREN_RE = re.compile(
    r"\((?:[^)]*(?:4K|RESTORATION|35MM|70MM|IMAX|REMASTER|ANNIVERSARY)[^)]*)\)", re.I
)
# quoted span, curly (WordPress-era titles) or straight (Next.js-era). Quotes
# only count at word boundaries, so apostrophes (IT'S, TIFFANY'S) never open
# or close one; non-greedy so "'HEAVY' & 'HOTEL MONTEREY'" takes the first.
QUOTED_RE = re.compile(
    r"(?:^|(?<=[\s:(]))['‘\"“](.+?)['’\"”](?=$|[\s:;,.!?)\-–—])"
)
BRACKET_TAG_RE = re.compile(r"\[[^\]]*\]")
FORMAT_KEYWORDS = (("35MM", "35mm"), ("70MM", "70mm"), ("VHS", "VHS"),
                   ("4K", "4K"), ("Q&A", "Q&A"))


def parse_title(raw: str) -> tuple[str, int | None, str | None, str | None]:
    """Split a raw event title into (film_title, film_year, series, format)."""
    series = None
    title_src = raw
    quoted = QUOTED_RE.search(raw)
    if quoted:
        prefix = raw[: quoted.start()].strip()
        # "SERIES: 'FILM'" or "SERIES - 'FILM'"
        if prefix.endswith((":", "-", "–", "—")):
            series = prefix.rstrip(":-–— ").strip() or None
        title_src = quoted.group(1)

    year_match = YEAR_RE.search(title_src) or YEAR_RE.search(raw)
    year = int(year_match.group(1)) if year_match else None

    title = BRACKET_TAG_RE.sub("", FORMAT_PAREN_RE.sub("", YEAR_RE.sub("", title_src)))
    title = re.sub(r"\s+", " ", title).strip(" -–—:")
    if not title:
        title = raw

    fmt = next((label for kw, label in FORMAT_KEYWORDS if kw in raw.upper()), None)
    return title, year, series, fmt


def _event_urls(session: PoliteSession, listings_url: str) -> list[str]:
    soup = BeautifulSoup(session.get(listings_url).text, "html.parser")
    origin = "{0.scheme}://{0.netloc}".format(urlparse(listings_url))
    urls = set()
    for a in soup.select("a[href]"):
        # keep the site's own trailing-slash style: forcing one onto a Next.js
        # route costs a redirect per event
        href = urljoin(listings_url, a["href"]).split("#")[0].split("?")[0]
        if href.startswith(origin) and re.search(r"/events/[^/]+/?$", href):
            urls.add(href)
    return sorted(urls)


# modal-header="BEHEMOTH! - Fri, Dec 4 1:50 PM @ Theater 2"; anchored at the
# end because titles may themselves contain " - "
MODAL_HEADER_RE = re.compile(
    r" - (?:[A-Z][a-z]{2}, )?([A-Z][a-z]{2}) (\d{1,2}) (\d{1,2}:\d{2} ?[AP]M) @ (.+)$"
)
# one showtime object in the RSC payload, which is JSON escaped (\" quotes)
# inside a JS string. [^{}] keeps each match inside a single object, so the
# nested venue object (which has its own eleventId) can't be picked up.
PAYLOAD_SHOWTIME_RE = re.compile(r'\\"eleventId\\":\\"(\w+)\\",\\"eventId\\"([^{}]*)')
PAYLOAD_START_RE = re.compile(r'\\"startDateTime\\":\\"\$D([\d\-T:.]+Z)\\"')
# percent of seats sold. NOT hasPublicTicketsOnSale, which is also false
# while sales simply haven't opened yet (seen on January shows in December)
PAYLOAD_SOLD_PCT_RE = re.compile(r'\\"capacitySoldOutPercentage\\":([\d.]+)')
MONTHS = {m: i for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}


def _payload_showtimes(html: str) -> dict[str, tuple[datetime, bool]]:
    """showtime id -> (UTC start, sold out) from the Next.js payload."""
    out = {}
    for sid, body in PAYLOAD_SHOWTIME_RE.findall(html):
        start = PAYLOAD_START_RE.search(body)
        if start is None:
            continue
        pct = PAYLOAD_SOLD_PCT_RE.search(body)
        out[sid] = (
            datetime.strptime(start.group(1), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc),
            pct is not None and float(pct.group(1)) >= 100,
        )
    return out


def _parse_nextjs_widgets(soup: BeautifulSoup, html: str, venue: dict) -> list[dict]:
    """Layout 2: widgets with modal-header, enriched from the RSC payload."""
    payload = _payload_showtimes(html)
    tz = ZoneInfo(venue["tz"])
    today = datetime.now(tz).date()
    seen = set()
    shows = []
    for widget in soup.select("elevent-ticket-button-widget[modal-header][showtime]"):
        sid = widget["showtime"]
        if sid in seen:
            continue
        seen.add(sid)
        m = MODAL_HEADER_RE.search(widget["modal-header"])
        if m is None or m.group(1) not in MONTHS:
            continue
        month, dom, clock, screen = MONTHS[m.group(1)], int(m.group(2)), m.group(3), m.group(4)
        if sid in payload:
            start_utc, sold_out = payload[sid]
            start = start_utc.astimezone(tz)
        else:
            # no year on the widget: the schedule runs forward from today, so
            # a month earlier than this one belongs to next year
            year = today.year + 1 if month < today.month else today.year
            naive = datetime.strptime(
                f"{year}-{month:02d}-{dom:02d} {clock.replace(' ', '')}", "%Y-%m-%d %I:%M%p"
            )
            # sale state unknown here: never strike a showing out on a guess
            start, sold_out = localize(naive, venue["tz"]), False
        shows.append({"start": start, "screen": screen.strip() or None,
                      "sold_out": sold_out})
    return shows


def _parse_wordpress_dates(soup: BeautifulSoup, venue: dict) -> list[dict]:
    """Layout 1: <div class="date" data-date> blocks of widgets."""
    shows = []
    for date_div in soup.select("div.date[data-date]"):
        date_str = date_div["data-date"]
        for widget in date_div.select("elevent-ticket-button-widget"):
            button = widget.find("button")
            if button is None:
                continue
            time_text = re.sub(r"\s+", " ", button.get_text(" ", strip=True))
            tm = re.search(r"\d{1,2}:\d{2}\s*[AP]M", time_text, re.I)
            if tm is None:
                continue
            naive = datetime.strptime(
                f"{date_str} {tm.group(0).upper().replace(' ', '')}", "%Y-%m-%d %I:%M%p"
            )
            shows.append({"start": localize(naive, venue["tz"]), "screen": None,
                          "sold_out": "available" not in (widget.get("class") or [])})
    return shows


def _parse_event_page(html: str, url: str, venue: dict, scraped_at: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")

    h1 = soup.find("h1")
    if h1 is None:
        return []
    raw_title = h1.get_text(" ", strip=True)
    film_title, film_year, series, fmt = parse_title(raw_title)

    shows = _parse_wordpress_dates(soup, venue) or _parse_nextjs_widgets(soup, html, venue)
    return [
        {
            "venue_id": venue["id"],
            "film_title": film_title,
            "film_year": film_year,
            "start": show["start"],
            "screen": show["screen"],
            "format": fmt,
            "series": series,
            "ticket_url": url,
            "sold_out": show["sold_out"],
            "source_scraped_at": scraped_at,
        }
        for show in shows
    ]


def scrape(venue: dict, session: PoliteSession, scraped_at: str) -> list[dict]:
    """Return raw showtime records for one venue (validated later by normalize)."""
    records: list[dict] = []
    for url in _event_urls(session, venue["listings_url"]):
        html = session.get(url).text
        records.extend(_parse_event_page(html, url, venue, scraped_at))
    return records
