/* Not Your Rating — daily Letterboxd rating guessing game
 *
 * Daily mode: everyone gets the same 5 films each day. The UTC date (GMT) is
 * turned into a seed, and a seeded random number generator picks the films
 * from films.json. No server needed.
 *
 * Infinite mode: after the daily game, play extra rounds of 5 random films.
 * Infinite rounds are never saved, so they can't overwrite the daily result.
 */

// ---------- Config ----------
const FILMS_URL = 'data/films.json';
const FILMS_PER_ROUND = 5;
const LAUNCH_DATE = '2026-12-03';            // puzzle #1 (YYYY-MM-DD, UTC)
const POSTER_BASE = 'https://image.tmdb.org/t/p/w500';
const STORAGE_KEY = 'nyr-progress';
const SEED_SALT = 'not-your-rating';          // change to reshuffle every future day

const GREY = [0x44, 0x55, 0x66];              // empty Letterboxd star
const GREEN = [0x00, 0xe0, 0x54];             // Letterboxd green

// ---------- Elements ----------
const $ = (id) => document.getElementById(id);
const el = {
  loading: $('loading'), error: $('error'), errorMessage: $('error-message'),
  game: $('game'), results: $('results'),
  puzzleNumber: $('puzzle-number'), sampleBadge: $('sample-badge'),
  progress: $('progress'), title: $('film-title'), year: $('film-year'),
  poster: $('poster'), posterFallback: $('poster-fallback'),
  slider: $('slider'), guessNumber: $('guess-number'),
  submit: $('submit-guess'),
  dialog: $('result-dialog'), dialogOff: $('dialog-off'), dialogDetail: $('dialog-detail'), dialogNext: $('dialog-next'),
  resultsHeading: $('results-heading'), totalOff: $('total-off'), resultsGrid: $('results-grid'),
  countdown: $('countdown'), infiniteBtn: $('infinite-btn'), dailyBtn: $('daily-btn'), infiniteHint: $('infinite-hint'),
};

// ---------- State ----------
let allFilms = [];
let dailyFilms = [];
let mode = 'daily';        // 'daily' | 'infinite'
let roundFilms = [];       // the 5 films being played right now
let guesses = [];          // guesses for roundFilms, in order
let infiniteRounds = 0;
let countdownTimer = null;
const today = utcDateKey(new Date());

// ---------- Date helpers (all UTC = GMT) ----------
function utcDateKey(date) {
  return date.toISOString().slice(0, 10);   // "YYYY-MM-DD"
}

function puzzleNumber(dateKey) {
  const ms = Date.parse(dateKey + 'T00:00:00Z') - Date.parse(LAUNCH_DATE + 'T00:00:00Z');
  return Math.floor(ms / 86400000) + 1;
}

function msUntilNextUtcMidnight() {
  const now = new Date();
  const next = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1);
  return next - now.getTime();
}

// ---------- Film selection ----------
// FNV-1a string hash -> 32-bit seed
function hashString(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

// mulberry32: small, fast seeded PRNG returning [0, 1)
function mulberry32(seed) {
  return function () {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Pick `count` different films using the given random function
function pickFilms(films, rand, exclude = new Set()) {
  const chosen = new Set();
  const count = Math.min(FILMS_PER_ROUND, films.length - exclude.size);
  while (chosen.size < count) {
    const i = Math.floor(rand() * films.length);
    if (!exclude.has(i)) chosen.add(i);
  }
  return [...chosen].map((i) => films[i]);
}

// Same 5 films for everyone on a given day
function pickDailyFilms(films, dateKey) {
  return pickFilms(films, mulberry32(hashString(SEED_SALT + ':' + dateKey)));
}

// Personal random 5, never including today's daily films
function pickInfiniteFilms() {
  const dailyIndexes = new Set(dailyFilms.map((f) => allFilms.indexOf(f)));
  return pickFilms(allFilms, Math.random, dailyIndexes);
}

// ---------- Rating helpers ----------
const round1 = (n) => Math.round(n * 10) / 10;
const fmt = (n) => round1(n).toFixed(1);

// Real rating as Letterboxd displays it (1 decimal place) — used for scoring
const realRating = (film) => round1(film.rating);

function ratingColour(value) {
  // eased so low/mid guesses stay greyer and only near 5 reaches full green
  const t = Math.pow(Math.max(0, Math.min(1, value / 5)), 1.6);
  const [r, g, b] = GREY.map((c, i) => Math.round(c + (GREEN[i] - c) * t));
  return `rgb(${r}, ${g}, ${b})`;
}

function starHtml(value) {
  return `<span class="num" style="color:${ratingColour(value)}">${fmt(value)}</span><span class="star" style="color:${ratingColour(value)}">★</span>`;
}

// ---------- Saved daily progress (localStorage) ----------
function loadProgress() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY));
    if (saved && saved.date === today && Array.isArray(saved.guesses)) return saved.guesses;
  } catch (e) { /* storage unavailable or corrupt: start fresh */ }
  return [];
}

