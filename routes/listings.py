"""Listings, review, and related API routes."""

from flask import Blueprint, jsonify, request

from viewer_shared import _connect

listings_bp = Blueprint("listings", __name__)


@listings_bp.route("/api/listings")
def api_listings():
    nwt        = request.args.get("nwt")           # "1" | "0" | ""
    reviewed   = request.args.get("reviewed")      # "1" | "0" | ""
    interested = request.args.get("interested")    # "1" | "0" | ""
    min_price  = request.args.get("min_price", type=float)
    max_price  = request.args.get("max_price", type=float)
    keyword    = request.args.get("keyword", "").strip()
    since      = request.args.get("since", "all")  # "1d" | "7d" | "all"
    sort       = request.args.get("sort", "newest")  # sort order

    conditions = []
    params     = []

    if nwt in ("0", "1"):
        conditions.append("is_nwt = ?")
        params.append(int(nwt))

    if reviewed in ("0", "1"):
        conditions.append("reviewed = ?")
        params.append(int(reviewed))

    if interested in ("0", "1"):
        conditions.append("interested = ?")
        params.append(int(interested))

    downvoted = request.args.get("downvoted")
    if downvoted in ("0", "1"):
        conditions.append("downvoted = ?")
        params.append(int(downvoted))

    if min_price is not None:
        conditions.append("price >= ?")
        params.append(min_price)

    if max_price is not None:
        conditions.append("price <= ?")
        params.append(max_price)

    if keyword:
        conditions.append("title LIKE ?")
        params.append(f"%{keyword}%")

    if since == "1d":
        # julianday() on both sides: scraped_at is stored as ISO-8601 with a
        # 'T' separator and offset, which string-compares above SQLite's
        # space-separated datetime() output on boundary days (finding 2.1).
        conditions.append("julianday(scraped_at) >= julianday('now', '-1 day')")
    elif since == "7d":
        conditions.append("julianday(scraped_at) >= julianday('now', '-7 days')")

    # Sort order
    order_by = {
        "newest": "scraped_at DESC",
        "oldest": "scraped_at ASC",
        "price_desc": "price DESC",
        "price_asc": "price ASC",
        "score_desc": "score DESC NULLS LAST, scraped_at DESC",
        "score_asc": "score ASC NULLS FIRST, scraped_at DESC",
    }.get(sort, "scraped_at DESC")

    # Append ORDER BY clause (always include it)
    sql_order = f" ORDER BY {order_by}"

    score_filter = request.args.get("score", "")
    if score_filter == "scored":
        conditions.append("score IS NOT NULL")
    elif score_filter == "unscored":
        conditions.append("score IS NULL")

    score_min = request.args.get("score_min", type=float)
    score_max = request.args.get("score_max", type=float)
    if score_min is not None:
        conditions.append("(score IS NOT NULL AND score >= ?)")
        params.append(score_min)
    if score_max is not None:
        conditions.append("(score IS NOT NULL AND score <= ?)")
        params.append(score_max)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    # Pagination
    limit    = request.args.get("limit",  type=int)  # None = no limit
    offset   = request.args.get("offset", type=int, default=0)

    sql = f"""
        SELECT listing_id, lister_id, title, price, size,
               is_nwt, title_says_nwt, post_url, image_url,
               local_image, scraped_at, first_seen_at,
               reviewed, interested, notes, description,
               score, score_reason, downvoted
          FROM listings
         {where}
         {sql_order}
    """

    with _connect() as conn:
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            rows = conn.execute(sql, params + [limit, offset]).fetchall()
        else:
            rows = conn.execute(sql, params).fetchall()

        # Total count (for frontend to know when to stop)
        count_sql = f"SELECT COUNT(*) FROM listings {where}"
        total = conn.execute(count_sql, params).fetchone()[0]

    return jsonify({"listings": [dict(r) for r in rows], "total": total})


@listings_bp.route("/api/review/<listing_id>", methods=["POST"])
def api_review(listing_id):
    # Whitelist — only these column names are allowed
    ALLOWED_FIELDS = {"reviewed", "interested", "notes"}
    data = request.get_json() or {}
    fields = {}
    if "reviewed"   in data: fields["reviewed"]   = int(bool(data["reviewed"]))
    if "interested" in data: fields["interested"] = int(bool(data["interested"]))
    if "notes"      in data: fields["notes"]       = str(data["notes"])

    # Defensive: strip any keys not in the whitelist (shouldn't happen, but be safe)
    fields = {k: v for k, v in fields.items() if k in ALLOWED_FIELDS}

    if not fields:
        return jsonify({"error": "No valid fields"}), 400

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    with _connect() as conn:
        conn.execute(
            f"UPDATE listings SET {set_clause} WHERE listing_id = ?",
            [*fields.values(), listing_id],
        )

    return jsonify({"ok": True})


@listings_bp.route("/api/mark-all-seen", methods=["POST"])
def api_mark_all_seen():
    with _connect() as conn:
        count = conn.execute(
            "UPDATE listings SET reviewed = 1 WHERE reviewed = 0"
        ).rowcount
    return jsonify({"ok": True, "marked": count})


@listings_bp.route("/api/downvote/<listing_id>", methods=["POST"])
def api_downvote(listing_id):
    """Toggle the downvoted flag for a listing."""
    data = request.get_json(silent=True) or {}

    with _connect() as conn:
        # Accept explicit value or toggle current state
        if "downvoted" in data:
            new_val = int(bool(data["downvoted"]))
        else:
            row = conn.execute(
                "SELECT downvoted FROM listings WHERE listing_id = ?", (listing_id,)
            ).fetchone()
            new_val = 0 if (row and row["downvoted"]) else 1

        conn.execute(
            "UPDATE listings SET downvoted = ? WHERE listing_id = ?",
            (new_val, listing_id),
        )
    return jsonify({"ok": True, "downvoted": bool(new_val)})


@listings_bp.route("/api/open/<listing_id>", methods=["POST"])
def api_open(listing_id):
    with _connect() as conn:
        row = conn.execute(
            "SELECT post_url FROM listings WHERE listing_id = ?", (listing_id,)
        ).fetchone()

    if row and row["post_url"]:
        # Auto-mark as reviewed when opened
        with _connect() as conn:
            conn.execute(
                "UPDATE listings SET reviewed = 1 WHERE listing_id = ?", (listing_id,)
            )
        # Return the URL to the frontend — JS will open it via window.open()
        # (server-side webbrowser.open is unreliable inside Flask threads)
        return jsonify({"ok": True, "url": row["post_url"]})

    return jsonify({"error": "Listing not found"}), 404
