// ══════════════════════════════════════════════════════════════════
// Analytics
// ══════════════════════════════════════════════════════════════════
let _analyticsOpen   = false;
let _togglesInitialized = false;
let _chartInstances       = {};   // keyed by canvas id — destroyed on reload
let _lastPriceBuckets     = null;
let _lastPriceValues      = null;
let _lastOverflowCount    = 0;
let _lastBreakdown        = null;
let _lastBayesBins        = null;

function toggleAnalytics() {
  _analyticsOpen = !_analyticsOpen;
  document.body.classList.toggle('analytics-mode', _analyticsOpen);
  document.getElementById('btn-analytics').classList.toggle('is-active', _analyticsOpen);

  // Exit other modes if open
  if (_analyticsOpen) {
    if (isFocusMode) toggleMode();   // return to grid first
    loadAnalytics();
    if (!_togglesInitialized) {
      _initPriceToggles();
      _togglesInitialized = true;
    }
  }
}

// Re-render open charts after a theme toggle so colors match the new theme
function onThemeChange() {
  if (_analyticsOpen) loadAnalytics();
}

// ── Loading indicator ─────────────────────────────────────────────
// The analytics fetch is usually fast (~0.04s cached, ~1s cold while
// Bayesian blocks compute) but grows with data size, so show a spinner
// while it's in flight. It only appears after a short delay so warm
// loads never flash it.
let _anLoaderTimer = null;

function _anLoaderShow() {
  clearTimeout(_anLoaderTimer);
  const loader = document.getElementById('an-loader');
  loader.classList.remove('an-loader--error');
  document.getElementById('an-loader-msg').textContent = 'Loading analytics…';
  _anLoaderTimer = setTimeout(() => {
    document.getElementById('analytics-view').classList.add('is-loading');
  }, 200);
}

function _anLoaderHide() {
  clearTimeout(_anLoaderTimer);
  document.getElementById('analytics-view').classList.remove('is-loading');
}

function _anLoaderError(msg) {
  clearTimeout(_anLoaderTimer);
  const loader = document.getElementById('an-loader');
  loader.classList.add('an-loader--error');
  document.getElementById('an-loader-msg').textContent = msg;
  document.getElementById('analytics-view').classList.add('is-loading');
}

async function loadAnalytics() {
  _anLoaderShow();
  console.time('loadAnalytics total');
  try {
    // Always fetch bayes=1 so adaptive bins are pre-cached — toggle never needs a re-fetch
    const r    = await fetch('/api/analytics?bayes=1');
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    console.timeLog('loadAnalytics total', 'fetch done');
    _lastBayesBins = data.bayes_bins ?? null;   // cache once; never wiped by re-renders
    console.time('renderSummary');
    renderSummary(data.breakdown);
    console.timeEnd('renderSummary');
    console.time('renderScoreHist');
    renderScoreHist(data.score_hist, data.breakdown);
    console.timeEnd('renderScoreHist');
    console.time('renderPriceHist');
    renderPriceHist(data.price_buckets, data.price_values, data.overflow_count, data.breakdown,
                    _useBayesBlocks ? _lastBayesBins : null);
    console.timeEnd('renderPriceHist');
    console.time('renderGrowth');
    renderGrowth(data.cumulative);
    console.timeEnd('renderGrowth');
    console.time('renderRuns');
    renderRuns(data.runs);
    console.timeEnd('renderRuns');
    _anLoaderHide();
  } catch (err) {
    console.error('loadAnalytics failed:', err);
    _anLoaderError("⚠ Couldn't load analytics — check the server log");
  } finally {
    console.timeEnd('loadAnalytics total');
  }
}

// ── Chart.js shared defaults ───────────────────────────────────────
function _chartDefaults() {
  const style = getComputedStyle(document.documentElement);
  return {
    ink:    style.getPropertyValue('--ink').trim()    || '#1a1008',
    ghost:  style.getPropertyValue('--ghost').trim()  || '#8a7a68',
    rule:   style.getPropertyValue('--rule').trim()   || '#c8b89a',
    gold:   style.getPropertyValue('--gold').trim()   || '#c9962a',
    teal:   style.getPropertyValue('--teal').trim()   || '#1a8a8a',
    purple: style.getPropertyValue('--purple').trim() || '#7b4ab5',
    accent: style.getPropertyValue('--accent').trim() || '#b5341a',
    sage:   style.getPropertyValue('--sage').trim()   || '#4a6741',
    cream:  style.getPropertyValue('--cream').trim()  || '#ede7d8',
  };
}