function saveProgress() {
  if (mode !== 'daily') return;               // infinite rounds are never saved
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ date: today, guesses }));
  } catch (e) { /* ignore: game still works, just won't resume */ }
}

// ---------- Screens ----------
function show(section) {
  for (const s of [el.loading, el.error, el.game, el.results]) s.hidden = s !== section;
  document.body.classList.toggle('results-mode', section === el.results);  // wider layout
}

function showError(message) {
  el.errorMessage.textContent = message;
  show(el.error);
}

function updateHeaderMeta() {
  el.puzzleNumber.textContent = mode === 'daily'
    ? `#${puzzleNumber(today)} · ${today}`
    : `∞ Infinite · round ${infiniteRounds}`;
}

// ---------- Poster loading ----------
function setPoster(img, fallback, film) {
  return new Promise((resolve) => {
    const useFallback = () => {
      img.hidden = true;
      fallback.hidden = false;
      fallback.textContent = film.title;
      resolve();
    };
    if (!film.poster_path) return useFallback();
    img.hidden = false;
    fallback.hidden = true;
    img.alt = `Poster for ${film.title} (${film.year})`;
    img.onload = () => resolve();
    img.onerror = useFallback;
    img.src = POSTER_BASE + film.poster_path;
  });
}

// ---------- Guessing ----------
function updateSlider() {
  const value = Number(el.slider.value);
  const colour = ratingColour(value);
  document.documentElement.style.setProperty('--guess-colour', colour);
  el.slider.style.setProperty('--fill', (value / 5) * 100 + '%');
  el.guessNumber.textContent = fmt(value);
}

async function showFilm(index) {
  const film = roundFilms[index];
  show(el.loading);
  window.scrollTo(0, 0);

  el.progress.textContent = `Film ${index + 1} of ${roundFilms.length}`;
  el.title.textContent = film.title;
  el.year.textContent = film.year ? `(${film.year})` : '';
  el.slider.value = 2.5;
  updateSlider();

  await setPoster(el.poster, el.posterFallback, film);
  show(el.game);
  el.slider.focus({ preventScroll: true });
}

function submitGuess() {
  const film = roundFilms[guesses.length];
  const guess = round1(Number(el.slider.value));
  const real = realRating(film);
  const off = round1(Math.abs(guess - real));

  guesses.push(guess);
  saveProgress();

  el.dialogOff.innerHTML = `${fmt(off)}<span class="star">★</span> off`;
  el.dialogDetail.innerHTML = `You guessed ${starHtml(guess)}<br>Letterboxd average ${starHtml(real)}`;
  el.dialogNext.textContent = guesses.length === roundFilms.length ? 'Results' : 'Next';
  el.dialog.showModal();
}

function nextFromDialog() {
  el.dialog.close();
  if (guesses.length >= roundFilms.length) showResults();
  else showFilm(guesses.length);
}

