# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Full-stack review follow-ups (branch `review`, 2026-12-29): thirteen fix
commits covering correctness bugs, consistency fixes, and test-suite safety.
Thematic summary — see `git log` for per-commit detail.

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

[1.1.0]: https://github.com/carsonjbryant/posh_monitor/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/carsonjbryant/posh_monitor/releases/tag/v1.0.0