function _destroyChart(id) {
  if (_chartInstances[id]) {
    _chartInstances[id].destroy();
    delete _chartInstances[id];
  }
  if (id === 'chart-price') {
    const c = document.getElementById('chart-price');
    if (c && c._priceHistHandler) {
      c.removeEventListener('mousemove', c._priceHistHandler);
      c._priceHistHandler = null;
    }
    if (c && c._priceHistLeaveHandler) {
      c.removeEventListener('mouseleave', c._priceHistLeaveHandler);
      c._priceHistLeaveHandler = null;
    }
    const t = document.getElementById('price-hist-tooltip');
    if (t) t.style.display = 'none';
  }
}

function _baseOpts(c) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { display: false },
      tooltip: {
        // Fixed dark palette (matches #price-hist-tooltip). Don't use c.ink:
        // it inverts to cream in dark mode, leaving the default white text
        // illegible on the light background.
        backgroundColor: '#1a1a2e',
        titleColor: '#c8c8d0',
        bodyColor: '#c8c8d0',
        titleFont: { family: "'DM Mono', monospace", size: 11 },
        bodyFont:  { family: "'DM Mono', monospace", size: 11 },
        padding: 8,
      },
    },
    scales: {
      x: {
        ticks: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 } },
        grid:  { color: c.rule + '44' },
      },
      y: {
        ticks: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 } },
        grid:  { color: c.rule + '44' },
        beginAtZero: true,
      },
    },
  };
}

// ── Summary stat row ──────────────────────────────────────────────
function renderSummary(b) {
  const fmt = (v) => v == null ? '—' : v;
  const reviewed = b.reviewed ?? 0;
  const saved = b.saved ?? 0;
  const downvoted = b.downvoted ?? 0;
  const total = b.total ?? 0;
  const pct = (n) => total > 0 ? ((n / total) * 100).toFixed(1) : '0.0';
  const items = [
    { num: `${reviewed} / ${total}`,   label: `${pct(reviewed)}% reviewed`,   cls: '' },
    { num: `${saved} / ${total}`,      label: `${pct(saved)}% saved`,         cls: 'an-stat--gold' },
    { num: `${downvoted} / ${total}`,  label: `${pct(downvoted)}% downvoted`, cls: 'an-stat--accent' },
    { num: fmt(b.nwt),                 label: 'NWT',                         cls: 'an-stat--sage' },
  ];
  document.getElementById('an-summary').innerHTML = items.map(i => `
    <div class="an-stat ${i.cls}">
      <div class="an-stat__num">${i.num}</div>
      <div class="an-stat__label">${i.label}</div>
    </div>`).join('');
}

