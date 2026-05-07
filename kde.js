/**
 * kde.js — Pure math kernel density estimation functions for price distribution visualization.
 * Used by viewer.py's HTML_TEMPLATE for rendering price distribution charts.
 */

function gaussianKde(values, ceiling, bandwidth, nPoints = 200) {
  const n = values.length;
  if (n === 0) return null;
  // Reflect overflow values at the ceiling to reduce boundary bias
  const reflected = values.flatMap(v => {
    const out = [v];
    if (v >= ceiling) {
      const mirror = 2 * ceiling - v;
      out.push(Math.max(0, mirror));
    }
    return out;
  });
  const m = reflected.length;
  const mean = reflected.reduce((s, v) => s + v, 0) / m;
  const std = Math.sqrt(reflected.reduce((s, v) => s + (v - mean) ** 2, 0) / (m - 1)) || 1;
  const h = bandwidth || 1.06 * std * Math.pow(n, -0.2);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const pad = (hi - lo) * 0.15 || 15;
  const xMin = Math.max(0, lo - pad);
  const xMax = hi + pad;
  const step = (xMax - xMin) / (nPoints - 1);
  const points = [];
  for (let i = 0; i < nPoints; i++) {
    const x = xMin + i * step;
    let density = 0;
    for (let j = 0; j < m; j++) {
      const u = (x - reflected[j]) / h;
      density += Math.exp(-0.5 * u * u);
    }
    density /= m * h * Math.sqrt(2 * Math.PI);
    points.push({ x, y: density });
  }
  return { points, xMin, xMax };
}

function logKdePoints(values, ceiling, bandwidth, nPoints = 200) {
  const positive = values.filter(v => v > 0);
  const n = positive.length;
  if (n === 0) return null;
  const logVals = positive.map(v => Math.log(v));
  const logKde = gaussianKde(logVals, null, bandwidth, nPoints);
  if (!logKde) return null;
  const { points } = logKde;
  const pointsOut = points.map(p => ({ x: Math.exp(p.x), y: p.y }));
  const valid = pointsOut.filter(p => p.x < (ceiling || 250));
  if (valid.length === 0) return null;
  return { points: valid, xMin: valid[0].x, xMax: valid[valid.length - 1].x };
}

function lognormalPdfPoints(values, nPoints = 200) {
  const positive = values.filter(v => v > 0);
  const n = positive.length;
  if (n < 2) return null;
  const logVals = positive.map(v => Math.log(v));
  const mu = logVals.reduce((s, v) => s + v, 0) / n;
  const sigma = Math.sqrt(logVals.reduce((s, v) => s + (v - mu) ** 2, 0) / (n - 1)) || 1;
  const xMin = Math.max(0.01, Math.exp(mu - 3 * sigma));
  const xMax = Math.min(250, Math.exp(mu + 3 * sigma));
  const step = (xMax - xMin) / (nPoints - 1);
  const sqrt2PI = Math.sqrt(2 * Math.PI);
  const points = [];
  for (let i = 0; i < nPoints; i++) {
    const x = xMin + i * step;
    if (x <= 0) continue;
    const z = (Math.log(x) - mu) / sigma;
    const density = Math.exp(-0.5 * z * z) / (x * sigma * sqrt2PI);
    points.push({ x, y: density });
  }
  return { points, xMin: points[0]?.x ?? xMin, xMax };
}
