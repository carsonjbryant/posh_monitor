// ══════════════════════════════════════════════════════════════════
// State
// ══════════════════════════════════════════════════════════════════
const noteTimers = {};
let allListings  = [];
let _listingsGen = 0;   // request generation — stale responses are dropped (finding 2.6)
let focusIndex   = 0;
let isFocusMode  = false;

// Pagination
const LIST_PAGE_SIZE = 200;
let _paginationOffset = 0;
let _paginationTotal  = 0;
let _paginationLoading = false;

// ══════════════════════════════════════════════════════════════════
// Boot
// ══════════════════════════════════════════════════════════════════
document.addEventListener('DOMContentLoaded', async () => {
  const t0 = performance.now();
  // Initialise dark mode from localStorage or system preference
  initDarkMode();

  // Load settings to populate the tagline
  if (typeof loadSettings === 'function') await loadSettings();

  loadStats();
  await loadListings();   // wait for allListings to be populated
  handleUrlParams();      // then jump to listing+mode if specified in URL
  checkSession();
  onScoreSlider();   // initialise dual-range fill and label on page load

  const elapsed = performance.now() - t0;
  console.log(`[perf] page load: ${elapsed.toFixed(0)}ms`);

  // Infinite scroll — load more when near bottom
  window.addEventListener('scroll', () => {
    if (isFocusMode) return;  // only in grid mode
    const nearBottom = window.scrollY + window.innerHeight >= document.body.scrollHeight - 300;
    if (nearBottom && !_paginationLoading && _paginationOffset < _paginationTotal) {
      loadMoreListings();
    }
  });

  // Calculate masthead height for sticky positioning on initial load
  const h = document.getElementById('masthead').offsetHeight;
  document.documentElement.style.setProperty('--header-h', h + 'px');

  setInterval(loadStats, 120_000);
  setInterval(checkSession, 5 * 60_000);  // re-check session every 5 min

  // Press Enter inside the filter bar to apply filters
  document.getElementById('masthead').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      loadListings();
    }
  });
});

// ══════════════════════════════════════════════════════════════════
// URL parameter handler — used when opening a listing in a new tab
// e.g. /?listing=<id>&mode=focus
// ══════════════════════════════════════════════════════════════════
function handleUrlParams() {
  const params    = new URLSearchParams(window.location.search);
  const listingId = params.get('listing');
  const mode      = params.get('mode');
  if (listingId && mode === 'focus') {
    // Clean the URL only when the listing actually opened — on a miss the
    // address bar keeps the id so it can be copied and retried once the
    // listing is loaded (openInFocus shows the explanatory toast).
    if (openInFocus(listingId)) {
      window.history.replaceState({}, '', '/');
    }
  }
}

// ══════════════════════════════════════════════════════════════════
// Toast notifications
// ══════════════════════════════════════════════════════════════════
function toast(message, type = 'info', duration = 4000) {
  // type: ok | info | warn | error | spinner
  const el = document.createElement('div');
  el.className = `toast toast--${type}`;
  el.textContent = message;
  el.onclick = () => el.remove();
  document.getElementById('toast-container').appendChild(el);
  if (duration > 0) setTimeout(() => el.remove(), duration);
  return el;  // caller can hold ref to remove a spinner manually
}

// ══════════════════════════════════════════════════════════════════
// Session status
// ══════════════════════════════════════════════════════════════════
async function checkSession() {
  try {
    const r = await fetch('/api/session_status');
    const d = await r.json();
    const dot = document.getElementById('session-dot');
    if (d.has_session) {
      dot.classList.add('session-dot--ok');
      dot.classList.remove('session-dot--bad');
      dot.title = 'Poshmark session active';
    } else {
      dot.classList.add('session-dot--bad');
      dot.classList.remove('session-dot--ok');
      dot.title = 'No session — run posh_login.py to enable auto-save';
    }
  } catch (_) {}
}

