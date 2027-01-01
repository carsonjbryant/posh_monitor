# Review Findings & Fix Proposal

> **Status:** All phases implemented 2026-12-29–30 on branch `review` (test suite grown 22 → 76; ruff clean at 0 findings — the deferred judgment calls were resolved under 5.11 the same day). Phase 2/3 claims were re-verified against HEAD on 2026-12-29 (six Phase 2 items reproduced at runtime; all fourteen Phase 3 items re-audited); Phase 4/5 were re-audited the same day before implementation.
> **Baseline:** branch `review` cut from `main` @ `6b94d47` ("docs: add CHANGELOG.md with 1.0.0 and 1.1.0 entries").
> **Review scope:** full stack (47 tracked files, ~3,700 LOC Python + ~2,600 LOC frontend + docs), 2026-12-29.
> **Evidence key:** ✅ = runtime-proven against scratch DB copies / live processes · 👁 = code-read finding · 📚 = docs audit (claims re-verified against code).
> **Test baseline:** existing suite green (22/22, `tests/test_settings.py` + `tests/test_settings_routes.py`), 0.43s.

---

## Phase 1 — Critical & high-value small fixes

These are small, low-risk, and each removes a user-visible failure.

### 1.1 Recommender error path crashes with `UnboundLocalError` ✅ — `recommender.py`

**Problem (double defect, one root cause — missing `global`):**

- `run_recommender()` assigns `_last_build_error = None` at line 587, making the name *local* to that function. The read at line 586 (`error_msg = _last_build_error or ...`) therefore raises `UnboundLocalError` whenever `build_taste_profile` returns `{}`. Proven: the "no saved listings" / "Ollama down" path ends in a traceback instead of `{"ok": False, "error": ...}` — CLI shows a raw traceback, viewer shows `cannot access local variable '_last_build_error'...` instead of the real reason.
- `build_taste_profile()` assigns `_last_build_error` four times (lines 241, 248, 330, 335) without `global` — those assignments are locals too, so the error messages never propagate to `run_recommender` even if the crash is fixed.

**Fix:** declare `global _last_build_error` in both functions (or better: have `build_taste_profile` return `(profile, error)` and drop the module-level mutable entirely — cleaner, but the one-line `global` fix is acceptable).

**Verify:** `python recommender.py` with zero saved listings → clean `{"ok": False, "error": "no saved listings found..."}`, no traceback. Viewer `/api/recommend` status shows the real error string.

### 1.2 Fresh install: viewer 500s until the recommender happens to run ✅ — `viewer.py`

**Problem:** `viewer.main()` calls `init_db()` + `_ensure_review_columns()` but never `_ensure_score_columns()` (only `recommender.run_recommender` adds `score`/`score_reason`). On a fresh DB, `/api/listings` and `/api/stats` reference `score` → `OperationalError: no such column: score` → both endpoints 500. Following the README quick start (main.py → viewer.py) yields a broken first load. Schema ownership is scattered across three modules with no single authority.

**Fix:** call `_ensure_score_columns()` from `viewer.main()` (import from `recommender`). Optionally, longer-term, consolidate all `ALTER TABLE` migrations into one `storage.init_db()` pass.

**Verify:** delete a scratch DB, run `init_db()` + viewer startup, `GET /api/listings` returns 200.

### 1.3 Every Ctrl-C in `main.py` ends in a traceback + non-zero exit ✅ — `main.py`, `scheduler.py`

**Problem (both paths proven):**

