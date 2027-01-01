"""Recommender API routes."""

import logging
import threading

from flask import Blueprint, jsonify, request

from viewer_shared import _recommender_state

log = logging.getLogger(__name__)

recommender_bp = Blueprint("recommender", __name__)

# Upper bound for the per-run scoring limit (finding 2.7).
MAX_SCORE_LIMIT = 500

# Guards the check-and-claim of the running flag (finding 5.7): the old code
# checked _recommender_state["running"] in the request handler and set it in
# a background thread, so two simultaneous requests could both pass the
# check and start two runs.
_state_lock = threading.Lock()


@recommender_bp.route("/api/recommend", methods=["POST"])
def api_recommend():
    """
    Kick off the recommender in a background thread.
    Returns immediately — poll /api/recommend/status for progress.
    """
    force   = request.get_json(silent=True, force=True) or {}
    force_p = bool(force.get("force_profile", False))
    limit   = force.get("limit", None)
    if limit is not None:
        # Unvalidated limits used to flow straight into the SQL LIMIT
        # clause (finding 2.7): strings crashed the scoring query,
        # negatives silently meant "every row".
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "limit must be a whole number."}), 400
        limit = max(1, min(MAX_SCORE_LIMIT, limit))

    # Claim the run slot atomically (finding 5.7): running=True is set before
    # responding, so a second request can never slip between the check and
    # the thread starting. Invalid input above is rejected without claiming.
    with _state_lock:
        if _recommender_state["running"]:
            return jsonify({"ok": False, "error": "Recommender is already running."}), 409
        _recommender_state.update({
            "running": True, "progress": 0, "total": 0,
            "status": "running", "message": "Building taste profile…",
        })

    def _run():
        from recommender import run_recommender
        try:
            def _progress(phase, current, total):
                # The phase comes from the callback, not from guessing with
                # counters — the old heuristic mislabelled both directions
                # (finding 2.8).
                _recommender_state["progress"] = current
                _recommender_state["total"]    = total
                if phase == "scoring":
                    _recommender_state["message"] = f"Scoring listing {current} of {total}…"
                elif current == 0:
                    _recommender_state["message"] = "Building taste profile…"
                else:
                    _recommender_state["message"] = f"Building taste profile: {current}/{total} listings…"

            result = run_recommender(
                force_profile=force_p,
                limit=limit,
                progress_cb=_progress,
                rescore_all=False,
            )
            if result["ok"]:
                _recommender_state["status"]  = "done"
                _recommender_state["message"] = (
                    f"Done — scored {result['scored']} listings, "
                    f"{result['skipped']} skipped."
                )
            else:
                _recommender_state["status"]  = "error"
                _recommender_state["message"] = result.get("error", "Unknown error")
        except Exception as exc:  # the thread must record the error in shared state, or the UI sticks on "running"
            log.exception("Recommender run failed")
            _recommender_state["status"]  = "error"
            _recommender_state["message"] = str(exc)
        finally:
            _recommender_state["running"] = False

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "message": "Recommender started."})


@recommender_bp.route("/api/recommend/status")
def api_recommend_status():
    """Return current recommender progress."""
    return jsonify(dict(_recommender_state))
