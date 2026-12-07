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

Options:  --top 5000          how many films to keep
          --min-runtime 40    leave out films shorter than this many minutes
                              (shorts); 0 turns the check off
          --out FILE          where to write (default data/films.json)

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
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = Path(__file__).resolve().parent / "tmdb_cache.json"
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


# ---------- Main ----------
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("letterboxd_jsonl", help="full_dump.jsonl from pkchwy/letterboxd-all-movie-data")
    p.add_argument("--top", type=int, default=5000)
    p.add_argument("--min-runtime", type=int, default=40, help="leave out films shorter than this (minutes); 0 = off")
    p.add_argument("--out", default=str(ROOT / "data" / "films.json"))
    args = p.parse_args()

    key = os.environ.get("TMDB_API_KEY")
    if not key:
        sys.exit("Set the TMDB_API_KEY environment variable first (see the top of this file).")

    index = load_letterboxd(args.letterboxd_jsonl)

    cache = load_cache()
    kept, checked, seen, shorts = [], 0, set(), []
    try:
        for film in tmdb_most_voted(key, cache):
            if len(kept) >= args.top:
                break
            if film["id"] in seen or not film.get("poster_path"):
                continue
            seen.add(film["id"])
            checked += 1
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
    if shorts:
        print(f"Left out {len(shorts)} short films, e.g. {', '.join(shorts[:8])}")
    if len(kept) < args.top:
        print(f"WARNING: only {len(kept):,} films matched, fewer than --top {args.top}.")

    # Stable order (by TMDB id) so the daily picks don't shift with vote counts
    kept.sort(key=lambda f: f["tmdb_id"])
    out = {"sample": False, "count": len(kept), "films": kept}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {len(kept):,} films to {args.out}")


if __name__ == "__main__":
    main()