// ---------- Modes ----------
function startInfinite() {
  mode = 'infinite';
  infiniteRounds += 1;
  roundFilms = pickInfiniteFilms();
  guesses = [];
  updateHeaderMeta();
  showFilm(0);
}

function backToDaily() {
  mode = 'daily';
  roundFilms = dailyFilms;
  guesses = loadProgress();
  updateHeaderMeta();
  showResults();
}

// ---------- Results ----------
function showResults() {
  let total = 0;
  el.resultsGrid.innerHTML = '';

  roundFilms.forEach((film, i) => {
    const guess = guesses[i];
    const real = realRating(film);
    const off = round1(Math.abs(guess - real));
    total += off;

    const li = document.createElement('li');
    li.className = 'result-card';
    li.innerHTML = `
      <div class="poster-frame"><img alt=""><div class="poster-fallback" hidden></div></div>
      <div class="result-info">
        <p class="result-title" title="${escapeHtml(film.title)}">${escapeHtml(film.title)} <span class="result-year">${film.year || ''}</span></p>
        <div class="result-ratings">
          <p class="result-line"><span class="label">You</span> ${starHtml(guess)}</p>
          <p class="result-line"><span class="label">Real</span> ${starHtml(real)}</p>
        </div>
        <p class="result-off">${fmt(off)}★ off</p>
      </div>`;
    setPoster(li.querySelector('img'), li.querySelector('.poster-fallback'), film);
    el.resultsGrid.appendChild(li);
  });

  const isDaily = mode === 'daily';
  el.resultsHeading.textContent = isDaily ? "Today's results" : `Infinite round ${infiniteRounds}`;
  el.totalOff.innerHTML = `Total: <strong>${fmt(total)}★ off</strong>`;
  el.infiniteBtn.textContent = isDaily ? '∞ Infinite' : '∞ Play again';
  el.dailyBtn.hidden = isDaily;
  el.infiniteHint.hidden = !isDaily;

  show(el.results);
  window.scrollTo(0, 0);
  startCountdown();
}

function startCountdown() {
  if (countdownTimer) return;                 // only ever one timer running
  const tick = () => {
    const ms = msUntilNextUtcMidnight();
    if (ms <= 1000 && mode === 'daily' && !el.results.hidden) {
      location.reload();                      // new day: load the new daily films
      return;
    }
    const s = Math.floor(ms / 1000);
    const hh = String(Math.floor(s / 3600)).padStart(2, '0');
    const mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0');
    const ss = String(s % 60).padStart(2, '0');
    el.countdown.textContent = `${hh}:${mm}:${ss}`;
  };
  tick();
  countdownTimer = setInterval(tick, 1000);
}

function escapeHtml(str) {
  return String(str).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// ---------- Start ----------
async function init() {
  updateHeaderMeta();

  let data;
  try {
    const res = await fetch(FILMS_URL);
    if (!res.ok) throw new Error(res.status);
    data = await res.json();
  } catch (e) {
    showError("Couldn't load today's films. Please try again later.");
    return;
  }

  allFilms = Array.isArray(data) ? data : data.films;
  if (!allFilms || allFilms.length < FILMS_PER_ROUND * 2) {
    showError('Not enough films in the film list.');
    return;
  }
  el.sampleBadge.hidden = !data.sample;

  dailyFilms = pickDailyFilms(allFilms, today);
  roundFilms = dailyFilms;
  guesses = loadProgress();

  if (guesses.length >= roundFilms.length) showResults();
  else showFilm(guesses.length);
}

el.slider.addEventListener('input', updateSlider);
el.submit.addEventListener('click', submitGuess);
el.dialogNext.addEventListener('click', nextFromDialog);
el.infiniteBtn.addEventListener('click', startInfinite);
el.dailyBtn.addEventListener('click', backToDaily);
// Esc must not skip past the dialog without moving on
el.dialog.addEventListener('cancel', (e) => { e.preventDefault(); nextFromDialog(); });

init();