- Scheduler running → signal handler calls `stop()` (shutdown #1); `sys.exit(0)` raises `SystemExit`, which `scheduler.start()`'s `except` loop catches and treats as another shutdown → shutdown #2 → `SchedulerNotRunningError`.
- Ctrl-C during the immediate scrape or `--once` → `stop()` on a never-started scheduler → same exception, raised inside the signal handler.

The "graceful shutdown" that CLAUDE.md advertises exits dirty.

**Fix:** make `stop()` idempotent — guard with `if scheduler and scheduler.running: scheduler.shutdown(...)`, and don't re-shutdown after `SystemExit`.

**Verify:** run `python main.py --schedule`, Ctrl-C → clean exit, no traceback, exit code 0. Same during `--once`.

---

## Phase 2 — Correctness bugs with real-world impact

**Re-verification pass (2026-12-29):** items 2.1, 2.2, 2.3, 2.6 (SQL half), 2.7, and 2.8 were reproduced at runtime on scratch copies against current HEAD; repro scripts live in `.scratch/repro_*.py` (transient, gitignored — delete after review). 2.4 was already fixed earlier the same day (`b7f4553`); 2.5 remains code-read only (needs a browser harness).

### 2.1 `since` filter and "Today" stat compare mismatched timestamp formats ✅ — `routes/listings.py:53-55`, `routes/analytics.py:42`

**Problem:** `scraped_at` is stored as ISO-8601 with `T` and offset (`2026-04-19T22:40:28.400393+00:00`, verified in the live DB), but SQLite's `datetime('now','-1 day')` produces `2026-12-28 17:33:00` (space separator). Lexicographic comparison: at the boundary date `'T'` (0x54) sorts above any digit/space, so **every listing scraped on the cutoff date passes regardless of time**. Proven: a listing from 7.5h *before* the cutoff passes the "24 hours" filter. Affects `since=1d/7d` and `new_today`.

**Fix options (pick one):**

- Normalize the cutoff to ISO form: pass `datetime.now(timezone.utc).isoformat()` from Python instead of SQLite's `datetime('now', ...)` — smallest change, keeps string comparison but makes formats match lexicographically for same-offset values (caveat: `+00:00` suffix vs bare cutoff; compare on the first 19 chars, or strip the suffix from stored values).
- Store `scraped_at` as `strftime('%Y-%m-%d %H:%M:%S')` UTC going forward + a one-time `UPDATE` migration for existing rows.
- Compare with `julianday()` on both sides — most robust, slightly more per-row cost.

**Verify:** seed scratch DB with rows at `T10:00` and `T23:59` on the boundary date; `since=1d` at a known cutoff includes/excludes correctly.

**Reproduced 2026-12-29:** scratch DB through the real endpoints — a row stamped `2026-12-28T00:00:01+00:00` (18.5h *before* the cutoff) is returned by `?since=1d` and counted in `new_today`; a `julianday()` comparison excludes it correctly and parses the `+00:00` offset without complaint (supports fix option 3).

**Implemented 2026-12-29** via option 3 (`julianday()` on both sides): `routes/listings.py` + `routes/analytics.py`. No data migration needed — `julianday()` parses the existing stored timestamps directly (offset handling verified). Tests: `tests/test_datetime_filters.py` (3 tests).

### 2.2 Long-held write transactions lock out the viewer ✅ — `storage.py:94-155`, `recommender.py:472-516`

**Problem:**

- `save_listings()` holds one write transaction open across the whole batch, *including* per-listing image downloads (up to `IMAGE_TIMEOUT_S` = 10s each).
- `score_listings()` holds one transaction open across the entire Ollama scoring loop (minutes for a few hundred listings).

No `busy_timeout` tuning anywhere; Python sqlite3's default 5s grace means viewer writes (`/api/review`, downvote) fail with `database is locked` → 500s while a scrape/recommend run is in flight — the normal operating mode.

**Fix:** commit in batches (e.g. every 25 rows) or restructure so network I/O (image downloads, Ollama calls) happens outside any open transaction; optionally raise `PRAGMA busy_timeout` on write-side connections as a second line of defense.

**Verify:** scratch DB + a fake slow image endpoint; issue a viewer-style `UPDATE listings SET reviewed=1` from a second connection mid-batch → no `database is locked`.

**Reproduced 2026-12-29:** real `save_listings()` with 4s fake downloads — a viewer-style `UPDATE` from a second connection fails with `database is locked` at t+10s (write txn held from the first INSERT ~t+4.4s until commit ~t+12.2s, across downloads). The `score_listings()` txn shape (UPDATE → long loop → commit at end) locks out a concurrent writer identically (fails at t+6.5s). Confirms the 5s default grace; no `busy_timeout` is set anywhere in the repo.

**Implemented 2026-12-29:** `save_listings()` downloads images in a first pass *before* the write transaction opens (single short txn for all inserts); `score_listings()` commits after every listing — model calls never run inside an open transaction, and a crash mid-run no longer discards completed scoring. `busy_timeout` tuning deliberately deferred to 3.9 (helper consolidation) — it only masks the problem. Tests: `tests/test_write_lockout.py` (2 tests).

### 2.3 `api_posh_save` blocks up to 30s; late-click race ✅ — `routes/posh.py:61-71`

**Problem:** docstring says "the HTTP response returns immediately" but the handler blocks on `event.wait(timeout=30)`. On timeout it returns an error *while the daemon thread may still click the like button seconds later* — user is told it failed when it succeeded.

**Reproduced 2026-12-29:** real handler with a 31s fake save — the response took 30.0s (not "immediate") and returned `ok=False` / "Timed out waiting for browser.", then the like succeeded 1.0s *after* the response. With real Playwright the gap can be larger.

**Fix:** make the endpoint truly async (return a job id + let `/api/session_status`-style polling report the result), or at minimum fix the docstring and make the timeout path report "still trying" rather than a failure.

**Implemented 2026-12-29** (honest-timeout option — the job-queue redesign was judged more machinery than a single-user local app needs): wait limit extracted to `POSH_SAVE_TIMEOUT_S`; an expired wait now returns `status: "timeout"` with a "may still complete" message instead of claiming failure; docstring corrected; the viewer shows a neutral warning toast for the new status (frontend commit). Tests: `tests/test_posh_save_timeout.py` (2 tests).

### 2.4 cwd-relative file paths 👁 — `main.py:31`, `scraper.py:75,84,107`

**Problem:** `logging.FileHandler("data/monitor.log")` and the debug screenshot/HTML paths are relative to cwd. Running `python main.py` from any other directory crashes at startup (no `data/` there) or scatters debug files. `config.py` already computes absolute paths — the `.ps1` launchers mask this by setting cwd.

**Fix:** use `config.DATA_DIR` (absolute) for the log handler and debug artifacts.

### 2.5 Deep links silently no-op for listings outside the first page 👁 — `app.js:63-73`, `focus.js:171-173`

**Problem:** `/?listing=<id>&mode=focus` → `openInFocus` → `findIndex(...) === -1` → silent `return`, after the URL params were already stripped. A bookmarked/older listing never opens, with no feedback.

**Fix:** fetch the single listing by id from `/api/listings` (or a new `/api/listing/<id>`) when it's not in the loaded page, or show a toast "listing not in current filter results".

**Implemented 2026-12-29** (toast option — fetch-by-id would need a new endpoint or an `id` filter param; noted as a possible future improvement): `openInFocus` shows a warning toast when the listing isn't in the loaded results instead of silently returning. Frontend-only; verified by review + `node --check` (the repo has no JS test setup).

### 2.6 Filter-change race during pagination ✅ (SQL half reproduced) / 👁 (race half) — `app.js:196-231`

**Problem:** `loadListings()` (reset) isn't guarded against an in-flight `loadMoreListings()`; no AbortController/sequence token — out-of-order responses can mix filtered sets. Additionally, OFFSET pagination with `ORDER BY scraped_at DESC` + a scrape landing mid-pagination shifts rows → duplicate cards (no dedup on `allListings.push`). **Reproduced 2026-12-29 (SQL half):** page 1 `[r5, r4]`; after a mid-pagination insert, page 2 is `[r4, r3]` — `r4` duplicated (double card; `app.js:216` pushes with no dedup) and later rows shifted out of the window. The race half stays code-read: no `AbortController` exists anywhere (grep-verified).

**Fix:** sequence-token or AbortController per request generation; dedup by `listing_id` on append.

**Implemented 2026-12-29** (sequence-token variant): request-generation counter drops stale responses; `loadMoreListings` skips its bookkeeping when its page was stale; appends dedup by `listing_id` (offset still counts every row the server returned). **Known limitation:** dedup prevents double cards, but a row that shifts out of the OFFSET window can still be missed until the next full reload — inherent to OFFSET pagination under concurrent writes; keyset pagination would fix both (bigger change, not done). No automated tests (frontend; `node --check` + review).

### 2.7 `/api/recommend` `limit` is unvalidated ✅ — `routes/recommender.py:23`

**Problem:** a string/negative `limit` flows straight into `LIMIT ?` — the only POST endpoint without input validation. **Reproduced 2026-12-29 at the SQL layer:** `"abc"` → `IntegrityError: datatype mismatch` (a 500 once the profile build succeeds); `-5` → every row returned (limit silently ignored); `10**18` → every row, which is harmless (limit larger than the row count). `None` errors at the SQL layer but is **unreachable**: the `if limit:` guard in `_listings_to_score` (`recommender.py:416`, item 3.13) means `None` simply omits the LIMIT clause. Reachable damage: string → 500, negative → unlimited.

**Implemented 2026-12-29**: the route coerces to `int()` (400 response for non-numerics) and clamps to `1..MAX_SCORE_LIMIT` (500). Tests: `tests/test_recommend_route.py` (9 limit tests, faked `run_recommender` — no Ollama, no DB).

**Fix:** coerce + clamp (`int()`, `1..500`, reject non-numeric with 400) — mirror the validators in `routes/settings.py`.

### 2.8 Progress messages mislabel the scoring phase ✅ (route-level repro 2026-12-29 — worse than first described) — `routes/recommender.py:32-42`

**Problem:** the phase heuristic (`current > _last_total`) fails in *both* directions. Reproduced with the real `api_recommend` route + `_progress` closure and a faked `run_recommender` feeding the real call sequence (profile loops verified against `recommender.py:275/295` — they start at `current=1`, with no `current=0` call):

1. The first profile callback fires the *scoring* branch (`1 > 0` — `_last_total` starts absent), so the run opens with "Scoring listing 1 of 12…" while the profile is still being built.
2. The first scoring callback overwrites `_last_total` with the scoring total (e.g. 300), so `current > _last_total` is never true again — the **entire scoring phase** displays "Building taste profile: i/300…", not just the first N listings as originally described here.

Observed: "Scoring listing 1 of 12…" during profile build; "Building taste profile: 1/300…" through "…300/300…" during scoring. `_phase`/`_last_total` also leak into `/api/recommend/status` (5.7).

**Fix:** pass an explicit `phase` string from the callback instead of inferring it from counters.

**Implemented 2026-12-29**: `run_recommender` wraps the caller's callback with an explicit phase ("profile"/"scoring"); the route's `_progress(phase, current, total)` uses the phase instead of guessing; the internal `_phase`/`_last_total` keys are gone, so they no longer leak into `/api/recommend/status` (partial 5.7 — the check-then-act race remains for 5.7). Note: the real profile loop starts at `current=0` (`recommender.py:250`), so the in-the-wild mislabel pattern differs slightly from the repro script's scripted sequence — defect and fix are the same. Tests: `tests/test_recommend_route.py` (1 message test + the pre-existing 409 guard test).

---

## Phase 3 — Consistency fixes (code ↔ code, code ↔ docs)

| # | Item | Where |
|---|------|-------|
| 3.1 | `RECOMMEND_THRESHOLD` claimed configurable, but "recommended" count hardcodes `7` in SQL and bar colors hardcode `7` in JS (while the threshold *line* uses the setting) | `routes/analytics.py:164`, `static/js/analytics.js:190` vs `:207`; README:162 |
| 3.2 | Docstring "scores every **unreviewed**, unscored listing" — code checks neither `reviewed` nor all-unscored; downvoted silently excluded | `recommender.py:8` vs `:418` |
| 3.3 | Version: `pyproject.toml`/`uv.lock` say **0.1.0**; CHANGELOG + git tags say **1.1.0** (tags v1.0.0/v1.1.0 verified). Bump metadata to 1.1.0 (or 1.2.0 with these fixes) | `pyproject.toml:3` |
| 3.4 | Dark mode documented as "toggle in settings" — it's a masthead button; settings panel has no such control | README:258-259, CLAUDE.md:212 vs `index.html:47` |
| 3.5 | Bayes cache TTL reads `config.py` at import — ignores a `settings.json` override of `SCRAPE_INTERVAL_HOURS` | `routes/analytics.py:17-18` |
| 3.6 | `save_listings` docstring "patches missing fields on existing ones" — only `image_url`/`local_image`/`description` are patched; title/price/post_url never re-patched (backfill's job) | `storage.py:70-73` vs `:113-121` |
| 3.7 | `DELETE /api/settings` (user-facing "Reset to Defaults") missing from CLAUDE.md's route list | `routes/settings.py:155` |
| 3.8 | `data/settings.json` omitted from both docs' data-directory enumerations | CLAUDE.md:159-166, README:394-403 |
| 3.9 | Four different DB-connect helpers (storage/recommender/viewer_shared/backfill); viewer_shared's lacks the WAL pragma (harmless today — WAL persists in the file — but drift risk). Consolidate into one helper | `storage.py:170`, `recommender.py:85`, `viewer_shared.py:14`, `backfill_images.py:158` |
| 3.10 | `posh.py` hardcodes its own UA string instead of `config.USER_AGENT` | `routes/posh.py:81-86` |
| 3.11 | Backfill launches plain Chromium — no UA, no stealth — unlike `scraper.py`; more bot-block-prone; also hardcodes `headless=True` | `backfill_images.py:186` |
| 3.12 | **Tests write to and unlink the real `data/settings.json`** — passes today only because the file doesn't exist; a user with overrides loses them on `pytest` (an interrupted run leaves it clobbered). Use `monkeypatch`/`tmp_path` | `tests/test_settings.py:33-46` |
| 3.13 | `if limit:` instead of `if limit is not None:` — `--limit 0` silently means "all" | `backfill_images.py:171`, `recommender.py:423` |
| 3.14 | Stale comments: `kde.js:3` ("viewer.py's HTML_TEMPLATE" — doesn't exist); `config.py:62` ("12 is a good balance" — value is 15); `viewer.py:97` ("~3s" — post-optimization ~1s, inside dead `_warm_bayes_cache`); `pyproject.toml:4` placeholder description | verified |

**Re-audited 2026-12-29 against current HEAD (post-fix-commits):** all fourteen items still hold. Table line refs are as of baseline `6b94d47`; items touched by today's fix commits drifted — e.g. 3.2 `_listings_to_score` :418→:392, 3.9 helpers → storage.py:197 / recommender.py:92 / viewer_shared.py:16 / backfill_images.py:165, 3.11 launch :186→:195, 3.13 → backfill_images.py:187 / recommender.py:416, 3.14 viewer.py comment :97→:96. Re-locate by symbol when implementing.

**Implemented 2026-12-29** (four commits, grouped by severity — `recommender.py`/`backfill_images.py`/`storage.py` each carry changes for several items, so file-boundary grouping won over per-item commits):

- **3.12 first** (the test-safety hazard): `tests/test_settings.py` now monkeypatches `settings._SETTINGS_FILE` to a temp path via an `isolated_settings` fixture — five of its tests used to write to — and unlink — the real `data/settings.json`. Verified with a sentinel file: a full suite run leaves it untouched. The vestigial `__main__` block and unused `tempfile` import went away with the rewrite.
- **3.1 + 3.5** (`fix(analytics)`): the recommended-count SQL takes `RECOMMEND_THRESHOLD` as a bound parameter; the `analytics.js` gold-bar coloring uses the `RECOMMEND_THRESHOLD` constant the page already injects; the Bayes cache TTL is read per call via `get_settings()`. Tests: `tests/test_analytics_config.py` (3).
- **3.9 + 3.10 + 3.11 + 3.13** (one consolidation commit): 3.9 — a single `storage.connect()` (Row factory + WAL + a 15s busy timeout, the second line of defense deferred from 2.2); recommender and viewer_shared alias-import it so their call sites are unchanged, backfill uses it directly; dead `DB_PATH` patches cleaned from six test files; `tests/test_db_connect.py` (2) pins the pragmas and the helper identity. 3.13 — both CLIs require `--limit` ≥ 1 (`parser.error`); the library sites use `if limit is not None:` so an explicit 0 does nothing instead of everything; the settings-UI validator stays `min: 1`; tests: `tests/test_limit_validation.py` (3). 3.10 + 3.11 — new `browser.py` with `launch_stealth()`: one fingerprint (config UA, 1440×900 viewport, en-US, America/New_York, context-level stealth) for scraper, backfill, and the posh save; posh's hardcoded UA is gone; backfill now honors the HEADLESS setting and creates its pages from the stealthed context. Verified by a real-browser smoke test reading UA/viewport/timezone/locale back from a page and confirming `navigator.webdriver` is masked.
- **Docs/metadata items** (`docs` commit): 3.2 — the recommender docstring now describes real selection behavior (unscored, non-downvoted, scored once; explicit rescore flags). 3.6 — `save_listings` docstring scoped to what the upsert actually patches (`image_url`/`local_image`/`description`). 3.3 — version aligned to **1.1.0** (the tagged release; a 1.2.0 bump is a merge-time decision, deliberately not made here) and the placeholder pyproject description replaced. 3.4 — dark-mode docs corrected to the ◐ masthead button. 3.7 — `DELETE /api/settings` added to CLAUDE.md's route list. 3.8 — `settings.json` added to both data-directory listings. 3.14 — stale comments fixed: kde.js's served-route description, config.py's "12 is a good balance", and the dead `_warm_bayes_cache` deleted from viewer.py.

---

## Phase 4 — Security hardening (theoretical; data source is Poshmark scraping)

Not exploitable today (listing ids are 24-char hex, verified in the `debug_html.html` fixture; URLs come from poshmark.com), but cheap to close:

- **4.1** `image_url` interpolated unescaped into `<img src="${imgSrc}">` while `title`/`notes`/`size` *are* escaped — attribute-breakout vector if scrape data were ever hostile. Escape or scheme-validate. (`listings.js:47`)
- **4.2** `esc()` (`app.js:321`) doesn't escape `'` — safe for the HTML-attribute contexts it's used in, but the inline `onclick="...('${id}')"` pattern would break on a quote in `listing_id`. Add `'` escaping or move to `addEventListener`/data attributes.
- **4.3** `const RECOMMEND_THRESHOLD = {{ recommend_threshold }};` (`index.html`) — raw Jinja into inline JS; use `| tojson`. Exploit requires hand-editing `settings.json` (local access), and the API validator rejects non-numbers.
- **4.4** `window.open(data.url)` / `linkEl.href = post_url` with no scheme allowlist — `post_url` can come from backfill's `og:url` extraction. Require `https://poshmark.com/` prefix.
- **4.5** Chart.js loaded from public cdnjs — analytics silently breaks offline; minor supply-chain consideration. Vendor it locally if that matters.

**Verified clean (no action):** SQL in `/api/listings` is properly parameterized; sort is whitelist-based (`listings.py:58-66`); `api_review` column whitelist is sound; no injection found in any route; `send_from_directory` guards `/images/`; WAL mode is on in the live DB.

### Phase 4 execution plan & isolated click tour (noted 2026-12-29)

Decisions from the walkthrough:

- **Ordering:** small hardening first — 4.1 + 4.3 + 4.4 in one commit (4.5's
  vendoring joins it or stands alone, per grouping preference). **4.2 goes
  last, as its own commit**: its diff should contain exactly one thing — the
  wiring rewrite — so review and rollback stay clean.
- **4.2 approach: Option B** (data attributes + event delegation). Note the
  original bullet's "add `'` escaping" suggestion is technically
  insufficient: inline `onclick` values are HTML-decoded *before* the JS
  engine compiles them, so `&#39;` becomes a raw `'` again and a quote can
  still end the string early. B removes the class entirely — `data-id`
  values are never parsed as code. Open option: **A2** (parser rejects
  non-24-hex ids at `parser.py:70`, ~3 lines + pytest) as a tiny standalone
  commit or folded into B's as defense-in-depth — undecided.
- **B implementation preconditions:** (1) first map current click behavior
  by reading the full `buildCard` template — today a button click may bubble
  into the card's own `openInFocus` handler; delegation fires only the
  innermost action, a deliberate change to confirm, not discover mid-rewrite;
  (2) the delegated listener registers once at module level (the inverse of
  the 5.3 per-render leak); (3) reproduce the ctrl/meta + non-left-button
  passthrough from `listings.js:46` as ordinary code with `preventDefault()`.

**Verification: manual click tour in a `git worktree` (zero repo diff).**
A second `viewer.py --port 5001` is safe as a *server* but would share
`data/` with the running one — `config.py:9-12` derives all paths from
`__file__` with no override — so tour writes (toggles, notes, focus-mode
auto-mark-reviewed) would land in the real DB, the Save button would reach
the real Poshmark account via the shared session, and the settings page
would write the real `settings.json` the running scraper re-reads each
cycle. Isolation instead:

1. `git worktree add --detach ../poshmark_tour review` — sibling checkout of
   the review tip (the fixed code); the long-running server keeps serving
   old code from the main tree, untouched.
2. `mkdir -p ../poshmark_tour/data`, then copy the DB with SQLite's backup
   API (safe while live processes write; a plain file copy could catch a
   half-written WAL state). The directory must exist first — config only
   auto-creates it when the tour server first imports, which is later:
   `.venv/Scripts/python.exe -c "import sqlite3; s=sqlite3.connect('data/listings.db'); d=sqlite3.connect('../poshmark_tour/data/listings.db'); s.backup(d); d.close(); s.close()"`
3. Share images read-only without duplicating them — a junction:
   `cmd /c mklink /J "C:\git_code\poshmark_tour\data\images" "C:\git_code\poshmark_scraper\data\images"`
4. Deliberately do **not** copy `posh_session.json` — the tour server
   reports no-session, so the Save button cannot touch the real account.
   That is a safety feature for the tour, not a gap.
5. Launch from the worktree directory with the main venv's interpreter:
   `C:/git_code/poshmark_scraper/.venv/Scripts/python.exe viewer.py --port 5001`
   (`sys.path[0]` is the worktree, so this runs review-branch code; the
   worktree gets its own logs, settings.json, and taste profile for free.)
6. Tour coverage: every card button (seen/saved/downvote/open), notes
   textarea, focus-mode navigation + auto-mark-reviewed, deep links,
   ctrl+click and right-click passthrough (B's moved modifier logic),
   pagination scroll + dedup, filter bar, dark mode, analytics render
   (vendored Chart.js must work), posh-save no-session messaging, settings
   page (safe here — writes the worktree's own `settings.json`). Skip ✦
   Recommend unless an Ollama run is wanted (harmless on the copy, but it
   loads the model).
7. Cleanup, in this order: remove the junction first (`cmd /c rmdir
   "C:\git_code\poshmark_tour\data\images"` — removes the link, never the
   target), then `git worktree remove ../poshmark_tour --force` (`--force`
   because `data/` holds the copied DB). The order matters: a recursive
   removal that follows the junction would take the real images with it.

**Safety-review refinements (added 2026-12-29 after re-reviewing the
recipe against the running server):**

- **Port check before launch**: confirm 5001 is free (`netstat -ano |
  findstr :5001`). If something holds it, Flask exits on bind failure —
  harmless, but confusing without checking.
- **Cleanup process identification**: stop the tour server by matching
  `poshmark_tour` in its command line — never by generic `python.exe`
  name. The long-running main.py/viewer.py must stay untouched (the
  never-kill rule applies to cleanup too).
- **Skip ✦ Recommend during the tour.** Code-verified harmless, but
  pointless: no viewer-side code writes `IMAGE_DIR` (viewer.py serves it
  read-only; `recommender.py:103-112` reads images into an in-memory
  buffer for the Ollama vision call; the only image writer is
  `storage._download_image`, reachable only from scraper/backfill paths).
  The real costs are sharing the local Ollama model with any concurrent
  main-viewer run and scoring all ~3,174 copied listings — minutes to
  hours of work a click tour doesn't need.
- **Paranoia check at cleanup**: count image files in the real
  `data/images` before and after teardown (`ls data/images | wc -l`) —
  one command proving the junction teardown never touched the real
  library. This covers the one unverified edge: git's exact Windows
  behavior on reparse points during recursive removal, which is why the
  junction-first order in step 7 is the primary defense, not a
  belt-and-braces one.
- Also verified during the review: the Save button's session check
  (`routes/posh.py:37-38`) returns **before** any Playwright launch, so a
  session-less tour never spawns a browser either. Mid-scrape setup is
  fine — WAL readers never block writers, and the backup API tolerates
  concurrent commits (the snapshot is consistent regardless).

**Implemented 2026-12-29 (4.1, 4.3, 4.4, 4.5 — 4.2/B deferred to its own
commit as planned):**

- 4.1: `<img src>` now interpolates `esc(imgSrc)` (`listings.js`) — the
  attribute-breakout is closed with the escaping tool appropriate for the
  context (no JS-decode trap here, unlike 4.2's onclick pattern).
- 4.3: threshold injected via `| tojson` (`index.html`).
- 4.4: new `safePoshUrl()` allowlist in `app.js` (prefixes
  `https://poshmark.com/` and `https://www.poshmark.com/`), applied at all
  three sites: `openListing` and `focusOpen` toast a warning and log the
  rejected URL to console; the focus-image anchor degrades to a dead `#`
  link (missing post_url keeps its old empty-href behavior). The live DB
  already contained one non-poshmark.com post_url (an apps.apple.com
  app-promo link), so the allowlist meets real data, not hypothetical.
- 4.5: Chart.js 4.4.1 vendored to `static/vendor/chart.umd.min.js`
  (200,807 bytes; version string present; `node --check` clean), template
  tag swapped with a provenance comment; no external `<script>` tags
  remain. Google Fonts (`index.html:7-8`) are still external — surfaced,
  deliberately out of scope.
- Regression tests: `tests/test_index_template.py` (3 tests — tojson
  rendering incl. an override, vendored file actually served, no external
  script tags). Suite 60 → 63.

**4.2 / Option B implemented 2026-12-29 (its own commit, as planned):**

- Scope confirmed by reading: only `buildCard`'s five interpolated
  handlers embedded data. The ~15 inline `onclick`s in `index.html` are
  constant calls (no data interpolation) and were deliberately left
  alone; the focus-image anchor's modifier pattern (`index.html:162-163`)
  calls a constant `focusOpen()` — also out of scope.
- Bubbling check (precondition 1): the action buttons and textarea are
  *siblings* of the image anchor, not children — button clicks never
  reached the anchor's `openInFocus` handler, so delegation changes no
  overlap semantics. The anchor's own ctrl/meta + non-left-button
  passthrough was the only behavior to mirror.
- Template: handlers replaced with `data-action` / `data-focus-link` /
  `data-note` attributes; `esc()` still guards the one remaining HTML
  context (the deep-link href); the misleading comment claiming esc()
  was safe "in JS strings" is corrected.
- Two listeners on the stable `#grid` container, registered once at
  module load (precondition 2 — `renderGrid` only replaces the
  container's contents); passthrough mirrored with `preventDefault()`
  (precondition 3). Handlers now receive the raw id from
  `card.dataset.id` — identical to before for hex ids, strictly more
  correct for the `fetch`/`find` calls they feed.
- Verified: `node --check` clean (it caught one stray brace introduced
  mid-edit), zero `onclick=`/`onchange=` left in `listings.js`, suite
  63/63. **The manual click tour (worktree recipe above) is the
  remaining Phase 4 verification step.**

**Click tour executed and passed 2026-12-30** (worktree recipe above;
cleanup ran in the recorded order):

- Manual tour: checklist passed, including the 4.4 allowlist toast on
  the three "POSH MARKETS" App Store redirect rows and the deep-link
  URL cleanup (params consumed, address bar tidied — intentional,
  `app.js:69-72`).
- Headless console/network replay (Playwright): 0 uncaught JS errors,
  0 failed requests, 0 responses ≥ 400; pagination 200 → 400 cards;
  mark-seen, notes, and deep-link focus paths all worked; vendored
  Chart.js rendered 4 charts with zero cdnjs requests.
- Server-side: 930 × 200 and 1,512 × 304, zero tracebacks; the only
  non-2xx/304 response of the session was one automatic
  `favicon.ico` 404 — cosmetic; the app defines no favicon (the main
  viewer behaves the same).
- Finding 5.1 empirically confirmed during the tour: the leftover
  `[POSH]` debug `console.log` fires on every render. Phase 5 item,
  left unfixed by design.
- Teardown verified: junction-first removal left the real
  `data/images` intact — 3,182 files before and after the recursive
  worktree removal.

---

## Phase 5 — Smells & leftovers (mechanical)

- **5.1** Debug leftover: `console.log('[POSH] First listing raw data:', item)` on every grid render (`listings.js:33`).
- **5.2** Dead loop `for (const curve of [])` + redundant `xCeil` computation (`analytics.js:397`).
- **5.3** `mouseleave` listener added per `renderPriceHist` call but never removed in `_destroyChart` (only `mousemove` is) — leaks per re-render.
- **5.4** `build_taste_profile`'s "docstring" sits after the first statement — dead string, not a docstring (`recommender.py:220-223`).
- **5.5** `_unload_model` skipped on `run_recommender`'s early-return path (model stays loaded after a failed Ollama profile build) and on CLI `--profile-only`.
- **5.6** Scores not clamped to 0-10 before the DB write (`recommender.py:497`) — an LLM returning `42` produces histogram buckets outside the 0-10 labels (`analytics.py:117-124`). Clamp to `[0, 10]` (or round + clamp) before writing.
- **5.7** `_recommender_state` internal keys (`_last_total`, `_phase`) leak into `/api/recommend/status`; check-then-act race on the `running` flag (`routes/recommender.py:18-20`). Use a lock or a single atomic claim.
- **5.8** Downvoted + interested can both be 1 (frontend toggles are independent) → the same listing lands in *both* LIKED and DOWNVOTED taste-profile sets — contradictory signal to the LLM. Decide precedence (e.g. downvote wins) in `build_taste_profile` or block the toggles in the UI.
- **5.9** `unscored` stat counts downvoted listings, which normal runs never score — the Recommend badge overstates pending work. Exclude downvoted from the count.
- **5.10** `scraper.py` writes `data/debug_html.html` unconditionally on every successful run — gate behind a debug flag or remove.
- **5.11** Ruff leftovers: 7× unused imports (F401), 5× no-newline-at-EOF (W292), E701/E721/PIE790 — all mechanical. (`ruff` + `pytest` were installed into `.venv` for this review; they're self-ignored via `.venv/.gitignore`.) **Update 2026-12-30:** implemented — mechanical auto-fixes only, 42 → 13 remaining. The breakdown above was already stale (the rewrites absorbed W292/E701/E721/PIE790); the re-audit found I001×11, F401×11, BLE001×10, UP017×4 plus singletons. The remaining 13 are judgment calls (BLE001×10 + ASYNC230/LOG015/TRY401); they were deferred at the time, then resolved immediately afterward — see the itemized note below.

**Implemented 2026-12-30** (all remaining items; suite 63 → 76):

- **JS batch** (5.1–5.3): removed the `[POSH]` debug log from `buildCard`
  (the click tour confirmed it fired on every render); deleted the dead
  `for (const curve of [])` loop and both branches' vestigial `xCeil`
  computations in `renderPriceHist` (the curve-based assignment further
  down overwrites them unconditionally); the `mouseleave` handler is now a
  stored, removable reference cleaned up in `_destroyChart` alongside
  `mousemove`.
- **Python behavior batch** (5.5–5.9): `_unload_model` now runs on every
  exit path of `run_recommender` (single `try/finally`) and of the CLI
  `--profile-only` build; it also checks `ollama.ps()` first, so calling it
  when the model was never loaded is a free no-op instead of a
  load-just-to-unload cycle. Scores are clamped to [0, 10] (plain clamp per
  decision), NaN/Infinity skip like malformed JSON, and `reason: null`
  stores `""` instead of the literal `"None"`. Downvote wins for
  doubly-flagged listings (they leave the LIKED set at the SQL level).
  The `unscored` stat now excludes downvoted listings, matching
  `_listings_to_score`'s selection. The recommender route claims
  `running` atomically under a lock before responding, closing the
  check-then-act race.
- **Chores** (5.10–5.11): `debug_html.html` writes are gated behind
  `DEBUG_ARTIFACTS` (default `False`, registered in `settings.py` so
  settings.json overrides work); the existing artifact was deleted. Ruff
  mechanical auto-fixes applied (42 → 13). One incident worth recording:
  F401 stripped `viewer_shared.py`'s deliberate `_connect` re-export alias,
  breaking five importing modules (caught by the suite's collection phase);
  restored with an explanatory `# noqa: F401`. Lesson: never blind-auto-fix
  modules that re-export for other modules.
- **Tests** (+13): `tests/test_score_guard.py` (clamp parametrization, NaN
  skip, null-reason coercion, doubly-flagged set exclusion),
  `tests/test_recommender_state.py` (unload on early-return / success / CLI
  paths, atomic-claim 409), and an unscored-stat exclusion test in
  `tests/test_analytics_config.py`.

**Deferred ruff findings — itemized and resolved (2026-12-30).** The 13
judgment-call findings from the mechanical pass, with finding locations
as of `1145eb3` and the resolution chosen for each (resolution sites are
cited at their current lines, which may have shifted a row or two):

- **BLE001 ×10 — kept as intentional; resolved two ways.** Every one is
  a resilience boundary where a narrowed catch would turn "skip one
  item" into "crash the batch" or "hang the UI forever". The four
  once-per-operation failure sites now log the full traceback
  (`log.exception` / `exc_info=True`) — which ruff's BLE001 exempts
  outright, no suppression needed, and a traceback is exactly what a
  systemic failure needs:
  - `main.py:99` — backfill boundary (stays `log.warning`: the failure
    is non-fatal, but `exc_info=True` keeps the traceback)
  - `recommender.py:337` — profile-build Ollama call; the returned
    status string stays a clean one-liner, the traceback goes to the log
  - `routes/posh.py:66` — save thread; the result message is unchanged
  - `routes/recommender.py:85` — recommend thread; shared state unchanged
  The six per-item/best-effort sites keep the broad catch with a
  `# noqa: BLE001` justification comment; four of them also gained the
  exception class name in the message (`type(exc).__name__`), so a bug
  in our own code no longer hides behind "Ollama error"-style text:
  - `backfill_images.py:207` — one bad page must not stop the whole run
  - `recommender.py:73` — model unload is best-effort cleanup (debug)
  - `recommender.py:126` — PIL/file I/O raise a wide family; skip one image
  - `recommender.py:224` — a cache-read hiccup means "rebuild"; the
    silent fallback also gained a `log.debug` (it swallowed without a trace)
  - `recommender.py:539` — one bad LLM response skips one listing, not the run
  - `storage.py:252` — network/PIL/disk failures skip one image, not the batch
- **TRY401 — fixed** (`main.py:103`): the exception object was duplicated
  between the log message and the traceback; `log.exception` prints it
  anyway. Removing it made `exc` unused, so the handler became a bare
  `except Exception:` (F841 cascade — and `logging.exception` also
  exempts a handler from BLE001, which is why this site never appeared
  in the blind-except list).
- **ASYNC230 — fixed** (`scraper.py:105`): the `DEBUG_ARTIFACTS` dump now
  writes via `asyncio.to_thread` instead of blocking `open()` in the
  event loop.
- **LOG015 — fixed** (`viewer.py:51`): the per-request timing log moved
  from the root logger to a module logger (`logging.getLogger(__name__)`).

Result: ruff **13 → 0**, suite unchanged at 76/76. All behavior changes
are diagnostics-only: tracebacks at the four once-per-operation failure
sites, exception class names in the per-item one-liners, the new debug
log on the silent cache fallback, and the non-blocking debug-dump write.

---

## Phase 6 — Addendum: findings from Phase 1 implementation (appended 2026-12-29)

Discovered while implementing and verifying Phase 1 (the 1.1 regression-test fixture and the Ctrl-C end-to-end attempts each surfaced one). Not part of the original review snapshot. Note: Phase 1 was implemented on 2026-12-29 (three fix commits); both addendum items were implemented the same day — 6.1 alongside 2.4 (commit `b7f4553`) and 6.2 in the `fix(db)` commit — and the test suite has grown from the 22 baseline tests to 34 (12 regression tests added alongside the fixes).

### 6.1 Module-level `basicConfig()` in `backfill_images.py` kills `main.py`'s file logging ✅ — `backfill_images.py:32-37`

**Problem:** `backfill_images.py` calls `logging.basicConfig(level=INFO, format=…, datefmt=…)` at module level, with a format string *identical* to `main.py`'s. `main.py` imports `backfill_images` (line 19) **before** its own `basicConfig` (line 25) — so by the time `main.py` configures logging, the root logger already has a handler, and `basicConfig` is a documented no-op in that case (without `force=True`). Result: `main.py`'s `StreamHandler(sys.stdout)` and — critically — `FileHandler("data/monitor.log")` are never attached. Every INFO line from the scrape pipeline goes to the bare stderr handler instead; `data/monitor.log` is never written again.

**Why nobody noticed:** backfill's handler uses the same format as `main.py`'s, so terminal output looks identical — only the file copy is missing.

**Evidence (runtime-proven):**

- Import bisect: root logger has no handlers before `import backfill_images`, and `[StreamHandler <stderr>]` + level INFO after it.
- `data/monitor.log`'s last entry is **2026-04-26**, while `scrape_runs` shows healthy runs on 2026-12-28/29 (ids 1431–1436, status `ok`, 144 listings, ~4h cadence), and the long-running `main.py` (up since 2026-12-20) has written zero lines in ~8 months.
- `viewer.py` is unaffected — its import chain doesn't touch root before `basicConfig` (`data/monitor_viewer.log` is being written live, 43 MB). `recommender.py` already models the correct pattern: module-level `NullHandler`, `basicConfig` only under `if __name__ == "__main__"`.

**Fix (one line):** move backfill's `basicConfig` into its `if __name__ == "__main__":` block so importing it doesn't touch root logging. Optional belt-and-braces: `force=True` on `main.py`'s `basicConfig`.

**Cross-reference:** 2.4 — `main.py`'s `FileHandler` path is also cwd-relative; revive file logging and fix the path in the same pass.

**Verify:** run `python main.py --schedule` briefly → `data/monitor.log` gets a current-dated timestamped line; `python backfill_images.py --dry-run` still logs correctly from its own CLI.

**Implemented 2026-12-29** with 2.4 (commit `b7f4553`): `basicConfig` moved under `__main__` + `NullHandler` added; `main.py`/`scraper.py` paths made absolute; tests in `tests/test_logging.py`. `data/monitor.log` got its first lines since 2026-04-26.

### 6.2 Standalone recommender crashes on a viewer-less DB ✅ — `recommender.py` CLI, `storage.py`

**Problem:** `storage.init_db()`'s base schema creates `listings` without the review columns (`reviewed`, `interested`, `notes`, `downvoted` — added only by `viewer_shared._ensure_review_columns()`) or the score columns (`score`, `score_reason` — added only by `recommender._ensure_score_columns()`). The recommender CLI never calls any ensure function: `python recommender.py --profile-only` (documented in CLAUDE.md → Development Commands) hits `_saved_listings_for_profile` → `OperationalError: no such column: notes` on any DB where `viewer.py` has never run.

**Evidence (runtime-proven):** the Phase 1.1 regression fixture reproduced this exactly — its first version (calling only `storage.init_db()`) failed with `no such column: notes`; adding `_ensure_review_columns()` to the fixture setup (mirroring `main.py` + `viewer.py`) fixed it. Also reproduced on scratch DB copies.

**Relation:** same family as 1.2 — schema ownership scattered across three modules with no single authority. 1.2 fixed the viewer's entry point; this is the recommender's.

**Fix options:**

- **(a) Minimal:** have the recommender's entry points ensure the full schema before touching the DB — `run_recommender()` (add `init_db()` + `_ensure_review_columns()` next to its existing `_ensure_score_columns()`) and the CLI `__main__` path.
- **(b) Consolidate** (the "single authority" option already floated in 1.2): move every column guarantee into `storage.init_db()`, then every entry point — scraper, viewer, recommender CLI, backfill — just calls `init_db()` once.

**Verify:** fresh scratch DB → `python recommender.py --profile-only` → clean error path (e.g. "no saved listings found"), not `OperationalError`.

**Implemented 2026-12-29** via option (b) (the `fix(db)` commit): `storage.init_db()` is now the single migration authority (one PRAGMA-checked pass adds all optional columns); the separate ensure helpers were deleted; the recommender CLI (`main()` refactor) and the backfill CLI (same hole, found here) both call `init_db()`. Tests: `tests/test_recommender_cli.py` + simplified error-path fixture.

---

## Suggested execution order

1. **Phase 1** (three small fixes: 1.1, 1.2, 1.3) — each removes a user-visible failure; ~1-2h total.
2. **Phase 2.1 + 2.2** (timestamp comparison, transaction batching) — moderate effort, real-world impact; add regression tests with seeded scratch DBs.
3. **Phase 2 remainder + Phase 3** — one cleanup pass; 3.12 (test hygiene) should go first within Phase 3 so later test runs are safe.
4. **Phase 4 + 5** — hardening and mechanical cleanup; can be split into separate commits.
5. After each phase: re-run `pytest` (22 baseline tests must stay green) and spot-check the viewer manually.
6. **Phase 6 addendum** — 6.1 is a one-line fix worth doing immediately, paired with 2.4 so file logging comes back with absolute paths; 6.2 pairs with 1.2's migration-consolidation decision (minimal entry-point fix now, or the single-authority refactor — or (b) once, covering both).

## What this review deliberately did NOT change

- No code, config, or test files were modified.
- The live DB (`data/listings.db`) was only read; all proofs ran against copies in `.scratch/` (now cleaned).
- `data/debug_html.html` (untracked, gitignored) was used read-only as a parser fixture: 144/144 tiles parsed, all fields present; 40/144 tiles have no image — exactly what backfill exists for, working as designed.
- `ruff`/`pytest` were installed into the venv for checking only.

---

## Final step — release realignment (noted 2026-12-29)

When the `review` branch is ready to ship:

1. Pick the version number — 1.2.0 is the natural next step (the review
   fixes include behavior changes, not just cosmetics).
2. Rename the CHANGELOG's `## [Unreleased]` section to that version with
   the release date.
3. Bump `version` in `pyproject.toml` and `uv.lock` to match (currently
   aligned to the tagged 1.1.0), and run `uv lock` to confirm.
4. Tag (`git tag vX.Y.Z`) and push the tags.

---

## Post-review additions (2026-12-30)

Three user-requested improvements beyond the original findings, landed
after the deferred-ruff resolution:

- **Settings-load coercion** — `get_settings()` type-checks overrides from
  `data/settings.json` against the defaults: string booleans, numeric
  strings, and integral floats are coerced; bad values fall back to the
  default with a logged warning; unknown keys are ignored. `save_settings`
  cleans existing file contents so a bad hand-edited key self-heals on the
  next API save. Tests: `tests/test_settings_coercion.py` (6).
- **Deep-link URL kept on miss** — `handleUrlParams` cleans the address bar
  only when `openInFocus` actually opened the listing (it now returns
  true/false); on a miss the id stays in the URL for copy-and-retry (the
  2.5 toast explains the miss).
- **Favicon** — `static/favicon.svg` (shirt glyph in the app's accent color
  `#b5341a`) declared in the template head; removes the automatic
  /favicon.ico 404 seen in the click-tour logs. Guarded by
  `tests/test_index_template.py::test_favicon_is_declared_and_served`.