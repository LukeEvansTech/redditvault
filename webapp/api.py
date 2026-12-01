"""JSON routes: the API-key routes the sync CronJob calls, and the key management the page uses."""

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from . import store
from .api_auth import ApiError, api_user, browser_guard, generate_api_key

router = APIRouter()


@router.post("/api/item/{item_id}/state")
def update_item_state(
    item_id: str, state: dict = Body(...), user: store.User = Depends(api_user)
):
    """Update item state (reviewed, notes, archived)."""
    if store.get_item(user.id, item_id) is None:
        raise HTTPException(404)

    item = store.set_state(user.id, item_id, state)
    assert item is not None  # checked above

    return {
        "success": True,
        "state": {
            "reviewed": item.reviewed,
            "archived": item.archived,
            "notes": item.notes,
        },
    }


@router.get("/api/stats")
def stats(user: store.User = Depends(api_user)):
    """Get statistics."""
    return {
        **store.user_stats(user.id),
        "last_sync": user.last_sync_at.isoformat() if user.last_sync_at else None,
        "sync_in_progress": user.sync_in_progress,
    }


@router.post("/api/sync")
def trigger_sync(body: dict | None = Body(None), user: store.User = Depends(api_user)):
    """Trigger a sync of saved items."""
    from .sync import (  # pylint: disable=import-outside-toplevel
        ALREADY_RUNNING,
        sync_running,
        sync_user_items,
    )

    if sync_running():
        return JSONResponse({"error": ALREADY_RUNNING}, status_code=409)

    result = sync_user_items(user.id, bool(body and body.get("full", False)))
    if result.get("error") == ALREADY_RUNNING:  # lost the race to the schedule
        return JSONResponse(result, status_code=409)
    return result


@router.post("/api/item/{item_id}/unsave")
def unsave_item(item_id: str, user: store.User = Depends(api_user)):
    """Unsave an item on Reddit and mark the local row archived."""
    from .sync import unsave_user_item  # pylint: disable=import-outside-toplevel

    result = unsave_user_item(user.id, item_id)
    return JSONResponse(result, status_code=400 if "error" in result else 200)


@router.get("/api/sync/status")
def sync_status(user: store.User = Depends(api_user)):
    """Get current sync status."""
    return {
        "sync_in_progress": user.sync_in_progress,
        "last_sync": user.last_sync_at.isoformat() if user.last_sync_at else None,
    }


def _owner() -> store.User:
    """The vault's one account. The key routes are the page's: the gateway signs the person in."""
    user = store.find_user()
    if user is None:
        raise ApiError(409, "Connect Reddit first")
    return user


@router.post("/api/keys", dependencies=[Depends(browser_guard)])
def create_api_key(body: dict | None = Body(None)):
    """Create a new API key."""
    user = _owner()
    name = ((body or {}).get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "Key name is required"}, status_code=400)

    raw_key, key_hash = generate_api_key()
    api_key = store.create_api_key(user.id, key_hash, name)

    return {
        "id": api_key.id,
        "name": api_key.name,
        "key": raw_key,
        "created_at": api_key.created_at.isoformat(),
    }


@router.get("/api/keys", dependencies=[Depends(browser_guard)])
def list_api_keys():
    """List the account's API keys (masked)."""
    return [
        {
            "id": k.id,
            "name": k.name,
            "created_at": k.created_at.isoformat(),
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            "is_active": k.is_active,
        }
        for k in store.list_api_keys(_owner().id)
    ]


@router.delete("/api/keys/{key_id}", dependencies=[Depends(browser_guard)])
def revoke_api_key(key_id: int):
    """Revoke an API key."""
    if not store.revoke_api_key(_owner().id, key_id):
        raise HTTPException(404)
    return {"success": True}
