"""
recommender.py — Personal listing recommender powered by a local Ollama model.

Workflow:
  1. build_taste_profile()  — reads all saved (interested=1) listings from DB,
                               sends titles + images to the LLM, and caches a
                               structured taste profile to data/taste_profile.json
  2. score_listings()       — scores unscored, non-downvoted listings against
                               the taste profile (each listing is scored once);
                               writes score + reason to DB. The --rescore-all
                               and --rescore-downvoted flags re-score older ones.

Both steps can be triggered:
  - From viewer.py via the /api/recommend route (button in UI)
  - From the CLI:
      python recommender.py [--profile-only] [--limit N]
      python recommender.py --rescore-all           # rescore every listing
      python recommender.py --rescore-downvoted     # dev: rescore downvoted only

Requirements:
  - Ollama running:  ollama serve
  - Model pulled:    (loaded automatically on first use via Ollama API)
  - pip install ollama
"""

import argparse
import base64
import json
import logging
import math
import sys
from datetime import UTC, datetime
from io import BytesIO

import ollama
from PIL import Image

from config import DATA_DIR, IMAGE_DIR  # paths are not user-configurable
from settings import get_settings
from storage import connect as _connect
from storage import init_db

log = logging.getLogger(__name__)
log.addHandler(logging.NullHandler())

# ── Configuration ──────────────────────────────────────────────────────────────

def _model_field(entry, key):
    """Read one field from a model entry — dict-style or attribute-style.

    The ollama client's Model entries support both access styles, but test
    fakes and older response shapes may only support one, so try the dict
    path first and fall back to getattr.
    """
    if isinstance(entry, dict):
        return entry.get(key)
    return getattr(entry, key, None)


def _unload_model(cfg: dict) -> None:
    """Unload the Ollama model to free memory after scoring completes.

    Sends a generate request with keep_alive="0s", which unloads the model
    immediately after completing (effectively unloading it). When the model
    is not loaded the request is skipped entirely, so calling this on paths
    that never touched Ollama (finding 5.5) costs nothing.
    """
    model = cfg["OLLAMA_MODEL"]
    try:
        raw = ollama.ps()
        # Return shape varies by ollama client version: newer ones return a
        # typed object exposing .models, older ones plain dicts/lists. The
        # .models read is essential — iterating the typed object yields
        # (key, value) tuples, which crashed the check and silently skipped
        # the unload (found in post-merge testing).
        models = getattr(raw, "models", None)
        if models is None:
            models = (raw.get("models") or []) if isinstance(raw, dict) else (raw or [])
        loaded = any(
            _model_field(m, "name") == model or _model_field(m, "model") == model
            for m in models
        )
        if not loaded:
            log.debug("Model %s not loaded — nothing to unload", model)
            return
        ollama.generate(
            model=model,
            prompt="_unload_",  # Placeholder prompt (ignored when keep_alive=0)
            stream=False,
            keep_alive="0s",
        )
        log.info("Model unloaded — memory freed")
    except Exception as exc:  # noqa: BLE001 — cleanup is best-effort; unloading must never raise into the caller
        # A failed unload leaves the model (and its VRAM) resident until
        # Ollama's own keep-alive timer fires — loud enough to notice.
        log.warning(
            "Model unload failed: %s — model stays loaded until Ollama's keep-alive expires",
            exc,
        )


PROFILE_FILE = DATA_DIR / "taste_profile.json"

# ── DB helpers ─────────────────────────────────────────────────────────────────

