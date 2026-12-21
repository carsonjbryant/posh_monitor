# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