// ── Score histogram ───────────────────────────────────────────────
function renderScoreHist(hist, b) {
  _destroyChart('chart-score');
  const c      = _chartDefaults();
  const labels = ['0','1','2','3','4','5','6','7','8','9','10'];
  const data   = labels.map(l => hist[l] || 0);
  const colors = labels.map(l => parseInt(l) >= RECOMMEND_THRESHOLD ? c.gold : c.rule);

  document.getElementById('an-score-sub').textContent =
    `${b.scored} scored listings`;

  // ── Compute median from histogram ──────────────────────────────
  const total = data.reduce((s, v) => s + v, 0);
  let half = total / 2, median = 0;
  for (let i = 0; i < data.length; i++) {
    half -= data[i];
    if (half <= 0) { median = i; break; }
  }
  const recommended = b.recommended ?? 0;
  const medLinePlugin = {
    id: 'medianLine',
    afterDraw: (chart) => {
      const { ctx, chartArea, scales } = chart;
      const xMin = scales.x.getPixelForValue(RECOMMEND_THRESHOLD - 0.5);
      const xMax = scales.x.getPixelForValue(10.5);
      const barH = 18;
      const barY = chartArea.top + 2;
      // ── Thick gold horizontal line from threshold to 10 ────────
      if (xMax > xMin) {
        ctx.save();
        ctx.strokeStyle = c.gold;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.moveTo(xMin, barY + barH / 2);
        ctx.lineTo(xMax, barY + barH / 2);
        ctx.stroke();
        // ── Recommended count label pill centered above the line ───
        if (recommended > 0) {
          const label = `Recommended: ${recommended}`;
          const metrics = ctx.measureText(label);
          const pad = 4;
          const pillW = metrics.width + pad * 2;
          const pillH = 14;
          const pillX = (xMin + xMax) / 2 - pillW / 2;
          const pillY = barY + barH / 2 - 1.5 - pillH - 2;
          ctx.fillStyle = c.cream;
          ctx.fillRect(pillX, pillY, pillW, pillH);
          ctx.fillStyle = c.ink;
          ctx.font = "10px 'DM Mono', monospace";
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(label, pillX + pillW / 2, pillY + pillH / 2);
        }
        ctx.restore();
      }
      // ── Vertical dashed line for median ────────────────────────
      const x = scales.x.getPixelForValue(median);
      if (x < chartArea.left || x > chartArea.right) return;
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = c.gold;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(x, chartArea.top + barH + 2);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      // Label pill inside chart area below the bar
      const label = `Median: ${median}`;
      const metrics = ctx.measureText(label);
      const pillPad = 4;
      const pillW = metrics.width + pillPad * 2;
      const pillH = 14;
      const pillX = Math.max(chartArea.left + 2, Math.min(x - pillW / 2, chartArea.right - pillW - 2));
      const pillY = chartArea.top + barH + 2;
      ctx.fillStyle = c.cream;
      ctx.fillRect(pillX, pillY, pillW, pillH);
      ctx.fillStyle = c.ink;
      ctx.font = "10px 'DM Mono', monospace";
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(label, pillX + pillW / 2, pillY + pillH / 2);
      ctx.restore();
    },
  };

  _chartInstances['chart-score'] = new Chart(
    document.getElementById('chart-score'),
    {
      type: 'bar',
      data: { labels, datasets: [{ data, backgroundColor: colors, borderWidth: 0 }] },
      options: {
        ..._baseOpts(c),
        barPercentage: 1.0,
        categoryPercentage: 1.0,
        plugins: { ..._baseOpts(c).plugins,
          tooltip: { ..._baseOpts(c).plugins.tooltip,
            callbacks: { label: ctx => ` ${ctx.raw} listing${ctx.raw !== 1 ? 's' : ''}` }
          }
        },
      },
      plugins: [medLinePlugin],
    }
  );
}

// ── Native Chart.js plugin: vertical marker line ───────────────────
function _markerPlugin(ceiling, color, overflowCount) {
  return {
    id: 'priceMarker',
    afterDraw(chart) {
      const { ctx, scales, chartArea } = chart;
      const xScale = scales.x;
      if (!xScale || !chartArea) return;
      const x = xScale.getPixelForValue(ceiling);
      if (x < chartArea.left || x > chartArea.right) return;
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(x, chartArea.top);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      // Label
      if (overflowCount > 0) {
        ctx.setLineDash([]);
        ctx.fillStyle = color;
        ctx.font = "9px 'DM Mono', monospace";
        const text = `n=${overflowCount} above $${ceiling}`;
        const tw = ctx.measureText(text).width;
        const lx = Math.min(x + 6, chartArea.right - tw - 4);
        const ly = chartArea.top + 14;
        ctx.fillRect(lx - 3, ly - 9, tw + 6, 14);
        ctx.fillStyle = '#fff';
        ctx.fillText(text, lx, ly);
      }
      ctx.restore();
    },
  };
}

// ── Price chart method toggles ───────────────────────────────────────
let _priceMethods = new Set(['lognormal']);
let _useBayesBlocks = false;
function _methodColor(m) {
  return m === 'gaussian' ? 'gaussian' : m === 'logKde' ? 'logkde' : m === 'bayes' ? 'bayes' : 'lognormal';
}

function _initPriceToggles() {
  const bar = document.getElementById('an-price-toggles');
  if (!bar) return;
  bar.querySelectorAll('.an-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const method = btn.dataset.method;
      if (_priceMethods.has(method)) {
        _priceMethods.delete(method);
        btn.classList.remove(`active-${_methodColor(method)}`);
      } else {
        _priceMethods.add(method);
        btn.classList.add(`active-${_methodColor(method)}`);
      }
      renderPriceHist(_lastPriceBuckets, _lastPriceValues, _lastOverflowCount, _lastBreakdown, _useBayesBlocks ? _lastBayesBins : null);
    });
  });
  const checkbox = document.getElementById('an-bayes-checkbox');
  if (checkbox) {
    checkbox.addEventListener('change', () => {
      _useBayesBlocks = checkbox.checked;
      // Re-render from cache — no fetch needed, bayes bins are already loaded
      renderPriceHist(_lastPriceBuckets, _lastPriceValues, _lastOverflowCount, _lastBreakdown, _useBayesBlocks ? _lastBayesBins : null);
    });
  }
}