// ══════════════════════════════════════════════════════════════════
// Poshmark auto-save
// ══════════════════════════════════════════════════════════════════
async function poshSave(listing_id, saving) {
  // Only trigger when saving (not when un-saving)
  if (!saving) return;

  const spinner = toast('Saving to Poshmark…', 'spinner', 0);

  try {
    const r    = await fetch(`/api/posh_save/${listing_id}`, { method: 'POST' });
    const data = await r.json();
    spinner.remove();

    switch (data.status) {
      case 'saved':
        toast('✓ Saved to your Poshmark account', 'ok');
        break;
      case 'already_saved':
        toast('Already saved on Poshmark', 'info');
        break;
      case 'no_session':
        toast('⚠ No session — run posh_login.py first', 'error', 8000);
        break;
      case 'login_required':
        toast('⚠ Session expired — run posh_login.py to re-login', 'error', 8000);
        // Update session dot
        const dot = document.getElementById('session-dot');
        dot.classList.add('session-dot--bad');
        dot.classList.remove('session-dot--ok');
        break;
      case 'timeout':
        toast('⏳ Save is taking longer than expected — it may still complete', 'warn', 8000);
        break;
      default:
        toast(`⚠ Poshmark save failed: ${data.message}`, 'error', 8000);
    }
  } catch (err) {
    spinner.remove();
    toast('⚠ Save request failed — is the viewer running?', 'error');
  }
}

// ══════════════════════════════════════════════════════════════════
// Stats
// ══════════════════════════════════════════════════════════════════
let _lastUnscored = 0;

async function loadStats() {
   const r = await fetch('/api/stats');
   const d = await r.json();
   document.getElementById('s-total').textContent    = d.total;
   document.getElementById('s-today').textContent    = d.new_today;
   document.getElementById('s-interest').textContent = d.interested;
   const unrevEl = document.getElementById('s-unrev');
   const numEl   = document.getElementById('s-unrev-num');
   const wrapEl  = document.getElementById('s-unrev-wrap');
   numEl.textContent   = d.unreviewed;
   if (d.unreviewed > 0) {
     wrapEl.classList.add('stat--accent', 'stat--unseen-active');
     wrapEl.classList.remove('stat--beige');
     unrevEl.classList.remove('stat__num--beige');
   } else {
     wrapEl.classList.remove('stat--accent', 'stat--unseen-active');
     wrapEl.classList.add('stat--beige');
     unrevEl.classList.add('stat__num--beige');
   }
   _lastUnscored = d.unscored || 0;
   _updateRecommendBtn();

  if (d.last_run) {
    const dt  = new Date(d.last_run.finished_at).toLocaleString();
    const cls = d.last_run.status === 'ok' ? 'run-ok' : 'run-err';
    document.getElementById('last-run').innerHTML =
      `Last scrape: <span class="${cls}">${dt} &mdash; ${d.last_run.status}</span>`;
  }
}

function _updateRecommendBtn() {
  const btn = document.getElementById('btn-recommend');
  if (!btn) return;
  if (_lastUnscored > 0) {
    btn.classList.add('has-unscored');
    btn.innerHTML = `<span class="rec-count">${_lastUnscored}</span>✦ Recommend`;
  } else {
    btn.classList.remove('has-unscored');
    btn.textContent = '✦ Recommend';
  }
}

// ══════════════════════════════════════════════════════════════════
// Load listings (shared by both modes)
// ══════════════════════════════════════════════════════════════════
async function loadListings(reset = true) {
  const gen = ++_listingsGen;
  if (reset) {
    _paginationOffset = 0;
    _paginationTotal  = 0;
    allListings       = [];
  }

  const t0 = performance.now();
  const params = buildFilterParams();
  params.set('limit',  LIST_PAGE_SIZE);
  params.set('offset', _paginationOffset);

  const r    = await fetch('/api/listings?' + params);
  const data = await r.json();
  if (gen !== _listingsGen) return false;  // superseded by a newer request — drop this page
  console.log(`[perf] /api/listings: ${(performance.now() - t0).toFixed(0)}ms (${data.listings.length} listings, offset ${_paginationOffset})`);

  _paginationTotal = data.total;
  // Dedup on append: a scrape landing mid-pagination shifts OFFSET pages,
  // so the same listing can appear on two pages (finding 2.6). The offset
  // still counts every row the server returned.
  const seen = new Set(allListings.map(l => l.listing_id));
  allListings.push(...data.listings.filter(l => !seen.has(l.listing_id)));
  _paginationOffset += data.listings.length;

  document.getElementById('results-label').innerHTML =
    `<strong>${allListings.length}</strong> loaded (${_paginationTotal} total)`;


  if (isFocusMode) {
    focusIndex = 0;
    renderFocus();
  } else {
    renderGrid();
  }
  return true;
}

async function loadMoreListings() {
  if (_paginationLoading || _paginationOffset >= _paginationTotal) return;
  _paginationLoading = true;
  const applied = await loadListings(false);  // append, don't reset
  _paginationLoading = false;
  if (!applied) return;  // response was stale — leave state to the newer request
  // Guard against empty response — cap total to prevent re-fetch loop
  if (_paginationOffset >= _paginationTotal || allListings.length >= _paginationTotal) {
    _paginationTotal = allListings.length;
  }
}

