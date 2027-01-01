# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.0] - 2027-01-01

Full-stack review remediation (2026-12-29–30): correctness
fixes, hardening, and test-suite growth across the scraper, viewer, and
recommender. Thematic summary — see `git log` for per-commit detail.

### Added

- A favicon (a shirt in the app's accent color), which also silences the
  browser's automatic `/favicon.ico` request that 404'd on every page load.

### Fixed

- "New in the last 24 hours / 7 days" counts no longer include listings from
  before the cutoff — timestamps are compared as real times, not text.
- Scraping and AI scoring no longer hold the database open for minutes at a
  time: downloads happen before the write transaction and each scored listing
  commits immediately, so the viewer stays responsive and a mid-run crash
  keeps the work already done.
- A fresh install no longer fails the listings API with a server error (the
  score columns are created at startup), and the recommender's empty-database
  path returns a clean error instead of crashing.
- Recommend-run progress messages label the actual phase (profile build vs.
  scoring) instead of guessing from counters; the score limit is validated
  (1–500) instead of passing through to SQL.
- The Poshmark save button reports "may still complete" on timeout instead of
  a flat failure.
- Deep links to a listing outside the loaded page explain themselves instead
  of silently doing nothing; the grid deduplicates listings that a scrape
  inserted mid-scroll.
- Scraper logs and debug artifacts are written under `data/` regardless of
  the working directory, and the scraper's log file receives output again
  (a module-level logging call was stealing the root logger's handlers).
- Both command-line tools reject `--limit` values below 1 instead of
  silently treating 0 as "everything".
- AI scores are clamped to a valid range, and a malformed model response
  (out-of-range, not-a-number, or a missing reason) no longer corrupts a
  listing's score.
- The local AI model is unloaded after every recommendation run — including
  early exits and the command-line path — instead of lingering in memory.
- A listing both saved and downvoted now counts only as downvoted when the
  taste profile is built.
- The "unscored" count matches what the scorer actually targets: downvoted
  listings it will skip are no longer counted.
- Clicking Recommend while a run is in progress is rejected up front instead
  of racing to start a second run.
- Opening a listing only follows poshmark.com links — a few legacy rows point
  at the App Store; those now show a warning instead of navigating away.
- A hand-edited `settings.json` can no longer break the app: values are
  type-checked when settings load, and a bad one falls back to the default
  with a logged warning — the string `"false"` no longer silently enables a
  flag, and a wrong-length jitter no longer crashes the scheduler.
- A deep link to a listing that isn't loaded keeps its URL, so the id can be
  copied and retried after more results load (the warning toast still
  explains the miss).

### Changed

- All three Playwright users (scrape, backfill, Poshmark save) share one
  browser fingerprint (user agent, viewport, locale, timezone, stealth);
  backfill now honors the headless setting.
- One shared database connection helper (write-ahead logging + a 15-second
  busy timeout) replaces four drifted copies.
- Analytics honors the RECOMMEND_THRESHOLD and SCRAPE_INTERVAL_HOURS
  settings instead of hardcoding 7 and reading the interval at import.
- The settings test suite runs against a temporary file instead of the real
  `data/settings.json`.
- Analytics charts are served from the app itself: Chart.js is vendored, so
  the viewer no longer depends on a public CDN.
- Grid card buttons and notes use delegated event handlers instead of
  per-card inline handlers; listing image URLs and the recommend threshold
  are escaped or safely injected into the page.
- The scraper's per-run debug HTML dump is gated behind a new
  `DEBUG_ARTIFACTS` setting (off by default).
- Failure logging is more useful: systemic failures record full tracebacks,
  per-item failures name the exception type, and a silent cache-read
  fallback now leaves a debug trace.
- The codebase passes `ruff` with zero findings.

## [1.1.0] - 2026-12-21

### Added

- Loading indicator on the Analytics panel: a spinner and message show during
  slow loads, and a failed request now reports an error instead of leaving the
  panel blank.
- `F` keyboard shortcut toggles grid mode / focus mode (shown in the shortcut
  bar).

### Changed

- Bayesian-blocks binning is ~24x faster: ~21.5s → ~0.9s cold on 3,100
  listings (~0.04s cached), with identical output.
- Viewer cleanup: a chart variable declaration moved above its first use, and
  a redundant stats refresh on mode toggle removed.

### Fixed

- Chart tooltips are legible in both themes: fixed dark palette in light and
  dark mode, and switching themes re-renders charts instead of leaving stale
  colors behind.

### Docs

- Corrected the Analytics cache TTL (`SCRAPE_INTERVAL_HOURS`, default 4h) and
  filled README gaps (N shortcut, Analytics feature row, architecture tree).

## [1.0.0] - 2026-07-25

### Added

- Initial release: Poshmark search scraper with Playwright automation, SQLite
  storage with image downloads, Flask viewer with filters, focus mode, and
  dark mode, Ollama-powered AI recommender, automatic detail-page backfill,
  and scheduled scraping.

[1.2.0]: https://github.com/carsonjbryant/posh_monitor/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/carsonjbryant/posh_monitor/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/carsonjbryant/posh_monitor/releases/tag/v1.0.0
