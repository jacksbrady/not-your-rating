# Not Your Rating

A daily web game: guess the average Letterboxd rating of five films. Everyone gets the same five films each day, and they change at midnight GMT. After the daily round, Infinite mode lets you keep playing with your own random five films.

Plain HTML, CSS and JavaScript with no build step.

## How it works
- **Daily films:** the date (UTC/GMT) is turned into a seed that picks five films from `data/films.json`, so every player gets the same films without a server.
- **Infinite mode:** random rounds of five, never including that day's daily films. Infinite rounds aren't saved, so they can't overwrite the daily result.
- **Saving:** daily progress is kept in the browser's localStorage, so refreshing mid-game resumes where you left off.
- **Scoring:** each guess is compared with the Letterboxd average rounded to one decimal place, and the results page shows the total stars off.

## Run locally
The page loads `data/films.json` with fetch, so it must be served rather than opened as a file:

    python -m http.server 8000

Then open http://localhost:8000. To try it on a phone on the same Wi-Fi, add `--bind 0.0.0.0` and open `http://<your PC's IP>:8000`.

## Film data
`data/films.json` holds 5,000 films: TMDB's most-voted feature films, each matched to its Letterboxd average rating. Each entry has the TMDB id, title, year, Letterboxd rating, TMDB vote count, poster path and Letterboxd URL.

To rebuild it:

1. Get a free TMDB API key (themoviedb.org > Settings > API).
2. Download `full_dump.jsonl` (about 1.1 GB) from the Hugging Face dataset `pkchwy/letterboxd-all-movie-data` (Files tab). Don't commit it.
3. Run `python scripts/build_films.py path/to/full_dump.jsonl` with `TMDB_API_KEY` set (see the top of the script for options).

The script:
- matches films by title and year (allowing a year either side), and picks the more popular film when two share a title;
- leaves out short films under 40 minutes (`--min-runtime`);
- caches TMDB responses in `scripts/tmdb_cache.json`, so a re-run is quick.

Some popular films (e.g. Deadpool, Iron Man) aren't in the Letterboxd dataset, so they can't be included.

**Deploy rebuilds just after midnight GMT:** the daily picks depend on the order of `films.json`, so adding or removing films changes which films each day gets. Past and future days don't matter, but an update in the middle of the day would change that day's films for players who haven't played yet, and mis-score the saved results of those who have.


## Credits
Film data and posters from [TMDB](https://www.themoviedb.org/). This product uses the TMDB API but is not endorsed or certified by TMDB. Ratings from Letterboxd via the `pkchwy/letterboxd-all-movie-data` dataset. Not affiliated with Letterboxd.