function renderPriceHist(buckets, values, overflowCount, b, bayesBins) {
  _destroyChart('chart-price');

  // Store for toggle re-render (bayes bins are owned by loadAnalytics, not here)
  _lastPriceBuckets = buckets;
  _lastPriceValues  = values;
  _lastOverflowCount = overflowCount;
  _lastBreakdown    = b;

  const c = _chartDefaults();

  document.getElementById('an-price-sub').textContent =
    `$${b.min_price ?? '—'} – $${b.max_price ?? '—'} · avg $${b.avg_price ?? '—'}`;

  const OVERFLOW_CEILING = 250;

  // ── Histogram bin data (fixed-width or Bayesian Blocks) ────────────
  let histEntries, histMax, xCeil, tickStep;

  if (bayesBins && bayesBins.length > 0) {
    // Bayesian Blocks: variable-width bins from Python
    histEntries = bayesBins;
    histMax = Math.max(...bayesBins.map(b => b.count), 1);
    tickStep = 25;
  } else {
    // Fixed-width $10 bins
    const BIN_WIDTH = 10;
    const bins = {};
    for (const v of values) {
      if (v >= OVERFLOW_CEILING) continue;
      const binStart = Math.floor(v / BIN_WIDTH) * BIN_WIDTH;
      bins[binStart] = (bins[binStart] || 0) + 1;
    }
    histEntries = Object.entries(bins).map(([lo, count]) => ({ lo: parseInt(lo), hi: parseInt(lo) + BIN_WIDTH, count }));
    histMax = Math.max(...Object.values(bins), 1);
    // xCeil is computed below from the active KDE curves (finding 5.2:
    // this branch's own computation was dead — overwritten unconditionally).
    tickStep = BIN_WIDTH;
  }

  // ── Compute x-axis ceiling from all active KDE curves ──────────────
  let curveXCeil = OVERFLOW_CEILING;
  const activeCurves = [];

  if (_priceMethods.has('lognormal')) {
    const kdeResult = lognormalPdfPoints(values);
    if (kdeResult) {
      const { points } = kdeResult;
      const max = Math.max(...points.map(p => p.y));
      const scale = histMax / (max || 1);
      activeCurves.push({
        label: 'Log-Normal', type: 'line',
        data: points.map(p => ({ x: p.x, y: p.y * scale })),
        color: c.purple,
      });
    }
  }

  if (_priceMethods.has('gaussian')) {
    const kdeResult = gaussianKde(values, OVERFLOW_CEILING);
    if (kdeResult) {
      const { points } = kdeResult;
      const max = Math.max(...points.map(p => p.y));
      const scale = histMax / (max || 1);
      activeCurves.push({
        label: 'Gaussian KDE', type: 'line',
        data: points.map(p => ({ x: p.x, y: p.y * scale })),
        color: c.gold,
      });
    }
  }

  if (_priceMethods.has('logKde')) {
    const kdeResult = logKdePoints(values, OVERFLOW_CEILING);
    if (kdeResult) {
      const { points } = kdeResult;
      const max = Math.max(...points.map(p => p.y));
      const scale = histMax / (max || 1);
      activeCurves.push({
        label: 'Log KDE', type: 'line',
        data: points.map(p => ({ x: p.x, y: p.y * scale })),
        color: c.teal,
      });
    }
  }

  for (const curve of activeCurves) {
    const max = curve.data[curve.data.length - 1]?.x ?? OVERFLOW_CEILING;
    curveXCeil = Math.max(curveXCeil, max);
  }
  xCeil = Math.min(Math.ceil(curveXCeil / tickStep) * tickStep, OVERFLOW_CEILING);

  // ── Build Chart.js datasets (legend order: Histogram, Log-Normal, Gaussian KDE, Log KDE) ─
  // Histogram data stored for custom rectangle drawing
  const datasets = [
    {
      label: 'Histogram',
      data: histEntries.map(e => ({ x: (e.lo + e.hi) / 2, y: e.count })),
      backgroundColor: 'transparent',
      borderWidth: 0,
    },
    ...activeCurves.map(curve => ({
      label: curve.label, type: curve.type,
      data: curve.data[0]?.x > 0 ? [{ x: 0, y: 0 }, ...curve.data] : curve.data,
      borderColor: curve.color,
      backgroundColor: curve.color + '18',
      borderWidth: 2,
      pointRadius: 0,
      fill: true,
      tension: 0.4,
      xAxisID: 'x',
      yAxisID: 'y',
    })),
  ];

  // ── Custom plugin: draw histogram bars (fixed or variable-width) ──
  const histBarPlugin = {
    id: 'histBars',
    afterDatasetsDraw: (chart) => {
      if (chart.getDatasetMeta(0).hidden) return;
      const { ctx, chartArea, scales } = chart;
      const yTop = chartArea.top;
      const yBot = chartArea.bottom;
      for (const entry of histEntries) {
        const x0 = scales.x.getPixelForValue(entry.lo);
        const x1 = scales.x.getPixelForValue(entry.hi);
        const barH = (entry.count / histMax) * (yBot - yTop);
        ctx.fillStyle = c.sage + '33';
        ctx.fillRect(x0, yBot - barH, x1 - x0, barH);
      }
    },
  };

  _chartInstances['chart-price'] = new Chart(
    document.getElementById('chart-price'),
    {
      type: 'bar',
      data: { datasets },
      options: {
        ..._baseOpts(c),
        plugins: {
          ..._baseOpts(c).plugins,
          legend: {
            display: true,
            labels: {
              color: c.ghost, font: { family: "'DM Mono', monospace", size: 9 },
              boxWidth: 12, boxHeight: 2, padding: 8,
            }
          },
          tooltip: { enabled: false },
        },
        scales: {
          x: {
            type: 'linear',
            offset: false,
            min: 0, max: xCeil,
            ticks: { ..._baseOpts(c).scales.x.ticks, stepSize: tickStep, callback: v => '$' + v, maxRotation: 90, minRotation: 90 },
            grid: { color: c.rule + '44', offset: false },
            title: { display: true, text: 'Price ($)', color: c.ghost, font: { size: 10 } },
          },
          y: { ..._baseOpts(c).scales.y, title: { display: true, text: 'Count', color: c.ghost, font: { size: 10 } } },
        },
      },
      plugins: [_markerPlugin(OVERFLOW_CEILING, c.accent + '88', overflowCount), histBarPlugin],
    }
  );

  // ── Custom cursor-following tooltip for histogram bars ──
  const _priceHistCanvas = document.getElementById('chart-price');
  const _priceHistTooltip = document.getElementById('price-hist-tooltip');
  function _priceHistMouseMove(e) {
    const ch = _chartInstances['chart-price'];
    if (!ch || !ch.scales.x) { _priceHistTooltip.style.display = 'none'; return; }
    const rect = _priceHistCanvas.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const dataX = ch.scales.x.getValueForPixel(px);
    if (dataX == null) { _priceHistTooltip.style.display = 'none'; return; }
    let bin = null;
    if (ch.getDatasetMeta(0).hidden) { _priceHistTooltip.style.display = 'none'; return; }
    for (const b of histEntries) {
      if (dataX >= b.lo && dataX < b.hi) { bin = b; break; }
    }
    if (!bin) { _priceHistTooltip.style.display = 'none'; return; }

    // Y-coordinate check: tooltip only shows within the actual bar area
    const yTop = ch.chartArea.top;
    const yBot = ch.chartArea.bottom;
    const barH = (bin.count / histMax) * (yBot - yTop);
    const barTop = yBot - barH;
    const py = e.clientY - rect.top;
    if (py < barTop) { _priceHistTooltip.style.display = 'none'; return; }

    _priceHistTooltip.style.display = 'block';
    _priceHistTooltip.innerHTML = `<table style="border-collapse:collapse"><tr><td style="text-align:right;padding-right:6px;white-space:nowrap">Bin Edges:</td><td>[$${bin.lo}, $${bin.hi})</td></tr><tr><td style="text-align:right;padding-right:6px;white-space:nowrap">Count:</td><td>${bin.count}</td></tr></table>`;
    let tx = e.clientX + 12, ty = e.clientY - _priceHistTooltip.offsetHeight - 8;
    if (tx + _priceHistTooltip.offsetWidth > window.innerWidth - 8) tx = e.clientX - _priceHistTooltip.offsetWidth - 12;
    if (ty < 8) ty = e.clientY + 16;
    _priceHistTooltip.style.left = tx + 'px';
    _priceHistTooltip.style.top = ty + 'px';
  }
  _priceHistCanvas.addEventListener('mousemove', _priceHistMouseMove);
  const priceHistMouseLeave = () => { _priceHistTooltip.style.display = 'none'; };
  _priceHistCanvas.addEventListener('mouseleave', priceHistMouseLeave);
  _priceHistCanvas._priceHistHandler = _priceHistMouseMove;
  _priceHistCanvas._priceHistLeaveHandler = priceHistMouseLeave;
}