function buildFilterParams() {
  const params = new URLSearchParams();
  const val = id => document.getElementById(id).value;
  if (val('f-keyword'))         params.set('keyword',    val('f-keyword'));
  if (val('f-min'))             params.set('min_price',  val('f-min'));
  if (val('f-max'))             params.set('max_price',  val('f-max'));
  if (val('f-nwt') !== '')      params.set('nwt',        val('f-nwt'));
  if (val('f-reviewed') !== '') params.set('reviewed',   val('f-reviewed'));
  if (val('f-interested') !== '')params.set('interested',val('f-interested'));
  if (val('f-downvoted') !== '')params.set('downvoted', val('f-downvoted'));
  if (val('f-since') !== 'all') params.set('since',  val('f-since'));
  if (val('f-sort') !== 'newest') params.set('sort',  val('f-sort'));
  if (val('f-score') !== '')    params.set('score',  val('f-score'));
  // Score sliders — only send if not at defaults (0 and 10)
  const scoreMin = document.getElementById('f-score-min').value;
  const scoreMax = document.getElementById('f-score-max').value;
  if (scoreMin !== '0')  params.set('score_min', scoreMin);
  if (scoreMax !== '10') params.set('score_max', scoreMax);
  return params;
}

// ══════════════════════════════════════════════════════════════════
// Score dual-handle slider
// ══════════════════════════════════════════════════════════════════
function onScoreSlider() {
  const minEl = document.getElementById('f-score-min');
  const maxEl = document.getElementById('f-score-max');
  let minVal  = parseInt(minEl.value, 10);
  let maxVal  = parseInt(maxEl.value, 10);

  // Allow handles to meet (equal values OK) but not cross
  if (minVal > maxVal) {
    // Whichever handle moved last takes priority — clamp the other
    if (document.activeElement === minEl) {
      minEl.value = maxVal;
      minVal = maxVal;
    } else {
      maxEl.value = minVal;
      maxVal = minVal;
    }
  }

  // Z-index: promote whichever handle needs to escape its edge
  // — at right edge (both=10): min on top so it can drag left
  // — everywhere else (incl. both=0): max on top so it can drag right
  minEl.style.zIndex = (minVal === maxVal && minVal === 10) ? '5' : '3';
  maxEl.style.zIndex = '4';

  // Update label
  const label = minVal === maxVal ? `${minVal}` : `${minVal} – ${maxVal}`;
  document.getElementById('score-slider-vals').textContent = label;

  // Update the gold fill segment on the track
  const fill  = document.getElementById('score-range-fill');
  const pct   = (v) => (v / 10) * 100;
  fill.style.left  = `${pct(minVal)}%`;
  fill.style.width = `${pct(maxVal) - pct(minVal)}%`;
}

// ══════════════════════════════════════════════════════════════════
// Filters (reset)
// ══════════════════════════════════════════════════════════════════
function resetFilters() {
  ['f-keyword','f-min','f-max'].forEach(id => document.getElementById(id).value = '');
  document.getElementById('f-nwt').value        = '';
  document.getElementById('f-reviewed').value   = '';
  document.getElementById('f-interested').value = '';
  document.getElementById('f-since').value      = 'all';
  document.getElementById('f-sort').value       = 'newest';
  document.getElementById('f-score').value      = '';
  document.getElementById('f-score-min').value  = '0';
  document.getElementById('f-score-max').value  = '10';
  onScoreSlider();
  loadListings();
}

// ══════════════════════════════════════════════════════════════════
// Utils
// ══════════════════════════════════════════════════════════════════
function esc(str) {
  return String(str ?? '')
    .replace(/&/g,'&amp;').replace(/</g,'&lt;')
    .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

// Scheme/domain allowlist for opening listing links (finding 4.4). post_url
// reaches the page from scraped tile hrefs and backfill's og:url extraction,
// so treat it as untrusted data: only real Poshmark listing URLs may open.
// The live DB already contains at least one non-poshmark.com post_url.
const POSH_URL_PREFIXES = ['https://poshmark.com/', 'https://www.poshmark.com/'];
function safePoshUrl(url) {
  return typeof url === 'string' && POSH_URL_PREFIXES.some((p) => url.startsWith(p))
    ? url
    : null;
}
