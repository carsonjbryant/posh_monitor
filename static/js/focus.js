// ══════════════════════════════════════════════════════════════════
// Focus mode rendering
// ══════════════════════════════════════════════════════════════════
function renderFocus() {
  if (allListings.length === 0) {
    document.getElementById('focus-title').textContent   = 'No listings match your filters.';
    document.getElementById('focus-counter').textContent = '0 / 0';
    document.getElementById('focus-price').textContent   = '';
    document.getElementById('focus-size').textContent    = '';
    document.getElementById('focus-date').textContent    = '';
    document.getElementById('focus-img').style.display   = 'none';
    document.getElementById('focus-img-placeholder').style.display = 'flex';
    document.getElementById('focus-badges').innerHTML    = '';
    document.getElementById('focus-notes').value         = '';
    document.getElementById('btn-prev').disabled         = true;
    document.getElementById('btn-next').disabled         = true;
    return;
  }

  const item    = allListings[focusIndex];
  const imgSrc  = item.local_image ? `/images/${item.local_image}` : (item.image_url || '');
  const price   = (item.price !== null && item.price !== undefined) ? `$${Number(item.price).toFixed(0)}` : 'No price';
  const title   = item.title || '(No title)';
  const dateStr = item.scraped_at ? new Date(item.scraped_at).toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : '';

  // Counter
  document.getElementById('focus-counter').textContent =
    `${focusIndex + 1} / ${allListings.length} · ${_paginationTotal} total`;


  // Image
  const imgEl  = document.getElementById('focus-img');
  const linkEl = document.getElementById('focus-img-link');
  const phEl   = document.getElementById('focus-img-placeholder');
  // Keep anchor href current so right-click / ctrl+click works. Only
  // allowlisted Poshmark URLs are linkable; an unexpected post_url becomes a
  // dead '#' link instead of an arbitrary destination (finding 4.4).
  linkEl.href = safePoshUrl(item.post_url) || (item.post_url ? '#' : '');
  if (imgSrc) {
    imgEl.src             = imgSrc;
    imgEl.alt             = title;
    imgEl.style.display   = 'block';
    phEl.style.display    = 'none';
  } else {
    imgEl.style.display   = 'none';
    phEl.style.display    = 'flex';
  }

  // Badges
  document.getElementById('focus-badges').innerHTML = [
    item.is_nwt     ? `<span class="badge badge--nwt">NWT</span>`      : '',
    item.interested ? `<span class="badge badge--interest">★ Saved</span>` : '',
    item.reviewed   ? `<span class="badge badge--reviewed">Seen</span>` : '',
  ].join('');

  // Text fields
  document.getElementById('focus-title').textContent = title;
  document.getElementById('focus-price').textContent = price;
  document.getElementById('focus-size').textContent  = item.size || '—';
  document.getElementById('focus-date').textContent  = dateStr ? `Scraped ${dateStr}` : '';

  // Score line in focus mode
  const scoreEl = document.getElementById('focus-score');
  if (scoreEl) {
    if (item.score != null) {
      const label = item.score >= RECOMMEND_THRESHOLD ? 'Recommended' : 'Score';
      scoreEl.innerHTML = `<strong>${label}: ${Number(item.score).toFixed(0)}/10</strong>${item.score_reason ? ' — ' + esc(item.score_reason) : ''}`;
      scoreEl.style.display = 'block';
    } else {
      scoreEl.style.display = 'none';
    }
  }

  // Description
  const descEl = document.getElementById('focus-description');
  const descText = document.getElementById('focus-description-text');
  if (descEl && descText) {
    const d = item.description || '';
    descText.textContent = d;
    descEl.style.display = d ? 'block' : 'none';
  }

  document.getElementById('focus-notes').value       = item.notes || '';

  // Action button states
  const btnR = document.getElementById('f-btn-reviewed');
  const btnI = document.getElementById('f-btn-interest');
  const btnD = document.getElementById('f-btn-downvote');
  btnR.textContent = item.reviewed   ? '✓ Seen'   : 'Mark Seen';
  btnR.classList.toggle('is-active-sage',   !!item.reviewed);
  btnI.textContent = item.interested ? '★ Saved'  : '☆ Save';
  btnI.classList.toggle('is-active-gold',   !!item.interested);
  btnD.textContent = item.downvoted  ? '✕ Downvoted' : '✕ Downvote';
  btnD.classList.toggle('is-active-accent', !!item.downvoted);

  // Prev / next arrows
  document.getElementById('btn-prev').disabled = focusIndex === 0;
  document.getElementById('btn-next').disabled = focusIndex === allListings.length - 1;
}

// Navigate focus mode (lazy-loads more listings when hitting boundary)
async function focusNav(dir) {
  const next = focusIndex + dir;

  // Boundary check — lazy-load more if needed
  if (next >= allListings.length && allListings.length < _paginationTotal) {
    await loadMoreListings();
    // After loading, check again
    if (next >= allListings.length) return;  // still at end (e.g. no more on server)
  }
  if (next < 0) return;

  focusIndex = next;
  const item = allListings[focusIndex];
  if (item && !item.reviewed) {
    item.reviewed = 1;
    patch(item.listing_id, { reviewed: true });
  }
  renderFocus();
  loadStats();
}

