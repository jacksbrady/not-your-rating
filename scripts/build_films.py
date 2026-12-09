"""Build data/films.json for Not Your Rating.

How it works:
  1. Asks TMDB for its most-voted films (sorted by vote count), which gives
     the TMDB id, title, year and poster for each one.
  2. Looks each film up by title + year in the Letterboxd dump
     (pkchwy/letterboxd-all-movie-data, full_dump.jsonl from Hugging Face)
     to get its Letterboxd average rating.
  3. Keeps the first 5000 films that matched and writes data/films.json.

Usage (from the project folder):
    set TMDB_API_KEY=your_key            (Windows Command Prompt)
    $env:TMDB_API_KEY="your_key"         (Windows PowerShell)
    export TMDB_API_KEY=your_key         (macOS / Linux)
    python scripts/build_films.py path/to/full_dump.jsonl

Options:  --top 5000            how many of the most-voted films to keep
          --keep-from-year YEAR also keep every film from YEAR onwards that is
                                within the first --pool matched films, even if
                                it falls outside --top (e.g. --top 3000
                                --keep-from-year 2020)
          --pool 5000           see --keep-from-year
          --min-runtime 40      leave out films shorter than this many minutes
                                (shorts); 0 turns the check off
          --exclude-genres 99,10770
                                TMDB genre ids to leave out (99 = Documentary,
                                10770 = TV Movie); "" keeps everything
          --out FILE            where to write (default data/films.json)

Films can also be left out by hand: put their TMDB ids in scripts/exclude.txt,
one per line (anything after # is a comment).

Films can be added by hand with scripts/extra_ratings.csv (columns: title, year,
rating, and optionally tmdb_id). They are always included, skip the filters
above, and their rating replaces any rating from the Letterboxd dump. Use this
for films the dump doesn't have, such as new releases.

Only the standard library is used, so there's nothing to pip install.
TMDB pages are cached in scripts/tmdb_cache.json so re-runs are quick.

NOTE: the daily picks depend on the order of films.json. Once the game is
live, rebuilding the file changes which films every future day gets.
"""

import argparse
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = Path(__file__).resolve().parent / "tmdb_cache.json"
EXCLUDE_PATH = Path(__file__).resolve().parent / "exclude.txt"
EXTRA_PATH = Path(__file__).resolve().parent / "extra_ratings.csv"
SEARCH_URL = "https://api.themoviedb.org/3/search/movie?api_key={key}&language=en-US&query={query}&year={year}"
MOVIE_URL = "https://api.themoviedb.org/3/movie/{id}?api_key={key}&language=en-US"
GENRE_NAMES = {99: "Documentary", 10770: "TV Movie"}
DISCOVER_URL = (
    "https://api.themoviedb.org/3/discover/movie?api_key={key}&language=en-US"
    "&sort_by=vote_count.desc&include_adult=false&include_video=false&page={page}"
)
DETAILS_URL = "https://api.themoviedb.org/3/movie/{id}?api_key={key}"
MAX_TMDB_PAGES = 500          # TMDB won't return pages beyond 500 (10,000 films)
RATING_RE = re.compile(r"(\d+(?:\.\d+)?)")


# ---------- Title matching ----------
def normalise(title):
    """Lower-case, strip accents and punctuation so 'Amélie' == 'amelie'."""
    t = unicodedata.normalize("NFKD", str(title)).encode("ascii", "ignore").decode()
    t = t.lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


def parse_rating(value):
    """'4.62 out of 5' -> 4.62 ; returns None if missing or out of range."""
    if value is None:
        return None
    match = RATING_RE.search(str(value))
    if not match:
        return None
    rating = float(match.group(1))
    return rating if 0 < rating <= 5 else None


def parse_likes(value):
    """'17392', '1,234' or '12K' -> int (0 if unreadable)."""
    t = str(value).strip().lower().replace(",", "")
    try:
        if t.endswith("k"):
            return int(float(t[:-1]) * 1000)
        if t.endswith("m"):
            return int(float(t[:-1]) * 1000000)
        return int(float(t))
    except ValueError:
        return 0


def parse_year(value):
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        return None


