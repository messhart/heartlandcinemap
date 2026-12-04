"""TMDb enrichment — separate step, never part of the per-venue adapters.

Reads public/showtimes.json, looks up each distinct (film_title, film_year)
on TMDb, and maintains public/films.json: a committed cache keyed by the same
normalized key the frontend computes, so the browser just joins two JSON
files. Only unknown films hit the TMDb API, so a typical scheduled run makes
zero to a handful of calls.

Matching is deliberately conservative — a wrong synopsis is worse than none:
- normalized title must equal the TMDb title or original title, and
- if we know the film year, the release year must be within 2 (venues cite
  production years, TMDb cites releases — Music Box says Female Trouble is
  1974, TMDb says 1976; true remakes are decades apart, so ±2 stays safe).
Non-film events (trivia nights etc.) simply never match.
- a year-less title that misses can borrow the match of the same title
  listed WITH a current-release year at another venue in the same run (see
  borrow_from_dated_siblings: new releases at title-only venues).

Each matched recent film also gets `studio_release` (major-studio production
company or a $100M+ budget), which curate.py uses to drop mainstream
first-run at venues flagged `hide_studio_first_run`.

Requires TMDB_API_KEY in the environment (GitHub Actions secret / local env).
Misses are cached too and retried after RETRY_DAYS.

film_overrides.yaml (repo root, hand-maintained) pins film keys to TMDb ids
for the cases no safe rule can decide; overrides beat cached misses.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOWTIMES = ROOT / "public" / "showtimes.json"
FILMS = ROOT / "public" / "films.json"
OVERRIDES = ROOT / "film_overrides.yaml"

API = "https://api.themoviedb.org/3"
RETRY_DAYS = 30
CALL_DELAY_S = 0.3


def film_key(title: str, year) -> str:
    """Join key shared with the frontend (app.js filmKey) — keep in sync."""
    return re.sub(r"\s+", " ", title).strip().lower() + "|" + (str(year) if year else "")


FORMAT_PAREN_RE = re.compile(
    r"\((?:[^)]*(?:4K|RESTORATION|35MM|70MM|IMAX|REMASTER|ANNIVERSARY)[^)]*)\)", re.I
)


FORMAT_SUFFIX_RE = re.compile(
    r"(\s*[-–—]\s*(?:70\s?mm|35\s?mm|16\s?mm|4k[^,]*|imax)"
    r"|\s+(?:on|in)\s+(?:70|35|16)\s?mm"      # "The Odyssey in 70mm"
    r"|\s+in\s+4k)\s*$", re.I
)
TITLE_YEAR_RE = re.compile(r"\(((?:19|20)\d{2})\)")


def norm(title: str) -> str:
    """Loose title form for match comparison only (article-insensitive)."""
    t = title.replace("’", "'").replace("‘", "'").replace("&", "and").casefold()
    t = re.sub(r"^the\s+", "", t.strip())
    return "".join(c for c in t if c.isalnum())


def clean_query(title: str, year) -> tuple[str, int | None]:
    """Strip presentation noise from a title before searching TMDb."""
    title = FORMAT_PAREN_RE.sub("", title).strip()   # "NETWORK (4K RESTORATION)"
    m = TITLE_YEAR_RE.search(title)
    if m:                                            # "Night Nurse (2026)"
        year = year or int(m.group(1))
        title = title.replace(m.group(0), "").strip()
    title = FORMAT_SUFFIX_RE.sub("", title).strip()  # "The Odyssey - 70mm"
    return title, year


def tmdb(path: str, **params) -> dict:
    params["api_key"] = os.environ["TMDB_API_KEY"]
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    time.sleep(CALL_DELAY_S)
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.load(resp)


def candidate_queries(title: str) -> list[str]:
    """The title itself, then colon/dash segments — venues embed series names
    and edition tags around the real film title ("Cult 101: Jaws", "Backrooms:
    Everything Must Go Edition w/ Bonus Footage", "From Book to Film 2026:
    Essential American Voices - Passing"). Segments are only tried when the
    full title finds nothing, so exact titles containing colons (Twin Peaks:
    Fire Walk with Me) are never split. Last segment is tried first."""
    queries = [title]
    parts = re.split(r":|\s[-–—]\s", title)
    if len(parts) > 1:
        for seg in reversed(parts):
            # drop "w/ guest"-style tails from segments
            seg = re.split(r"\s+w/\s|\s+with\s+special\s", seg, flags=re.I)[0].strip()
            if len(seg) > 2 and seg not in queries:
                queries.append(seg)
    return queries


def best_match(title: str, year, screen_year=None) -> dict | None:
    title, year = clean_query(title, year)
    queries = candidate_queries(title)
    for query in queries:
        match = _search_one(query, year, screen_year)
        if match is not None:
            return match
    # Series screenings often carry the EVENT year, not the film's (Gateway's
    # "From Book to Film 2026: ... - Passing" says 2026 for a 2021 film). For
    # segment queries only, retry year-less — the unambiguous-single-film rule
    # in _search_one still applies, so remade titles stay unmatched.
    if year:
        for query in queries[1:]:
            match = _search_one(query, None, screen_year)
            if match is not None:
                return match
    return None


def _search_one(title: str, year, screen_year=None) -> dict | None:
    results = []
    if year:
        results = tmdb("/search/movie", query=title, primary_release_year=year).get("results", [])
    if not results:
        results = tmdb("/search/movie", query=title).get("results", [])

    want = norm(title)
    exact = []
    undated = []  # exact-title results with no release_date (unreleased indies)
    for r in results:
        if norm(r.get("title", "")) != want and norm(r.get("original_title", "")) != want:
            continue
        r_year = int(r["release_date"][:4]) if r.get("release_date") else None
        if year and r_year is None:
            undated.append(r)
            continue
        if year and abs(r_year - year) > 2:
            continue
        exact.append((r, r_year))
    if year and exact:
        return exact[0][0]
    if year and len(undated) == 1:
        # sole exact-title match has a blank TMDb release date ("American
        # Agitators" pre-release) — accept rather than punish TMDb's gap
        return undated[0]
    if exact:
        # No year to disambiguate. If every same-titled candidate is the same
        # film, take it. Otherwise fall back to "the famous one": the candidate
        # with by far the most TMDb votes — but only when it clearly dominates,
        # so a coin-flip between two remakes still declines. vote_count tracks
        # "the well-known film" far better than popularity (which can spike for
        # a recent obscure short — e.g. a 2020 "Cocoon" outranks the 1985 one
        # on popularity but has 48 votes vs 1427).
        years = {ry for _, ry in exact}
        if len(years) == 1:
            return exact[0][0]
        ranked = sorted(exact, key=lambda rv: rv[0].get("vote_count", 0), reverse=True)
        top, second = ranked[0][0], ranked[1][0]
        top_votes = top.get("vote_count", 0)
        second_votes = second.get("vote_count", 0)
        if top_votes >= 100 and top_votes >= 5 * max(second_votes, 1):
            return top
        return None
    # Annual-edition rule: venues drop the year that IS part of the TMDb
    # title ("CatVideoFest" at Music Box vs TMDb's "CatVideoFest 2026").
    # Accept only a title that literally equals venue title + the year the
    # film is being screened — an exact construction, so ordinary titles
    # ("Alien") can never drift onto sequels or remakes.
    if year is None and screen_year:
        suffixed = [
            r for r in results
            if norm(r.get("title", "")) == want + str(screen_year)
        ]
        if len(suffixed) == 1:
            return suffixed[0]
    # Fallback for subtitled TMDb titles ("Summer of Soul (...Or, When the
    # Revolution Could Not Be Televised)"): prefix match, but only with an
    # exact year to keep sequels/remakes out.
    if year:
        for r in results:
            r_year = int(r["release_date"][:4]) if r.get("release_date") else None
            if r_year == year and norm(r.get("title", "")).startswith(want):
                return r
    return None


def borrow_from_dated_siblings(wanted: dict, films: dict) -> int:
    """Resolve year-less misses from a dated screening of the same title.

    Venues that give no film year (Kan-Kan, Veezi, Music Box) can't pass the
    year-less vote-dominance rule for NEW releases: a 2026 "Behemoth!" has a
    handful of TMDb votes next to older same-titled films. But when another
    venue in the same run lists that exact title WITH a year, and that year
    is a current release (within a year of the screening), the year-less
    screening is almost surely the same film. The film is in circulation
    right now. Borrow only if every such dated sibling resolved to the same
    TMDb film; any disagreement leaves the miss alone. Applies to cached
    misses too, so a fix doesn't wait for RETRY_DAYS. Returns borrow count.
    """
    dated: dict[str, list[tuple[int, str]]] = {}
    for key, (title, year, _) in wanted.items():
        entry = films.get(key)
        if year and entry and not entry.get("miss"):
            dated.setdefault(norm(title), []).append((year, key))

    borrowed = 0
    for key, (title, year, screen_year) in wanted.items():
        entry = films.get(key)
        if year or not (entry and entry.get("miss")):
            continue
        recent = [k for y, k in dated.get(norm(title), []) if y >= screen_year - 1]
        urls = {films[k]["url"] for k in recent}
        if len(urls) == 1:
            films[key] = {**films[recent[0]], "via": recent[0]}
            borrowed += 1
    return borrowed


# Major-studio production companies (TMDb names, casefolded). A current
# release from one of these is the mainstream first-run that venues flagged
# `hide_studio_first_run` drop (see curate.py). Deliberately NOT listed: the
# majors' specialty labels (Focus Features, Searchlight Pictures, Sony
# Pictures Classics) and indie distributors (A24, Neon, Mubi, IFC...), whose
# releases are the first-run indies we keep.
MAJOR_STUDIOS = {s.casefold() for s in (
    "Marvel Studios", "Walt Disney Pictures", "Walt Disney Animation Studios",
    "Pixar", "Lucasfilm Ltd.", "20th Century Studios", "Warner Bros. Pictures",
    "Warner Bros. Pictures Animation", "New Line Cinema", "DC Studios",
    "Legendary Pictures", "Universal Pictures", "Illumination",
    "DreamWorks Animation", "Columbia Pictures", "Sony Pictures Animation",
    "Paramount Pictures", "Paramount Animation", "Skydance", "Lionsgate",
    "Summit Entertainment", "Amazon MGM Studios", "Metro-Goldwyn-Mayer",
)}
BLOCKBUSTER_BUDGET = 100_000_000


def is_studio_release(detail: dict) -> bool:
    companies = {c.get("name", "").casefold() for c in detail.get("production_companies") or []}
    return bool(companies & MAJOR_STUDIOS) or (detail.get("budget") or 0) >= BLOCKBUSTER_BUDGET


def _film_entry(detail: dict) -> dict:
    return {
        "title": detail.get("title"),
        "year": int(detail["release_date"][:4]) if detail.get("release_date") else None,
        "overview": detail.get("overview") or None,
        "runtime": detail.get("runtime") or None,
        "poster_path": detail.get("poster_path"),  # film-card posters
        "backdrop_path": detail.get("backdrop_path"),  # calendar strips
        "url": f"https://www.themoviedb.org/movie/{detail['id']}",
        "studio_release": is_studio_release(detail),
    }


def backfill_studio_flags(wanted: dict, films: dict) -> int:
    """Add studio_release to matched entries cached before the flag existed.

    Only recent films need it (the filter only touches current releases),
    so older cached entries are left alone. One TMDb detail call each, a
    one-time cost. Borrowed entries (via) copy their sibling's flag.
    """
    recent_cutoff = date.today().year - 2
    done = 0
    for key in wanted:
        entry = films.get(key)
        if not entry or entry.get("miss") or "studio_release" in entry:
            continue
        if (entry.get("year") or 0) < recent_cutoff:
            continue
        via = films.get(entry.get("via") or "")
        if via and "studio_release" in via:
            entry["studio_release"] = via["studio_release"]
        else:
            tmdb_id = entry["url"].rstrip("/").rsplit("/", 1)[-1]
            entry["studio_release"] = is_studio_release(tmdb(f"/movie/{tmdb_id}"))
            done += 1
    return done


def main() -> None:
    if not os.environ.get("TMDB_API_KEY"):
        sys.exit("TMDB_API_KEY not set — skipping enrichment would leave films.json stale; failing loudly instead.")

    showtimes = json.loads(SHOWTIMES.read_text(encoding="utf-8"))
    films = json.loads(FILMS.read_text(encoding="utf-8")) if FILMS.exists() else {}

    wanted = {}  # key -> (title, year, earliest screening year)
    for s in showtimes:
        key = film_key(s["film_title"], s.get("film_year"))
        screen_year = int(s["start"][:4])
        if key in wanted:
            screen_year = min(screen_year, wanted[key][2])
        wanted[key] = (s["film_title"], s.get("film_year"), screen_year)

    overrides = {}
    if OVERRIDES.exists():
        import yaml
        overrides = yaml.safe_load(OVERRIDES.read_text(encoding="utf-8")) or {}

    retry_before = (date.today() - timedelta(days=RETRY_DAYS)).isoformat()
    new = misses = 0
    for key, (title, year, screen_year) in sorted(wanted.items()):
        cached = films.get(key)
        if key in overrides:
            ov = overrides[key]
            # value is either a TMDb id, or {id: N, year: Y} to also pin the
            # displayed year (venues sometimes cite a different year than TMDb)
            ov_id = ov["id"] if isinstance(ov, dict) else ov
            ov_year = ov.get("year") if isinstance(ov, dict) else None
            want_url = f"https://www.themoviedb.org/movie/{ov_id}"
            # re-resolve unless the cache already points at the override's id
            # (so an override can CORRECT a previously wrong auto-match)
            if cached and not cached.get("miss") and cached.get("url") == want_url \
                    and (ov_year is None or cached.get("year") == ov_year):
                continue
            entry = _film_entry(tmdb(f"/movie/{ov_id}"))
            if ov_year is not None:
                entry["year"] = ov_year
            films[key] = entry
            new += 1
            continue
        if cached and not (cached.get("miss") and cached.get("checked", "") < retry_before):
            continue
        match = best_match(title, year, screen_year)
        if match is None:
            films[key] = {"miss": True, "checked": date.today().isoformat()}
            misses += 1
            continue
        films[key] = _film_entry(tmdb(f"/movie/{match['id']}"))
        new += 1

    # after the loop, so dated siblings matched this run are available
    borrowed = borrow_from_dated_siblings(wanted, films)
    if borrowed:
        print(f"films.json: {borrowed} year-less misses resolved from dated siblings")
    backfilled = backfill_studio_flags(wanted, films)
    if backfilled:
        print(f"films.json: studio_release backfilled for {backfilled} recent films")

    FILMS.write_text(json.dumps(films, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    matched = sum(1 for v in films.values() if not v.get("miss"))
    print(f"films.json: {len(wanted)} films this run, {new} newly matched, "
          f"{misses} new misses, {matched}/{len(films)} matched total")


if __name__ == "__main__":
    main()
