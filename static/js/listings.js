// ══════════════════════════════════════════════════════════════════
// Grid rendering
// ══════════════════════════════════════════════════════════════════
function renderGrid() {
  const grid = document.getElementById('grid');
  grid.innerHTML = '';

  if (allListings.length === 0) {
    grid.innerHTML = `
      <div class="empty">
        <div class="empty__headline">Nothing here yet.</div>
        <div class="empty__sub">Try adjusting your filters, or run a scrape.</div>
      </div>`;
    return;
  }
  allListings.forEach((item, i) => grid.appendChild(buildCard(item, i)));

  // "Scroll for more" hint when not all loaded
  if (allListings.length < _paginationTotal) {
    const hint = document.createElement('div');
    hint.className = 'grid__more-hint';
    hint.textContent = `Scroll for more (${allListings.length} of ${_paginationTotal} loaded)`;
    grid.appendChild(hint);
  }
}

function buildCard(item, i) {
  const el = document.createElement('div');
  el.className = ['card', item.reviewed ? 'is-reviewed' : '', item.interested ? 'is-interested' : ''].join(' ').trim();
  el.dataset.id = item.listing_id;
  el.style.animationDelay = `${Math.min(i * 0.04, 0.6)}s`;

  if (i === 0) console.log('[POSH] First listing raw data:', item);

  // Escape listing_id for safe embedding in JS strings and HTML attributes
  const id = esc(item.listing_id);

  const imgSrc  = item.local_image ? `/images/${item.local_image}` : (item.image_url || '');
  const dateStr = item.scraped_at ? new Date(item.scraped_at).toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : '';
  const price   = (item.price !== null && item.price !== undefined) ? `$${Number(item.price).toFixed(0)}` : 'No price';
  const title   = item.title || '(No title)';

  el.innerHTML = `
    <a class="card__image-wrap" href="/?listing=${id}&mode=focus" target="_blank" rel="noopener noreferrer"
       title="Middle-click or right-click to open in new tab"
       onclick="if(!event.ctrlKey && !event.metaKey && event.button===0){ openInFocus('${id}'); return false; }">
      ${imgSrc ? `<img src="${esc(imgSrc)}" alt="${esc(title)}" loading="lazy">` : `<div class="card__image-placeholder">NO IMAGE</div>`}
      <div class="card__badges">
        ${item.is_nwt     ? `<span class="badge badge--nwt">NWT</span>` : ''}
        ${item.interested ? `<span class="badge badge--interest">★ Saved</span>` : ''}
        ${item.reviewed   ? `<span class="badge badge--reviewed">Seen</span>` : ''}
      </div>
      ${item.score != null ? `<div class="score-badge ${item.score >= RECOMMEND_THRESHOLD ? 'score-badge--high' : 'score-badge--mid'}">${Number(item.score).toFixed(0)}/10</div>` : ''}
      ${item.downvoted ? `<div style="position:absolute;bottom:0.6rem;right:0.6rem;font-family:'DM Mono',monospace;font-size:0.58rem;letter-spacing:0.12em;background:var(--accent);color:#fff;padding:0.18rem 0.45rem;border-radius:1px">✕ DOWN</div>` : ''}
    </a>
    <div class="card__body">
      <div class="card__title">${esc(title)}</div>
      <div class="card__meta">
        <div class="card__price">${price}</div>
        <div class="card__size">${esc(item.size || '—')}</div>
      </div>
      <div class="card__date">${dateStr}</div>
    </div>
    <div class="card__notes">
      <textarea placeholder="Notes…" onchange="saveNote('${id}', this.value)">${esc(item.notes || '')}</textarea>
    </div>
    <div class="card__actions">
      <button class="${item.reviewed  ? 'active-reviewed' : ''}" onclick="toggleReviewed('${id}', this)">${item.reviewed ? '✓ Seen' : 'Mark seen'}</button>
      <button class="${item.interested? 'active-interest' : ''}" onclick="toggleInterested('${id}', this)">${item.interested ? '★ Saved' : '☆ Save'}</button>
      <button class="${item.downvoted  ? 'active-downvote' : ''}" onclick="toggleDownvote('${id}', this)">${item.downvoted ? '✕ Down' : '✕'}</button>
      <button onclick="openListing('${id}')">Open ↗</button>
    </div>`;
  return el;
}

