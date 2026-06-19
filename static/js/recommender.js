// ══════════════════════════════════════════════════════════════════
// Recommender
// ══════════════════════════════════════════════════════════════════
let _recPollTimer = null;

async function startRecommender() {
  const btn = document.getElementById('btn-recommend');
  btn.disabled = true;
  btn.classList.add('is-running');
  btn.classList.remove('has-unscored');

  btn.textContent = 'Running…';

  const spinner = toast('Starting recommender…', 'spinner', 0);

  try {
    const r    = await fetch('/api/recommend', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({}),
    });
    const data = await r.json();
    spinner.remove();

    if (!data.ok) {
      toast(`⚠ ${data.error}`, 'error', 8000);
      _resetRecommendBtn();
      return;
    }

    toast('Recommender running in background…', 'info', 3000);
    _pollRecommender();

  } catch (err) {
    spinner.remove();
    toast('⚠ Could not start recommender — is Ollama running?', 'error', 8000);
    _resetRecommendBtn();
  }
}

function _pollRecommender() {
  clearTimeout(_recPollTimer);
  _recPollTimer = setTimeout(async () => {
    try {
      const r    = await fetch('/api/recommend/status');
      const data = await r.json();
      const btn  = document.getElementById('btn-recommend');

      if (data.status === 'running') {
        // Update button with progress if scoring has started
        btn.textContent = 'Running…';
        _pollRecommender();   // keep polling every 2s

      } else if (data.status === 'done') {
        toast(`✓ ${data.message}`, 'ok', 6000);
        _resetRecommendBtn();
        loadListings();       // refresh grid to show scores
        loadStats();

      } else if (data.status === 'error') {
        toast(`⚠ Recommender error: ${data.message}`, 'error', 10000);
        _resetRecommendBtn();
      } else {
        // idle — shouldn't happen mid-run but handle gracefully
        _resetRecommendBtn();
      }
    } catch (_) {
      _pollRecommender();     // network blip — keep polling
    }
  }, 2000);
}

function _resetRecommendBtn() {
  const btn = document.getElementById('btn-recommend');
  btn.disabled  = false;
  btn.classList.remove('is-running');
  _updateRecommendBtn();
}