def _strip_json_fences(raw: str) -> str:
    """Strip markdown code fences from LLM JSON output."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        raw = raw.removeprefix("json")
    return raw.strip()


def _truncate_desc(desc: str | None, max_len: int = 200) -> str:
    """Truncate a description to max_len characters, appending '...' if truncated."""
    if not desc:
        return ""
    if len(desc) > max_len:
        return desc[:max_len] + "..."
    return desc


def _fmt_price(price) -> str:
    """Format a price for display, or return a fallback string."""
    return f"${price:.0f}" if price else "no price"


# ── Image helpers ──────────────────────────────────────────────────────────────

def _load_image_b64(local_image: str | None) -> str | None:
    """Load a local image file and return it as a base64 string, or None.

    WebP files are converted to PNG in-memory because the Ollama API's
    base64 image transport does not support WebP reliably.
    """
    if not local_image:
        return None
    path = IMAGE_DIR / local_image
    if not path.exists():
        return None
    try:
        if local_image.lower().endswith(".webp"):
            img = Image.open(path)
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            buf = BytesIO()
            img.save(buf, format="PNG")
            return base64.b64encode(buf.getvalue()).decode("utf-8")
        return base64.b64encode(path.read_bytes()).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 — PIL and file I/O raise a wide family; one bad image is skipped, not fatal
        log.warning("Could not load image %s [%s]: %s", local_image, type(exc).__name__, exc)
        return None


# ── Phase 1: Taste profile ─────────────────────────────────────────────────────

PROFILE_SYSTEM = """You are a personal fashion assistant. Analyze the user's LIKED (saved) and
DOWNVOTED (explicitly rejected) listings to extract a precise taste profile.
Downvoted listings are strong negative signals — weigh them heavily when
populating avoided_brands and avoided_styles.

User notes are strong preference signals. "Love the fabric" means they value
material quality. "Too boxy" means they prefer fitted fits. Use notes to infer
preferences that titles alone cannot reveal.