// ══════════════════════════════════════════════════════════════════
// Shared actions (grid mode)
// ══════════════════════════════════════════════════════════════════
async function openListing(id) {
  const r    = await fetch(`/api/open/${id}`, { method: 'POST' });
  const data = await r.json();
  const safeUrl = safePoshUrl(data.url);
  if (safeUrl) {
    window.open(safeUrl, '_blank', 'noopener,noreferrer');
  } else if (data.url) {
    console.warn('Blocked non-Poshmark URL for listing', id, data.url);
    toast('Unexpected link format — only poshmark.com listing links open', 'warn');
  } else {
    console.warn('No URL returned for listing', id);
  }

  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) {
    card.classList.add('is-reviewed');
    const btn = card.querySelector('.card__actions button:first-child');
    if (btn) { btn.textContent = '✓ Seen'; btn.classList.add('active-reviewed'); }
    const badges = card.querySelector('.card__badges');
    if (badges && !badges.querySelector('.badge--reviewed'))
      badges.insertAdjacentHTML('beforeend', `<span class="badge badge--reviewed">Seen</span>`);
  }
  // Sync in-memory state
  const item = allListings.find(l => l.listing_id === id);
  if (item) item.reviewed = 1;
  loadStats();
}

async function toggleReviewed(id, btn) {
  const item = allListings.find(l => l.listing_id === id);
  const next = item ? !item.reviewed : true;
  if (item) item.reviewed = next ? 1 : 0;
  await patch(id, { reviewed: next });
  btn.classList.toggle('active-reviewed', next);
  btn.textContent = next ? '✓ Seen' : 'Mark seen';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-reviewed', next);
  loadStats();
}

async function toggleDownvote(id, btn) {
  const item = allListings.find(l => l.listing_id === id);
  const next = item ? !item.downvoted : true;
  if (item) item.downvoted = next ? 1 : 0;
  const r    = await fetch(`/api/downvote/${id}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ downvoted: next }),
  });
  btn.classList.toggle('active-downvote', next);
  btn.textContent = next ? '✕ Down' : '✕';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-downvoted', next);
}

async function toggleInterested(id, btn) {
  const item = allListings.find(l => l.listing_id === id);
  const next = item ? !item.interested : true;
  if (item) item.interested = next ? 1 : 0;
  await patch(id, { interested: next });
  btn.classList.toggle('active-interest', next);
  btn.textContent = next ? '★ Saved' : '☆ Save';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-interested', next);
  loadStats();
  poshSave(id, next);  // fire-and-forget; result shown via toast
}

function saveNote(id, value) {
  clearTimeout(noteTimers[id]);
  noteTimers[id] = setTimeout(() => patch(id, { notes: value }), 600);
}

async function patch(id, data) {
   await fetch(`/api/review/${id}`, {
     method:  'POST',
     headers: { 'Content-Type': 'application/json' },
     body:    JSON.stringify(data),
   });
 }

async function markAllSeen() {
    const unrevEl = document.getElementById('s-unrev');
    const numEl   = document.getElementById('s-unrev-num');
    const wrapEl  = document.getElementById('s-unrev-wrap');
    const unrev = parseInt(numEl.textContent) || 0;
    if (unrev === 0) return;
    const spinner = toast('Marking all as seen…', 'spinner', 0);
    try {
      const r = await fetch('/api/mark-all-seen', { method: 'POST' });
      const data = await r.json();
      spinner.remove();
      if (data.ok) {
        toast(`✓ Marked ${data.marked} as seen`, 'ok');
        numEl.textContent = '0';
        wrapEl.classList.remove('stat--accent', 'stat--unseen-active');
        wrapEl.classList.add('stat--beige');
        unrevEl.classList.add('stat__num--beige');
        loadListings();
        loadStats();
      } else {
        toast('⚠ Failed to mark all as seen', 'error');
      }
    } catch (err) {
      spinner.remove();
      toast('⚠ Failed to mark all as seen', 'error');
    }
  }