def load_letterboxd(jsonl_path):
    """Index the Letterboxd dump by (normalised title, year) -> list of ratings."""
    index = {}
    total = rated = 0
    with open(jsonl_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            total += 1
            rating = parse_rating(row.get("rating"))
            year = parse_year(row.get("year"))
            if rating is None or year is None or not row.get("title"):
                continue
            rated += 1
            # keyed by Letterboxd URL so a film listed twice in the dump counts once
            entries = index.setdefault((normalise(row["title"]), year), {})
            # total likes on its popular reviews = how well known the film is on Letterboxd
            likes = sum(parse_likes(r.get("likes", 0)) for r in (row.get("reviews") or []) if isinstance(r, dict))
            entries[row.get("url") or row["title"]] = {"rating": rating, "url": row.get("url"), "likes": likes}
            if total % 100000 == 0:
                print(f"  read {total:,} Letterboxd films...")
    print(f"Letterboxd dump: {total:,} films, {rated:,} with a rating")
    return index


def find_rating(index, film):
    """Match a TMDB film to a Letterboxd entry. Returns the entry or None.

    Looks at the same title in the release year and the years either side
    (release dates differ between countries). If several different films
    match (e.g. Arrival 2016 and a short film also called Arrival), picks the
    one whose reviews are far more popular, or gives up if none clearly is.
    """
    year = parse_year(film.get("release_date"))
    if year is None:
        return None
    titles = {normalise(film.get("title", "")), normalise(film.get("original_title", ""))}
    titles.discard("")

    candidates = {}
    for y in (year, year - 1, year + 1):
        for t in titles:
            candidates.update(index.get((t, y), {}))
    if not candidates:
        return None
    if len(candidates) == 1:
        return next(iter(candidates.values()))

    ranked = sorted(candidates.values(), key=lambda e: e["likes"], reverse=True)
    best, runner_up = ranked[0], ranked[1]
    if best["likes"] >= 100 and best["likes"] >= 5 * runner_up["likes"]:
        return best
    return None                                   # too close to call: skip


# ---------- TMDB ----------
def load_cache():
    if CACHE_PATH.exists():
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    return {}


def fetch_json(url):
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=20) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                sys.exit("TMDB rejected the API key (401). Check TMDB_API_KEY.")
            if e.code == 429:              # rate limited: back off and retry
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            time.sleep(2 * (attempt + 1))
    sys.exit(f"Couldn't reach TMDB after several tries: {url.split('?')[0]}")


def tmdb_most_voted(key, cache):
    """Yield TMDB films in order of vote count, one page (20 films) at a time."""
    for page in range(1, MAX_TMDB_PAGES + 1):
        cache_key = f"discover:{page}"
        if cache_key not in cache:
            cache[cache_key] = fetch_json(DISCOVER_URL.format(key=key, page=page))["results"]
            time.sleep(0.05)
        if not cache[cache_key]:
            return
        yield from cache[cache_key]


def tmdb_runtime(film_id, key, cache):
    """Runtime in minutes from TMDB (None if unknown). One request per film, cached."""
    cache_key = f"runtime:{film_id}"
    if cache_key not in cache:
        details = fetch_json(DETAILS_URL.format(id=film_id, key=key))
        cache[cache_key] = (details or {}).get("runtime")
        time.sleep(0.03)
    return cache[cache_key]


def load_exclude_ids():
    """TMDB ids listed in scripts/exclude.txt (one per line, # comments)."""
    ids = set()
    if EXCLUDE_PATH.exists():
        for line in EXCLUDE_PATH.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line.isdigit():
                ids.add(int(line))
    return ids


def load_extra_ratings():
    """Rows from scripts/extra_ratings.csv: title, year, rating[, tmdb_id]."""
    if not EXTRA_PATH.exists():
        return []
    rows = []
    with open(EXTRA_PATH, newline="", encoding="utf-8-sig") as f:
        for n, row in enumerate(csv.DictReader(f), start=2):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            rating, year = parse_rating(row.get("rating")), parse_year(row.get("year"))
            if not row.get("title") or rating is None or year is None:
                print(f"  extra_ratings.csv line {n}: needs a title, year and rating out of 5 - skipped")
                continue
            tmdb_id = row.get("tmdb_id", "")
            rows.append({"title": row["title"], "year": year, "rating": rating,
                         "tmdb_id": int(tmdb_id) if tmdb_id.isdigit() else None})
    return rows


def find_tmdb_film(extra, key, cache):
    """TMDB details for a hand-added film: by tmdb_id if given, else search title + year."""
    if extra["tmdb_id"]:
        cache_key = f"movie:{extra['tmdb_id']}"
        if cache_key not in cache:
            cache[cache_key] = fetch_json(MOVIE_URL.format(id=extra["tmdb_id"], key=key))
        return cache[cache_key]
    cache_key = f"search:{normalise(extra['title'])}:{extra['year']}"
    if cache_key not in cache:
        query = urllib.parse.quote(extra["title"])
        cache[cache_key] = fetch_json(SEARCH_URL.format(key=key, query=query, year=extra["year"])).get("results", [])
        time.sleep(0.05)
    results = cache[cache_key]
    wanted = normalise(extra["title"])
    exact = [r for r in results if wanted in (normalise(r.get("title", "")), normalise(r.get("original_title", "")))]
    pool = exact or results
    return max(pool, key=lambda r: r.get("vote_count") or 0) if pool else None


def parse_genre_ids(text):
    return {int(g) for g in text.replace(" ", "").split(",") if g.isdigit()}