Return ONLY a valid JSON object with these exact keys:
{
  "preferred_brands":     ["list", "of", "brands", "ranked by frequency in liked"],
  "avoided_brands":       ["brands appearing in downvoted listings or clearly disliked"],
  "price_ceiling":        <number or null>,
  "style_keywords":       ["slim fit", "linen", "minimalist", etc from liked],
  "avoided_styles":       ["graphics", "oversized", etc — infer strongly from downvotes"],
  "preferred_conditions": ["NWT", "Like New", etc],
  "color_palette":        ["navy", "white", "earth tones", etc from liked],
  "pattern_notes":        "concise summary of both likes AND dislikes"
}
No commentary, no markdown, no explanation. JSON only."""

PROFILE_USER_HEADER = """Here are the user's listings split into LIKED and DOWNVOTED sets.
Liked: {n_liked} listings. Downvoted: {n_downvoted} listings.
Use both sets to build an accurate taste profile JSON.\n\n"""


def _saved_listings_for_profile() -> list[dict]:
    """Fetch all saved listings with title, price, size, NWT flag, and image.

    A listing that is both saved and downvoted belongs to the DOWNVOTED set
    only (finding 5.8: downvote wins) — feeding it to both sets sent the LLM
    contradictory signal.
    """
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT listing_id, title, price, size, is_nwt, local_image, notes, description
              FROM listings
             WHERE interested = 1
               AND (downvoted IS NULL OR downvoted = 0)
             ORDER BY scraped_at DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def _downvoted_listings_for_profile() -> list[dict]:
    """Fetch all downvoted listings for use as negative examples."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT listing_id, title, price, size, is_nwt, local_image, notes, description
              FROM listings
             WHERE downvoted = 1
             ORDER BY scraped_at DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def _profile_is_stale() -> bool:
    """
    Return True if the profile should be regenerated.
    Criteria: profile file missing, or number of saved OR downvoted listings
    has changed since the profile was last built.
    """
    if not PROFILE_FILE.exists():
        return True
    try:
        cached = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
        meta             = cached.get("_meta", {})
        cached_saved     = meta.get("saved_count",     0)
        cached_downvoted = meta.get("downvoted_count", 0)
        cached_sn        = meta.get("saved_notes_count",     0)
        cached_dn        = meta.get("downvoted_notes_count", 0)
        with _connect() as conn:
            current_saved = conn.execute(
                "SELECT COUNT(*) FROM listings WHERE interested = 1"
            ).fetchone()[0]
            current_downvoted = conn.execute(
                "SELECT COUNT(*) FROM listings WHERE downvoted = 1"
            ).fetchone()[0]
            cur_sn = conn.execute(
                "SELECT COUNT(*) FROM listings WHERE interested = 1 AND notes != ''"
            ).fetchone()[0]
            cur_dn = conn.execute(
                "SELECT COUNT(*) FROM listings WHERE downvoted = 1 AND notes != ''"
            ).fetchone()[0]
        return (current_saved != cached_saved) or (current_downvoted != cached_downvoted) \
            or (cur_sn != cached_sn) or (cur_dn != cached_dn)
    except Exception as exc:  # noqa: BLE001 — any hiccup reading the cache counts as "stale" and triggers a rebuild
        log.debug("Cache staleness check failed (%s) — treating profile as stale", exc)
        return True


def build_taste_profile(force: bool = False, progress_cb=None) -> tuple[dict, str | None]:
    """
    Build (or load from cache) the user's taste profile.

    Returns:
        (profile, error) — on success, error is None; on failure, profile
        is {} and error explains why.
    """
    cfg = get_settings()

    if not force and not _profile_is_stale():
        log.info("Taste profile is current — loading from cache")
        cached = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
        profile = cached.get("profile", {})
        if not profile:
            return {}, "cached profile is empty or missing 'profile' key"
        return profile, None

    saved     = _saved_listings_for_profile()
    downvoted = _downvoted_listings_for_profile()

    if not saved:
        error = "no saved listings found — save at least one listing first"
        log.warning(error)
        return {}, error

    log.info(
        "Building taste profile from %d saved + %d downvoted listings …",
        len(saved), len(downvoted),
    )

    total_items = len(saved) + len(downvoted)
    if progress_cb:
        progress_cb(0, total_items)

    # Build the user message header
    lines = [PROFILE_USER_HEADER.format(
        n_liked=len(saved), n_downvoted=len(downvoted)
    )]
    images_b64 = []

    # Liked listings — sort so most informative notes appear first
    saved.sort(key=lambda x: len(x.get("notes") or ""), reverse=True)
    lines.append("=== LIKED (saved) ===")
    for i, item in enumerate(saved, 1):
        nwt_tag = " [NWT]" if item["is_nwt"] else ""
        price = _fmt_price(item["price"])
        note_text = f" | Note: {item['notes']}" if item.get("notes") else ""
        desc_text = f" | Desc: {_truncate_desc(item.get('description'))}"
        lines.append(
            f"{i}. {item['title'] or '(no title)'} — {price} — "
            f"Size {item['size'] or '?'}{nwt_tag}{note_text}{desc_text}"
        )
        if len(images_b64) < cfg["MAX_PROFILE_IMAGES"]:
            b64 = _load_image_b64(item["local_image"])
            if b64:
                images_b64.append(b64)
        if progress_cb:
            progress_cb(i, total_items)

    # Downvoted listings — sort so most informative notes appear first
    downvoted.sort(key=lambda x: len(x.get("notes") or ""), reverse=True)
    if downvoted:
        lines.append("\n=== DOWNVOTED (disliked) ===")
        for i, item in enumerate(downvoted, 1):
            nwt_tag = " [NWT]" if item["is_nwt"] else ""
            price = _fmt_price(item["price"])
            note_text = f" | Note: {item['notes']}" if item.get("notes") else ""
            desc_text = f" | Desc: {_truncate_desc(item.get('description'))}"
            lines.append(
                f"{i}. {item['title'] or '(no title)'} — {price} — "
                f"Size {item['size'] or '?'}{nwt_tag}{note_text}{desc_text}"
            )
            if len(images_b64) < cfg["MAX_PROFILE_IMAGES"] * 2:
                b64 = _load_image_b64(item["local_image"])
                if b64:
                    images_b64.append(b64)
            if progress_cb:
                progress_cb(i + len(saved), total_items)

    user_text = "\n".join(lines)

    # Build Ollama message with images
    message = {"role": "user", "content": user_text}
    if images_b64:
        message["images"] = images_b64
        log.info("Attaching %d images to profile prompt", len(images_b64))

    try:
        client = ollama.Client(timeout=cfg["TASTE_PROFILE_TIMEOUT_S"])
        response = client.chat(
            model=cfg["OLLAMA_MODEL"],
            messages=[
                {"role": "system", "content": PROFILE_SYSTEM},
                message,
            ],
            options={"temperature": 0.1},
            think=False,
        )
        raw = _strip_json_fences(response["message"]["content"])

        profile = json.loads(raw)

    except json.JSONDecodeError as exc:
        error = f"LLM returned invalid JSON: {exc}"
        log.error(error)
        log.debug("Raw response: %s", raw)
        return {}, error
    except Exception as exc:  # client/response shapes vary by Ollama version; report, don't crash the pipeline
        error = f"Ollama call failed: {exc}"
        # log.exception adds the server-side traceback; the returned string
        # stays a clean one-liner for the API status message.
        log.exception(error)
        return {}, error

    # Cache to disk with metadata
    cache_obj = {
        "_meta": {
            "generated_at":       datetime.now(UTC).isoformat(),
            "saved_count":        len(saved),
            "downvoted_count":    len(downvoted),
            "saved_notes_count":  len([s for s in saved if s.get("notes")]),
            "downvoted_notes_count": len([d for d in downvoted if d.get("notes")]),
            "model":              cfg["OLLAMA_MODEL"],
        },
        "profile": profile,
    }
    PROFILE_FILE.write_text(
        json.dumps(cache_obj, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    log.info("Taste profile saved to %s", PROFILE_FILE)
    return profile, None


# ── Phase 2: Listing scoring ───────────────────────────────────────────────────

SCORE_SYSTEM = """
You are a personal fashion recommender. You will be given a user's taste profile
and a single new clothing listing. Score how well the listing matches the user's taste.

You may also be given reference notes the user wrote on saved listings.
Use these to compare the new listing against explicit preferences the
user has stated. A note like "love the fabric" on a similar item means
fabric quality matters to this user.

Return ONLY a valid JSON object:
{
  "score": <integer 0-10>,
  "reason": "<one concise sentence explaining the score>"
}
No commentary, no markdown, no explanation. JSON only."""

SCORE_USER = """User taste profile:
{profile_json}

{reference_notes}
New listing to score:
  Title: {title}
  Price: {price}
  Size: {size}
  NWT: {is_nwt}
  Description: {description}

Score this listing against the user's taste profile."""


def _top_notes_for_scoring(limit: int = 25) -> list[tuple[str, str]]:
    """Return up to N (title, notes) pairs from saved listings with non-empty notes."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT title, notes FROM listings WHERE interested = 1 AND notes != '' "
            "ORDER BY LENGTH(notes) DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [(dict(r)["title"], dict(r)["notes"]) for r in rows]


def _listings_to_score(
    limit: int | None = None,
    rescore_all: bool = False,
    rescore_downvoted: bool = False,
) -> list[dict]:
    """Fetch listings to score.

    Args:
        rescore_all:        If True, score all listings regardless of
                            whether they already have a score.
        rescore_downvoted:  If True, score only downvoted listings.
    """
    if rescore_downvoted:
        where = "downvoted = 1"
    elif rescore_all:
        where = "1=1"
    else:
        where = "score IS NULL AND (downvoted IS NULL OR downvoted = 0)"
    sql = f"""
        SELECT listing_id, title, price, size, is_nwt, local_image, description
          FROM listings
         WHERE {where}
         ORDER BY scraped_at DESC
    """
    if limit is not None:
        sql += " LIMIT ?"
    with _connect() as conn:
        rows = conn.execute(sql, (limit,) if limit is not None else ()).fetchall()
    return [dict(r) for r in rows]


def score_listings(
    profile: dict,
    limit: int | None = None,
    progress_cb=None,
    rescore_all: bool = False,
    rescore_downvoted: bool = False,
) -> tuple[int, int]:
    """
    Score listings against the given taste profile.

    Args:
        profile:           Taste profile dict from build_taste_profile()
        limit:             Max listings to score in this run (None = all)
        progress_cb:       Optional callable(current, total) for progress reporting
        rescore_all:       If True, rescore all listings regardless of score status
        rescore_downvoted: If True, rescore only downvoted listings

    Returns:
        (scored_count, skipped_count)
    """
    cfg = get_settings()
    if not profile:
        log.warning("Empty taste profile — skipping scoring")
        return 0, 0

    listings = _listings_to_score(
        limit, rescore_all=rescore_all, rescore_downvoted=rescore_downvoted,
    )
    if not listings:
        log.info("No unscored listings found")
        return 0, 0

    log.info("Scoring %d listings …", len(listings))
    profile_json = json.dumps(profile, ensure_ascii=False)

    # Fetch reference notes once — reused for every listing
    top_notes = _top_notes_for_scoring()
    if top_notes:
        notes_section = "For reference, here are notes the user wrote on saved listings:\n"
        for title, note in top_notes:
            notes_section += f'  "{title[:80]}...": {note}\n'
    else:
        notes_section = ""

    scored = 0
    skipped = 0

    # Reuse one Ollama client and one DB connection for the entire run
    client = ollama.Client(timeout=cfg["SCORING_TIMEOUT_S"])
    with _connect() as conn:
        for i, item in enumerate(listings, 1):
            if progress_cb:
                progress_cb(i, len(listings))

            price_str = _fmt_price(item["price"]) if item["price"] else "unknown"
            desc = _truncate_desc(item.get("description"))
            user_text = SCORE_USER.format(
                profile_json    = profile_json,
                reference_notes = notes_section,
                title           = item["title"] or "(no title)",
                price           = price_str,
                size            = item["size"] or "unknown",
                is_nwt          = "Yes" if item["is_nwt"] else "No",
                description     = desc,
            )

            message = {"role": "user", "content": user_text}

            # Attach image if available
            b64 = _load_image_b64(item["local_image"])
            if b64:
                message["images"] = [b64]

            try:
                response = client.chat(
                    model=cfg["OLLAMA_MODEL"],
                    messages=[
                        {"role": "system", "content": SCORE_SYSTEM},
                        message,
                    ],
                    options={"temperature": 0.1},
                    think=False,
                )
                raw = _strip_json_fences(response["message"]["content"])

                result = json.loads(raw)
                score  = float(result["score"])
                # LLM output hardening (finding 5.6): clamp into the 0-10
                # range the rest of the app assumes — a raw 42 used to
                # create histogram buckets outside the 0-10 labels.
                # NaN/Infinity (which json.loads accepts) count as malformed
                # output and skip like bad JSON.
                if math.isnan(score) or math.isinf(score):
                    raise ValueError(f"non-finite score: {score}")
                score = max(0.0, min(10.0, score))
                # reason=null used to store the literal string "None"
                reason = str(result.get("reason") or "")

            except json.JSONDecodeError as exc:
                log.warning("Invalid JSON for listing %s: %s", item["listing_id"], exc)
                skipped += 1
                continue
            except Exception as exc:  # noqa: BLE001 — per-listing resilience: one bad LLM response skips one listing, not the run
                log.error("Ollama error scoring %s [%s]: %s", item["listing_id"], type(exc).__name__, exc)
                skipped += 1
                continue

            # Write score to DB. Commit after every listing: one transaction
            # held across the whole Ollama loop locked out viewer writes for
            # minutes (finding 2.2), and a crash mid-run used to discard all
            # scoring work done so far.
            conn.execute(
                "UPDATE listings SET score = ?, score_reason = ? WHERE listing_id = ?",
                (score, reason, item["listing_id"]),
            )
            conn.commit()

            log.info(
                "  [%d/%d] %s → %.0f/10  %s",
                i, len(listings),
                item["listing_id"],
                score,
                reason[:60],
            )
            scored += 1

    log.info("Scoring complete — %d scored, %d skipped", scored, skipped)

    return scored, skipped


# ── Combined entry point ───────────────────────────────────────────────────────

def run_recommender(
    force_profile: bool = False,
    limit: int | None = None,
    progress_cb=None,
    rescore_all: bool = False,
    rescore_downvoted: bool = False,
) -> dict:
    """
    Full recommender pipeline: build profile → score listings.

    Args:
        force_profile:     Force rebuild the taste profile
        limit:             Max listings to score (None = all)
        progress_cb:       Optional callable(phase, current, total) where phase
                           is "profile" or "scoring"
        rescore_all:       Rescore all listings, not just unscored
        rescore_downvoted: Rescore only downvoted listings (dev option)

    Returns:
        Summary dict suitable for returning as a JSON API response.
    """
    cfg = get_settings()

    # Install a StreamHandler on the root logger if no handlers exist yet
    # (i.e. when run as CLI). When imported from viewer.py, the root logger
    # already has stdout + FileHandler from viewer.py's basicConfig, so we
    # let the recommender logger propagate there instead of duplicating.
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        root_logger.addHandler(logging.StreamHandler(sys.stdout))
        root_logger.setLevel(logging.INFO)

    # Wrap the caller's callback so it learns which phase is running —
    # inferring the phase from counters alone mislabels both directions
    # (finding 2.8).
    def _phase_cb(phase):
        def cb(current, total):
            progress_cb(phase, current, total)
        return cb

    profile_cb = _phase_cb("profile") if progress_cb else None
    scoring_cb = _phase_cb("scoring") if progress_cb else None

    profile, build_error = build_taste_profile(force=force_profile, progress_cb=profile_cb)

    # Finding 5.5: the model must be unloaded on every exit path. Previously
    # the early return below and any exception from score_listings skipped
    # the unload, leaving the model loaded after a failed run.
    try:
        if not profile:
            return {
                "ok": False,
                "error": build_error or "Could not build taste profile — do you have saved listings?",
            }

        scored, skipped = score_listings(
            profile, limit=limit, progress_cb=scoring_cb,
            rescore_all=rescore_all, rescore_downvoted=rescore_downvoted,
        )

        return {
            "ok":      True,
            "scored":  scored,
            "skipped": skipped,
            "profile": profile,
        }
    finally:
        # _unload_model is a no-op when the model was never loaded
        _unload_model(cfg)


# ── CLI ────────────────────────────────────────────────────────────────────────

def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )

    parser = argparse.ArgumentParser(description="Poshmark Recommender")
    parser.add_argument(
        "--profile-only",
        action="store_true",
        help="Only rebuild the taste profile, do not score listings",
    )
    parser.add_argument(
        "--force-profile",
        action="store_true",
        help="Force rebuild the taste profile even if it is current",
    )
    parser.add_argument(
        "--rescore-all",
        action="store_true",
        help="Rescore all listings (not just unscored ones, including downvoted)",
    )
    parser.add_argument(
        "--rescore-downvoted",
        action="store_true",
        help="Dev: rescore only downvoted listings",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max number of listings to score (default: all)",
    )
    args = parser.parse_args()

    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be >= 1; omit the flag to score all listings")

    # Single migration authority: guarantee the full schema before any query.
    init_db()

    if args.profile_only:
        profile, error = build_taste_profile(force=args.force_profile)
        if profile:
            print("\nTaste profile:\n")
            print(json.dumps(profile, indent=2, ensure_ascii=False))
        else:
            print(f"Failed to build profile: {error or 'unknown reason'}")
        # Finding 5.5: --profile-only talks to Ollama but never unloaded the
        # model afterwards.
        _unload_model(get_settings())
    else:
        result = run_recommender(
            force_profile=args.force_profile,
            limit=args.limit,
            rescore_all=args.rescore_all,
            rescore_downvoted=args.rescore_downvoted,
        )
        if result["ok"]:
            print(f"\n✓ Scored {result['scored']} listings "
                  f"({result['skipped']} skipped)\n")
            print("Taste profile used:\n")
            print(json.dumps(result["profile"], indent=2, ensure_ascii=False))
        else:
            print(f"\n✗ {result['error']}")


if __name__ == "__main__":
    main()