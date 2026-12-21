/**
 * settings.js — Settings page logic + dark mode toggle
 */

// ── Tagline (derived from SEARCH_URL) ──────────────────────────────────────────

function updateTagline(searchUrl) {
  const parts = [];
  try {
    const url = new URL(searchUrl);
    const params = url.searchParams;
    const dept = params.get("department");
    const cat  = params.get("category");
    const query = params.get("query");
    const sizes = params.getAll("size[]");
    if (dept) parts.push(dept);
    if (cat)  parts.push(cat);
    if (sizes.length) parts.push(sizes.join(", "));
    if (query) parts.push(query);
  } catch {
    parts.push("Search");
  }
  const el = document.getElementById("tagline");
  if (el) {
    // Preserve the session dot inside
    const dot = el.querySelector("#session-dot");
    el.textContent = parts.length ? parts.join(" — ") : "—";
    if (dot) el.appendChild(dot);
  }
}

// ── Dark mode ──────────────────────────────────────────────────────────────────

function initDarkMode() {
  const saved = localStorage.getItem("dark-mode");
  if (saved === "true" || (!saved && window.matchMedia("(prefers-color-scheme: dark)").matches)) {
    document.documentElement.setAttribute("data-theme", "dark");
  }
}

function toggleDarkMode() {
  const isDark = document.documentElement.getAttribute("data-theme") === "dark";
  if (isDark) {
    document.documentElement.removeAttribute("data-theme");
    localStorage.setItem("dark-mode", "false");
  } else {
    document.documentElement.setAttribute("data-theme", "dark");
    localStorage.setItem("dark-mode", "true");
  }
  // Re-render analytics charts if the panel is open so colors match the theme
  if (typeof onThemeChange === "function") onThemeChange();
}

// ── Settings panel ─────────────────────────────────────────────────────────────

function toggleSettings() {
  document.body.classList.toggle("settings-mode");
  document.getElementById("btn-settings").classList.toggle("is-active");

  // Load settings if not already loaded
  if (!window._settingsLoaded) {
    loadSettings();
  }
}

async function loadSettings() {
  const t0 = performance.now();
  try {
    const res = await fetch("/api/settings");
    const data = await res.json();
    populateSettingsForm(data.settings);
    updateTagline(data.settings.SEARCH_URL);
    // Remember original scheduler settings for restart-reminder comparison
    window._originalScrapeInterval = data.settings.SCRAPE_INTERVAL_HOURS;
    window._originalJitter = data.settings.JITTER_SECONDS;
    window._settingsLoaded = true;
  } catch (err) {
    console.error("Failed to load settings:", err);
  }
  console.log(`[perf] /api/settings: ${(performance.now() - t0).toFixed(0)}ms`);
}

function populateSettingsForm(settings) {
  const s = settings;

  // Helper to set value
  const set = (id, value) => {
    const el = document.getElementById(id);
    if (!el) return;
    if (el.type === "checkbox") {
      el.checked = !!value;
    } else {
      el.value = value;
    }
  };

  set("cfg-SEARCH_URL", s.SEARCH_URL);
  set("cfg-SCROLL_ITERATIONS", s.SCROLL_ITERATIONS);
  set("cfg-SCROLL_PAUSE_MS", s.SCROLL_PAUSE_MS);
  set("cfg-PAGE_LOAD_TIMEOUT", s.PAGE_LOAD_TIMEOUT);
  set("cfg-HEADLESS", s.HEADLESS);
  set("cfg-SCRAPE_INTERVAL_HOURS", s.SCRAPE_INTERVAL_HOURS);
  set("cfg-DOWNLOAD_IMAGES", s.DOWNLOAD_IMAGES);
  set("cfg-IMAGE_TIMEOUT_S", s.IMAGE_TIMEOUT_S);
  set("cfg-BACKFILL_LIMIT_PER_RUN", s.BACKFILL_LIMIT_PER_RUN);
  set("cfg-BACKFILL_MAX_ATTEMPTS", s.BACKFILL_MAX_ATTEMPTS);
  set("cfg-OLLAMA_MODEL", s.OLLAMA_MODEL);
  set("cfg-MAX_PROFILE_IMAGES", s.MAX_PROFILE_IMAGES);
  set("cfg-RECOMMEND_THRESHOLD", s.RECOMMEND_THRESHOLD);
  set("cfg-TASTE_PROFILE_TIMEOUT_S", s.TASTE_PROFILE_TIMEOUT_S);
  set("cfg-SCORING_TIMEOUT_S", s.SCORING_TIMEOUT_S);

  // JITTER_SECONDS is a 2-element array
  if (Array.isArray(s.JITTER_SECONDS)) {
    document.getElementById("cfg-JITTER_MIN").value = s.JITTER_SECONDS[0];
    document.getElementById("cfg-JITTER_MAX").value = s.JITTER_SECONDS[1];
  }
}