// ── Cumulative growth ─────────────────────────────────────────────
function renderGrowth(cumulative) {
  _destroyChart('chart-growth');
  const c      = _chartDefaults();
  // Show at most last 90 data points to keep chart readable
  const slice  = cumulative.slice(-90);
  const labels = slice.map(r => r.day);
  const totals = slice.map(r => r.total);
  const news   = slice.map(r => r.new);

  _chartInstances['chart-growth'] = new Chart(
    document.getElementById('chart-growth'),
    {
      type: 'line',
      data: {
        labels,
        datasets: [
          {
            label: 'Total',
            data: totals,
            borderColor: c.ink,
            backgroundColor: c.ink + '18',
            borderWidth: 2,
            pointRadius: 0,
            fill: true,
            tension: 0.3,
            yAxisID: 'yTotal',
          },
          {
            label: 'New',
            data: news,
            borderColor: c.gold,
            backgroundColor: 'transparent',
            borderWidth: 1.5,
            pointRadius: 0,
            borderDash: [4, 3],
            tension: 0.3,
            yAxisID: 'yNew',
          },
        ],
      },
      options: {
        ..._baseOpts(c),
        plugins: {
          ..._baseOpts(c).plugins,
          legend: { display: true,
            labels: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 }, boxWidth: 20 }
          },
        },
        scales: {
          x:      { ..._baseOpts(c).scales.x,
            ticks: { ..._baseOpts(c).scales.x.ticks, maxTicksLimit: 8 }
          },
          yTotal: { ..._baseOpts(c).scales.y, position: 'left' },
          yNew:   { ..._baseOpts(c).scales.y, position: 'right',
            grid: { drawOnChartArea: false } },
        },
      },
    }
  );
}