// Focus mode actions
async function focusOpen() {
  const item = allListings[focusIndex];
  if (!item) return;
  const r    = await fetch(`/api/open/${item.listing_id}`, { method: 'POST' });
  const data = await r.json();
  const safeUrl = safePoshUrl(data.url);
  if (safeUrl) {
    window.open(safeUrl, '_blank', 'noopener,noreferrer');
  } else if (data.url) {
    console.warn('Blocked non-Poshmark URL for listing', item.listing_id, data.url);
    toast('Unexpected link format — only poshmark.com listing links open', 'warn');
  }
}

async function focusToggleReviewed() {
  const item = allListings[focusIndex];
  if (!item) return;
  item.reviewed = item.reviewed ? 0 : 1;
  await patch(item.listing_id, { reviewed: !!item.reviewed });
  renderFocus();
  loadStats();
}

async function focusToggleDownvote() {
  const item = allListings[focusIndex];
  if (!item) return;
  item.downvoted = item.downvoted ? 0 : 1;
  const r    = await fetch(`/api/downvote/${item.listing_id}`, { method: 'POST' });
  const data = await r.json();
  if (data.ok) renderFocus();
}

async function focusToggleInterested() {
  const item = allListings[focusIndex];
  if (!item) return;
  const saving = !item.interested;  // true = we are saving, false = un-saving
  item.interested = saving ? 1 : 0;
  await patch(item.listing_id, { interested: saving });
  renderFocus();
  loadStats();
  poshSave(item.listing_id, saving);  // fire-and-forget; result shown via toast
}

function focusNoteInput() {
  const item = allListings[focusIndex];
  if (!item) return;
  const val = document.getElementById('focus-notes').value;
  item.notes = val;
  clearTimeout(noteTimers['focus']);
  noteTimers['focus'] = setTimeout(() => patch(item.listing_id, { notes: val }), 600);
}

// ══════════════════════════════════════════════════════════════════
// Mode toggle
// ══════════════════════════════════════════════════════════════════
function toggleMode(startIndex = 0) {
  isFocusMode = !isFocusMode;
  document.body.classList.toggle('focus-mode', isFocusMode);
  document.getElementById('btn-mode').textContent = isFocusMode ? '⊞ Grid Mode' : '⊞ Focus Mode';

  // Set CSS variable for header height so sticky bar and focus-view calculate correctly
  const h = document.getElementById('masthead').offsetHeight;
  document.documentElement.style.setProperty('--header-h', h + 'px');

  if (isFocusMode) {
    focusIndex = startIndex;
    const item = allListings[focusIndex];
    if (item && !item.reviewed) {
      item.reviewed = 1;
      patch(item.listing_id, { reviewed: true });
    }
    renderFocus();
  } else {
    renderGrid();
    loadStats();
  }
}

function openInFocus(id) {
  // Find the listing's index in the current filtered set
  const idx = allListings.findIndex(l => l.listing_id === id);
  if (idx === -1) {
    // Deep links can point at listings outside the loaded/filtered pages —
    // say so instead of silently doing nothing (finding 2.5).
    toast('Listing not in the current results — it may be on a later page or filtered out', 'warn', 6000);
    return false;  // caller keeps the deep-link URL so the id can be retried
  }
  // If already in focus mode just jump to it, otherwise switch modes
  if (isFocusMode) {
    focusIndex = idx;
    const item = allListings[focusIndex];
    if (item && !item.reviewed) {
      item.reviewed = 1;
      patch(item.listing_id, { reviewed: true });
    }
    renderFocus();
    loadStats();
  } else {
    toggleMode(idx);
  }
  return true;
}

// ══════════════════════════════════════════════════════════════════
// Keyboard shortcuts (focus mode only, except Esc and F)
// ══════════════════════════════════════════════════════════════════
document.addEventListener('keydown', e => {
  // Ignore modified combos (Ctrl+S, Alt+Tab, Meta shortcuts, etc.) so
  // browser/system shortcuts are never hijacked by single-key shortcuts
  if (e.ctrlKey || e.altKey || e.metaKey) return;

  // Never intercept when user is typing in a text field
  const tag = document.activeElement.tagName;
  if (tag === 'INPUT' || tag === 'SELECT') return;

  // Esc from focus mode → back to grid
  if (e.key === 'Escape' && isFocusMode) {
    toggleMode();
    return;
  }

  // F toggles grid/focus mode from either direction (same as the Focus Mode button)
  if ((e.key === 'f' || e.key === 'F') && tag !== 'TEXTAREA') {
    toggleMode();
    return;
  }

  if (!isFocusMode) return;

  // Allow notes textarea to capture N and other keys when focused
  if (tag === 'TEXTAREA' && e.key !== 'Escape') return;

  switch (e.key) {
    case 'ArrowLeft':
      e.preventDefault();
      focusNav(-1);
      break;
    case 'ArrowRight':
      e.preventDefault();
      focusNav(1);
      break;
    case 'o':
    case 'O':
      focusOpen();
      break;
    case 's':
    case 'S':
      focusToggleInterested();
      break;
    case 'r':
    case 'R':
      focusToggleReviewed();
      break;
    case 'n':
    case 'N':
      e.preventDefault();
      document.getElementById('focus-notes').focus();
      break;
    case 'd':
    case 'D':
      focusToggleDownvote();
      break;
  }
});