async function saveSettings() {
  const updates = {};

  const get = (id) => document.getElementById(id).value;
  const getBool = (id) => document.getElementById(id).checked;

  // Compare against the value loaded from the server (not the DOM — user may have typed already)
  const oldInterval = window._originalScrapeInterval ?? 4; // 4 is config.py default
  const oldJitter = window._originalJitter ?? [30, 120]; // config.py default

  updates["SEARCH_URL"] = get("cfg-SEARCH_URL");
  updates["SCROLL_ITERATIONS"] = parseInt(get("cfg-SCROLL_ITERATIONS"), 10);
  updates["SCROLL_PAUSE_MS"] = parseInt(get("cfg-SCROLL_PAUSE_MS"), 10);
  updates["PAGE_LOAD_TIMEOUT"] = parseInt(get("cfg-PAGE_LOAD_TIMEOUT"), 10);
  updates["HEADLESS"] = getBool("cfg-HEADLESS");
  updates["SCRAPE_INTERVAL_HOURS"] = parseFloat(get("cfg-SCRAPE_INTERVAL_HOURS"));
  updates["DOWNLOAD_IMAGES"] = getBool("cfg-DOWNLOAD_IMAGES");
  updates["IMAGE_TIMEOUT_S"] = parseInt(get("cfg-IMAGE_TIMEOUT_S"), 10);
  updates["BACKFILL_LIMIT_PER_RUN"] = parseInt(get("cfg-BACKFILL_LIMIT_PER_RUN"), 10);
  updates["BACKFILL_MAX_ATTEMPTS"] = parseInt(get("cfg-BACKFILL_MAX_ATTEMPTS"), 10);
  updates["OLLAMA_MODEL"] = get("cfg-OLLAMA_MODEL");
  updates["MAX_PROFILE_IMAGES"] = parseInt(get("cfg-MAX_PROFILE_IMAGES"), 10);
  updates["RECOMMEND_THRESHOLD"] = parseInt(get("cfg-RECOMMEND_THRESHOLD"), 10);
  updates["TASTE_PROFILE_TIMEOUT_S"] = parseInt(get("cfg-TASTE_PROFILE_TIMEOUT_S"), 10);
  updates["SCORING_TIMEOUT_S"] = parseInt(get("cfg-SCORING_TIMEOUT_S"), 10);
  updates["JITTER_SECONDS"] = [
    parseInt(document.getElementById("cfg-JITTER_MIN").value, 10),
    parseInt(document.getElementById("cfg-JITTER_MAX").value, 10),
  ];

  try {
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ updates }),
    });

    const data = await res.json();

    if (!res.ok) {
      // Show validation errors
      if (data.details) {
        const errors = Object.values(data.details).join("\n");
        toast(errors, "error");
      } else {
        toast(data.error || "Save failed", "error");
      }
      return;
    }

    toast("✓ Settings saved", "ok");

    // Update tagline from the new SEARCH_URL
    const newUrl = document.getElementById("cfg-SEARCH_URL").value;
    updateTagline(newUrl);

    // Show restart warning banner
    const warnEl = document.getElementById("settings-restart-warn");
    if (data.restart_required && data.restart_required.length > 0) {
      warnEl.style.display = "block";
      warnEl.textContent = `⚠ Changes to ${data.restart_required.join(", ")} require a main.py restart.`;
    } else {
      warnEl.style.display = "none";
    }

    // Show restart reminder modal if any restart-required setting was changed
    const newInterval = updates["SCRAPE_INTERVAL_HOURS"];
    const newJitter = updates["JITTER_SECONDS"];
    const intervalChanged = newInterval !== oldInterval;
    const jitterChanged = JSON.stringify(newJitter) !== JSON.stringify(oldJitter);
    if (intervalChanged || jitterChanged) {
      showRestartModal({ interval: [oldInterval, newInterval], jitter: [oldJitter, newJitter] });
    }
    // Update the tracked values so future saves compare against the new values
    window._originalScrapeInterval = newInterval;
    window._originalJitter = newJitter;

  } catch (err) {
    toast("Failed to save settings: " + err.message, "error");
  }
}

// ── Restart reminder modal ─────────────────────────────────────────────────────

function showRestartModal(changes) {
  const modal = document.getElementById("restart-modal");
  const body = modal.querySelector(".restart-modal__body");
  const parts = [];
  if (changes.interval[0] !== changes.interval[1]) {
    parts.push(`Scrape Interval from <strong>${changes.interval[0]}</strong> to <strong>${changes.interval[1]}</strong> hours`);
  }
  if (changes.jitter[0] !== changes.jitter[1]) {
    parts.push(`Jitter from <strong>${changes.jitter[0]}</strong> to <strong>${changes.jitter[1]}</strong> seconds`);
  }
  body.innerHTML = `<p>You changed ${parts.join(" and ")}.</p>` +
    `<p class="restart-modal__hint">The scheduler runs inside <code>main.py</code>. Restart it for the new settings to take effect.</p>`;
  modal.style.display = "flex";
}

function closeRestartModal() {
  document.getElementById("restart-modal").style.display = "none";
}

async function resetSettings() {
  if (!confirm("Reset all settings to defaults? This will clear your settings.json.")) {
    return;
  }

  try {
    await fetch("/api/settings", {
      method: "DELETE",
    });

    // Reload the page to pick up defaults
    window.location.reload();
  } catch (err) {
    toast("Failed to reset: " + err.message, "error");
  }
}
