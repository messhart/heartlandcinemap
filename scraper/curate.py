"""Curation pass over public/showtimes.json, run after enrich.py.

Some venues mix mainstream first-run into otherwise worthwhile programming
(Alamo Drafthouse, Living Room Theaters, the Capitol). The site is about
arthouse, repertory and first-run INDIE film, so at venues flagged
`hide_studio_first_run: true` in their YAML we drop a showing when:

  - TMDb matched the film and enrich.py marked it `studio_release`
    (major-studio production company or a $100M+ budget), AND
  - it's a current release: TMDb year >= the screening's year - 1.

What always survives:
  - repertory: studio classics (Elf, GoodFellas) are old, so not first-run;
  - first-run indies (A24, Neon, Focus...), which aren't studio releases;
  - anything TMDb couldn't match (unknown is kept, never guessed away);
  - everything at unflagged venues. Curated houses like Music Box keep
    their own studio bookings (a 70mm Dune is a programming choice).

Second pass, for venues flagged `mixed_programming: true` (the Alamos,
Living Room, the Capitol). Their own repertory picks aren't the site's
taste, so a known-old film (TMDb or venue year < screening year - 1) is
dropped outright. A current release stays only if the same film also plays
at a non-mixed venue within ±7 days of it. Alamo's in-house repertory, mid-
budget wide releases (Violent Night 2, Godzilla Minus Zero) and anything
only multiplex-adjacent houses book drop out. The indies that arthouses are
also showing (Paper Tiger, Behemoth!, Elsinore) stay. "Same film" is the
TMDb entry when matched, else the normalized title. The studio pass runs
first, so a curated 70mm Dune can't carry Alamo's 45 regular Dune
screenings back in.

Prints what it dropped per venue, so every CI run doubles as an audit.

Usage: python scraper/curate.py
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from enrich import film_key, norm

OVERLAP_DAYS = 7

ROOT = Path(__file__).resolve().parent.parent
SHOWTIMES = ROOT / "public" / "showtimes.json"
FILMS = ROOT / "public" / "films.json"
VENUES = ROOT / "public" / "venues.json"


def is_studio_first_run(showing: dict, films: dict) -> bool:
    entry = films.get(film_key(showing["film_title"], showing.get("film_year")))
    if not entry or entry.get("miss") or not entry.get("studio_release"):
        return False
    year = entry.get("year")
    return year is not None and year >= int(showing["start"][:4]) - 1


def _identities(showing: dict, films: dict) -> set[str]:
    """TMDb url (when matched) and normalized title: either links two showings."""
    ids = {"t:" + norm(showing["film_title"])}
    entry = films.get(film_key(showing["film_title"], showing.get("film_year")))
    if entry and not entry.get("miss") and entry.get("url"):
        ids.add("u:" + entry["url"])
    return ids


def _known_year(showing: dict, films: dict) -> int | None:
    entry = films.get(film_key(showing["film_title"], showing.get("film_year")))
    if entry and not entry.get("miss") and entry.get("year"):
        return entry["year"]
    return showing.get("film_year")


def require_curated_overlap(showtimes: list[dict], films: dict, venues: list[dict]):
    """At mixed venues: drop repertory, and current releases no curated venue
    plays within ±7 days. Returns (kept, dropped_repertory, dropped_solo)."""
    mixed = {v["id"] for v in venues if v.get("mixed_programming")}
    curated_dates: dict[str, list[date]] = defaultdict(list)
    for s in showtimes:
        if s["venue_id"] not in mixed:
            day = date.fromisoformat(s["start"][:10])
            for ident in _identities(s, films):
                curated_dates[ident].append(day)

    kept, repertory, solo = [], defaultdict(Counter), defaultdict(Counter)
    window = timedelta(days=OVERLAP_DAYS)
    for s in showtimes:
        if s["venue_id"] in mixed:
            day = date.fromisoformat(s["start"][:10])
            year = _known_year(s, films)
            if year is not None and year < day.year - 1:
                repertory[s["venue_id"]][s["film_title"]] += 1
                continue
            if not any(abs(d - day) <= window
                       for ident in _identities(s, films) for d in curated_dates.get(ident, ())):
                solo[s["venue_id"]][s["film_title"]] += 1
                continue
        kept.append(s)
    return kept, repertory, solo


def curate(showtimes: list[dict], films: dict, venues: list[dict]):
    flagged = {v["id"] for v in venues if v.get("hide_studio_first_run")}
    kept, dropped = [], defaultdict(Counter)
    studio_kept = defaultdict(Counter)  # studio films kept at flagged venues (repertory)
    for s in showtimes:
        if s["venue_id"] in flagged:
            if is_studio_first_run(s, films):
                dropped[s["venue_id"]][s["film_title"]] += 1
                continue
            entry = films.get(film_key(s["film_title"], s.get("film_year"))) or {}
            if entry.get("studio_release"):
                studio_kept[s["venue_id"]][s["film_title"]] += 1
        kept.append(s)
    return kept, dropped, studio_kept


def main() -> None:
    showtimes = json.loads(SHOWTIMES.read_text(encoding="utf-8"))
    films = json.loads(FILMS.read_text(encoding="utf-8")) if FILMS.exists() else {}
    venues = json.loads(VENUES.read_text(encoding="utf-8"))

    kept, dropped, studio_kept = curate(showtimes, films, venues)
    for venue_id in sorted(dropped):
        titles = ", ".join(f"{t} ×{n}" for t, n in dropped[venue_id].most_common())
        print(f"curate: {venue_id}: dropped studio first-run — {titles}")
    for venue_id in sorted(studio_kept):
        titles = ", ".join(sorted(studio_kept[venue_id]))
        print(f"curate: {venue_id}: kept studio repertory — {titles}")
    kept, repertory, solo = require_curated_overlap(kept, films, venues)
    for venue_id in sorted(repertory):
        titles = ", ".join(f"{t} ×{n}" for t, n in repertory[venue_id].most_common())
        print(f"curate: {venue_id}: dropped repertory (mixed venue) — {titles}")
    for venue_id in sorted(solo):
        titles = ", ".join(f"{t} ×{n}" for t, n in solo[venue_id].most_common())
        print(f"curate: {venue_id}: dropped (no curated venue within "
              f"{OVERLAP_DAYS} days) — {titles}")
    print(f"curate: {len(showtimes) - len(kept)} showings dropped, {len(kept)} kept")

    SHOWTIMES.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
