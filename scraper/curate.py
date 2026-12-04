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

Prints what it dropped per venue, so every CI run doubles as an audit.

Usage: python scraper/curate.py
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from enrich import film_key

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
    print(f"curate: {len(showtimes) - len(kept)} showings dropped, {len(kept)} kept")

    SHOWTIMES.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