# ---------- Main ----------
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("letterboxd_jsonl", help="full_dump.jsonl from pkchwy/letterboxd-all-movie-data")
    p.add_argument("--top", type=int, default=5000, help="how many of the most-voted films to keep")
    p.add_argument("--keep-from-year", type=int, default=None, help="also keep films from this year onwards within --pool")
    p.add_argument("--pool", type=int, default=5000, help="matched films considered for --keep-from-year")
    p.add_argument("--exclude-genres", default="99,10770", help='TMDB genre ids to leave out; "" keeps all')
    p.add_argument("--min-runtime", type=int, default=40, help="leave out films shorter than this (minutes); 0 = off")
    p.add_argument("--out", default=str(ROOT / "data" / "films.json"))
    args = p.parse_args()

    key = os.environ.get("TMDB_API_KEY")
    if not key:
        sys.exit("Set the TMDB_API_KEY environment variable first (see the top of this file).")

    index = load_letterboxd(args.letterboxd_jsonl)

    cache = load_cache()
    exclude_genres = parse_genre_ids(args.exclude_genres)
    exclude_ids = load_exclude_ids()
    target = max(args.top, args.pool) if args.keep_from_year else args.top
    kept, checked, seen, shorts = [], 0, set(), []
    excluded = {"genre": [], "list": []}
    try:
        for film in tmdb_most_voted(key, cache):
            if len(kept) >= target:
                break
            if film["id"] in seen or not film.get("poster_path"):
                continue
            seen.add(film["id"])
            checked += 1
            if film["id"] in exclude_ids:
                excluded["list"].append(film["title"])
                continue
            bad_genres = exclude_genres & set(film.get("genre_ids") or [])
            if bad_genres:
                names = "/".join(GENRE_NAMES.get(g, str(g)) for g in sorted(bad_genres))
                excluded["genre"].append(f'{film["title"]} ({names})')
                continue
            match = find_rating(index, film)
            if match and args.min_runtime:
                runtime = tmdb_runtime(film["id"], key, cache)
                if runtime and runtime < args.min_runtime:   # unknown runtime (0/None) is kept
                    shorts.append(f'{film["title"]} ({runtime} min)')
                    match = None
            if match:
                kept.append({
                    "tmdb_id": film["id"],
                    "title": film["title"],
                    "year": parse_year(film.get("release_date")),
                    "rating": round(match["rating"], 2),
                    "tmdb_votes": film.get("vote_count"),
                    "poster_path": film["poster_path"],
                    "letterboxd_url": match["url"],
                })
            if checked % 500 == 0:
                print(f"  checked {checked:,} TMDB films, matched {len(kept):,}")
                CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")   # save progress
    finally:
        CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")

    print(f"Matched {len(kept):,} of {checked:,} TMDB films ({len(kept) / max(checked, 1):.0%})")
    if excluded["genre"]:
        print(f"Left out {len(excluded['genre'])} by genre, e.g. {', '.join(excluded['genre'][:8])}")
    if excluded["list"]:
        print(f"Left out {len(excluded['list'])} from exclude.txt: {', '.join(excluded['list'])}")

    # kept is in vote order: take the top N, plus later films from --keep-from-year on
    if args.keep_from_year:
        extra = [f for f in kept[args.top:] if f["year"] and f["year"] >= args.keep_from_year]
        kept = kept[:args.top] + extra
        print(f"Kept the top {min(args.top, len(kept)):,} plus {len(extra):,} more from {args.keep_from_year} onwards = {len(kept):,} films")
    if shorts:
        print(f"Left out {len(shorts)} short films, e.g. {', '.join(shorts[:8])}")

    # Hand-added films from extra_ratings.csv
    extras = load_extra_ratings()
    if extras:
        by_id = {f["tmdb_id"]: f for f in kept}
        added, updated, missing = 0, 0, []
        try:
            for extra in extras:
                info = find_tmdb_film(extra, key, cache)
                if not info or not info.get("poster_path"):
                    missing.append(f'{extra["title"]} ({extra["year"]})')
                    continue
                if info["id"] in by_id:                      # already in the list: use the new rating
                    by_id[info["id"]]["rating"] = round(extra["rating"], 2)
                    updated += 1
                    continue
                film = {
                    "tmdb_id": info["id"],
                    "title": info.get("title") or extra["title"],
                    "year": parse_year(info.get("release_date")) or extra["year"],
                    "rating": round(extra["rating"], 2),
                    "tmdb_votes": info.get("vote_count"),
                    "poster_path": info["poster_path"],
                    "letterboxd_url": None,
                }
                kept.append(film)
                by_id[info["id"]] = film
                added += 1
        finally:
            CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")
        print(f"extra_ratings.csv: added {added}, updated {updated} existing")
        if missing:
            print(f"  Couldn't find on TMDB (check title/year, or add a tmdb_id): {', '.join(missing)}")
    if len(kept) < args.top:
        print(f"WARNING: only {len(kept):,} films kept, fewer than --top {args.top}.")

    # Stable order (by TMDB id) so the daily picks don't shift with vote counts
    kept.sort(key=lambda f: f["tmdb_id"])
    out = {"sample": False, "count": len(kept), "films": kept}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {len(kept):,} films to {args.out}")


if __name__ == "__main__":
    main()
