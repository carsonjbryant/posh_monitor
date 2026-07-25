"""Recommender API routes."""

import threading

from flask import Blueprint, jsonify, request

from viewer_shared import _recommender_state

recommender_bp = Blueprint("recommender", __name__)


@recommender_bp.route("/api/recommend", methods=["POST"])
def api_recommend():
    """
    Kick off the recommender in a background thread.
    Returns immediately — poll /api/recommend/status for progress.
    """
    if _recommender_state["running"]:
        return jsonify({"ok": False, "error": "Recommender is already running."}), 409

    force   = request.get_json(silent=True, force=True) or {}
    force_p = bool(force.get("force_profile", False))
    limit   = force.get("limit", None)

    def _run():
        from recommender import run_recommender
        _recommender_state.update({
            "running": True, "progress": 0, "total": 0,
            "status": "running", "message": "Building taste profile…",
        })
        try:
            def _progress(current, total):
                _recommender_state["progress"] = current
                _recommender_state["total"]    = total
                if current == 0:
                    _recommender_state["message"] = "Building taste profile…"
                elif current > _recommender_state.get("_last_total", 0):
                    _recommender_state["_phase"] = "scoring"
                    _recommender_state["message"] = f"Scoring listing {current} of {total}…"
                else:
                    _recommender_state["message"] = f"Building taste profile: {current}/{total} listings…"
                _recommender_state["_last_total"] = total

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
        except Exception as exc:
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