// ── Scrape run history ────────────────────────────────────────────
function renderRuns(runs) {
  _destroyChart('chart-runs');
  const c      = _chartDefaults();
  const labels = runs.map((r, i) => {
    const d = r.started_at ? new Date(r.started_at) : null;
    return d ? `${d.getMonth()+1}/${d.getDate()}` : `#${r.id}`;
  });
  const newData  = runs.map(r => r.new_listings  || 0);
  const totData  = runs.map(r => r.total_scraped || 0);
  const colors   = runs.map(r => r.status === 'error' ? c.accent + 'cc' : c.sage + 'cc');

  _chartInstances['chart-runs'] = new Chart(
    document.getElementById('chart-runs'),
    {
      type: 'bar',
      data: {
        labels,
        datasets: [
          { label: 'Total scraped', data: totData,
            backgroundColor: c.rule + '55', borderRadius: 2 },
          { label: 'New', data: newData, backgroundColor: c.sage + 'cc', borderRadius: 2, yAxisID: 'y1' },
        ],
      },
      options: {
        ..._baseOpts(c),
        plugins: {
          ..._baseOpts(c).plugins,
          legend: { display: true,
            labels: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 }, boxWidth: 16 }
          },
          tooltip: { ..._baseOpts(c).plugins.tooltip,
            callbacks: {
              afterBody: (items) => {
                const run = runs[items[0].dataIndex];
                return run.status === 'error' ? ['Status: error'] : [];
              }
            }
          },
        },
        scales: {
          ..._baseOpts(c).scales,
          x: { ..._baseOpts(c).scales.x,
            ticks: { ..._baseOpts(c).scales.x.ticks, maxTicksLimit: 12 }
          },
          y: {
            ..._baseOpts(c).scales.y,
            title: { display: true, text: 'Total scraped', color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 } },
            position: 'left',
            beginAtZero: true,
            suggestedMax: Math.max(...totData) * 1.15 || 100,
            ticks: { ..._baseOpts(c).scales.y.ticks,
              callback: v => Number(v).toLocaleString()
            },
          },
          y1: {
            ..._baseOpts(c).scales.y,
            title: { display: true, text: 'New', color: c.sage, font: { family: "'DM Mono', monospace", size: 10 } },
            position: 'right',
            grid: { display: false },
            beginAtZero: true,
            suggestedMax: Math.max(...newData) * 1.5 || 20,
            ticks: { ..._baseOpts(c).scales.y.ticks,
              callback: v => Number(v).toFixed(0)
            },
          },
        },
      },
    }
  );
}
