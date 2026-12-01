"""API routes for programmatic access to saved items."""

from flask import Blueprint, abort, g, jsonify, request
from flask_login import current_user, login_required

from . import store
from .api_auth import api_auth_required, generate_api_key

api_bp = Blueprint("api", __name__)


@api_bp.route("/api/item/<item_id>/state", methods=["POST"])
@api_auth_required
def update_item_state(item_id):
    """Update item state (reviewed, notes, etc.)."""
    if store.get_item(g.api_user.id, item_id) is None:
        abort(404)

    item = store.set_state(g.api_user.id, item_id, request.json)

    return jsonify(
        {
            "success": True,
            "state": {
                "reviewed": item.reviewed,
                "archived": item.archived,
                "notes": item.notes,
            },
        }
    )


@api_bp.route("/api/stats")
@api_auth_required
def stats():
    """Get statistics."""
    counts = store.user_stats(g.api_user.id)

    return jsonify(
        {
            **counts,
            "last_sync": (
                g.api_user.last_sync_at.isoformat() if g.api_user.last_sync_at else None
            ),
            "sync_in_progress": g.api_user.sync_in_progress,
        }
    )


@api_bp.route("/api/sync", methods=["POST"])
@api_auth_required
def trigger_sync():
    """Trigger a sync of saved items."""
    from .sync import sync_running, sync_user_items

    if sync_running():
        return jsonify({"error": "Sync already in progress"}), 409

    full_sync = request.json.get("full", False) if request.json else False

    result = sync_user_items(g.api_user.id, full_sync)

    return jsonify(result)


@api_bp.route("/api/item/<item_id>/unsave", methods=["POST"])
@api_auth_required
def unsave_item(item_id):
    """Unsave an item from Reddit and remove from local database."""
    from .sync import unsave_user_item

    result = unsave_user_item(g.api_user.id, item_id)

    if "error" in result:
        return jsonify(result), 400

    return jsonify(result)


@api_bp.route("/api/sync/status")
@api_auth_required
def sync_status():
    """Get current sync status."""
    return jsonify(
        {
            "sync_in_progress": g.api_user.sync_in_progress,
            "last_sync": (
                g.api_user.last_sync_at.isoformat() if g.api_user.last_sync_at else None
            ),
        }
    )


@api_bp.route("/settings/api-keys")
@login_required
def api_keys_page():
    """API keys management page."""
    from flask import render_template

    return render_template("api_keys.html", keys=store.list_api_keys(current_user.id))


@api_bp.route("/api/keys", methods=["POST"])
@login_required
def create_api_key():
    """Create a new API key."""
    data = request.json or {}
    name = data.get("name", "").strip()
    if not name:
        return jsonify({"error": "Key name is required"}), 400

    raw_key, key_hash = generate_api_key()

    api_key = store.create_api_key(current_user.id, key_hash, name)

    return jsonify(
        {
            "id": api_key.id,
            "name": api_key.name,
            "key": raw_key,
            "created_at": api_key.created_at.isoformat(),
        }
    )


@api_bp.route("/api/keys", methods=["GET"])
@login_required
def list_api_keys():
    """List user's API keys (masked)."""
    keys = store.list_api_keys(current_user.id)
    return jsonify(
        [
            {
                "id": k.id,
                "name": k.name,
                "created_at": k.created_at.isoformat(),
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
                "is_active": k.is_active,
            }
            for k in keys
        ]
    )


@api_bp.route("/api/keys/<int:key_id>", methods=["DELETE"])
@login_required
def revoke_api_key(key_id):
    """Revoke an API key."""
    if not store.revoke_api_key(current_user.id, key_id):
        abort(404)
    return jsonify({"success": True})
