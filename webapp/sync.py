"""Reddit saved items sync service."""

import logging
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

from fieldkit import archive, collect, notify, runs

from . import media, reddit, runtime, store, threads, words
from .auth import refresh_access_token
from .categories import categorize_subreddit
from .ledger import open_ledger

RedditAPIError = reddit.RedditAPIError
log = logging.getLogger(__name__)
PAGES = 300  # sent to the archive in one sync, which takes about ten minutes


class RedditSyncService:
    """Service for syncing saved items from Reddit."""

    def __init__(self, user: store.User, config: Mapping[str, Any]):
        self.user = user
        self.cfg = reddit.Settings.from_mapping(config)
        self.patience = reddit.Patience(self.cfg)  # the 429s this sync puts up with
        self.read = 0  # items seen on Reddit, new or already stored

    def _pages(self) -> Iterator[dict]:
        """The saved pages. A 401 refreshes the token and carries on from the same page, once."""
        cursor = collect.Cursor()
        refreshed = False
        while True:
            try:
                yield from reddit.saved_pages(
                    self.cfg,
                    self._token,
                    self.user.username,
                    patience=self.patience,
                    cursor=cursor,
                )
                return
            except reddit.Unauthorized:
                if refreshed or not self._refresh():
                    raise
                refreshed = True

    @property
    def _token(self) -> str:
        return self.user.access_token or ""

    def _refresh(self) -> bool:
        return refresh_access_token(self.user, self.cfg)

    def sync_saved_items(self, full_sync: bool = False) -> tuple[int, int]:
        """
        Sync saved items from Reddit.

        Args:
            full_sync: If True, fetch all items. If False, stop at first known item.

        Returns:
            Tuple of (new_count, updated_count)
        """
        new_count = 0
        updated_count = 0

        for data in self._pages():
            items = data["data"]["children"]

            for item_data in items:
                kind = item_data["kind"]  # t3 = post, t1 = comment
                item = item_data["data"]
                self.read += 1

                existing = store.get_item(self.user.id, item["name"])

                if existing:
                    if not full_sync:
                        continue
                    self._update_item(existing, item, kind)
                    updated_count += 1
                else:
                    self._create_item(item, kind)
                    new_count += 1

        store.update_user(
            self.user.id,
            last_sync_at=datetime.now(UTC).replace(tzinfo=None),
            sync_in_progress=False,
        )

        return new_count, updated_count

    def _create_item(self, item: dict, kind: str):
        """Create a new SavedItem from Reddit data."""
        is_post = kind == "t3"

        fields = {
            "user_id": self.user.id,
            "reddit_id": item["id"],
            "reddit_fullname": item["name"],
            "item_type": "post" if is_post else "comment",
            "subreddit": item["subreddit"],
            "author": item.get("author", "[deleted]"),
            "permalink": f"https://reddit.com{item['permalink']}",
            "score": int(float(item.get("score", 0) or 0)),
            "created_utc": datetime.fromtimestamp(item["created_utc"], UTC).replace(
                tzinfo=None
            ),
            "category": categorize_subreddit(item["subreddit"]),
        }

        if is_post:
            selftext = item.get("selftext") or ""
            fields.update(
                title=item.get("title"),
                url=item.get("url"),
                selftext=selftext or None,
                is_self=item.get("is_self"),
                num_comments=(
                    int(float(item.get("num_comments") or 0))
                    if item.get("num_comments") is not None
                    else None
                ),
            )
        else:
            body = item.get("body") or ""
            fields.update(body=body or None, post_title=item.get("link_title"))

        store.insert_item(**fields)

    def _update_item(self, existing, item: dict, kind: str):
        """Update an existing saved item."""
        nc = item.get("num_comments") if kind == "t3" else None
        store.touch_item(
            existing,
            int(float(item.get("score", existing.score) or 0)),
            None if nc is None else int(float(nc)),
        )

    def copy_threads(self) -> str | None:
        """Copy every thread that is due. Returns why some could not be read, or None."""
        return self._each(
            "thread",
            store.due_threads(self.user.id),
            store.postpone_thread,
            self._copy_thread,
            store.refuse_thread,
        )

    def copy_media(self) -> str | None:
        """Fetch every picture and video in the copies that is due, as ``copy_threads``."""
        for thread_id in store.unlisted_threads():
            store.list_media(thread_id, media.in_copy(threads.load(thread_id) or {}))
        return self._each(
            "file",
            store.due_media(),
            store.postpone_media,
            self._copy_media,
            store.refuse_media,
            enough=25,  # a gallery holds 20, and all of one may be gone
        )

    def send_pages(self) -> str | None:
        """Send the pages saved posts link to, to the archive. Returns why one was not taken, or
        None; one that failed waits for the next sync."""
        token = runtime.config.get("ARCHIVE_TOKEN", "")
        if not token:
            return None
        try:
            store.queue_pages(self.user.id)
            why = archive.run(
                store.get_db(), token, "redditvault", store.linked_page, batch=PAGES
            )
        # What was saved is already stored, so nothing here may fail the sync.
        except Exception as e:  # pylint: disable=broad-exception-caught
            log.error("linked pages not sent: %s", type(e).__name__)
            why = type(e).__name__
        return why and f"The archive did not take a page ({why})"

    def _each(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        noun: str,
        due: list[str],
        postpone: Callable[[str], None],
        copy: Callable[[str], None],
        refuse: Callable[[str], None],
        enough: int = 10,
    ) -> str | None:
        """Copy each of these. Returns why some could not be, or None; those are asked for again
        tomorrow."""
        error, in_a_row, refused = None, 0, 0
        for key in due:
            postpone(key)
            try:
                copy(key)
                in_a_row = refused = 0
            except RedditAPIError as e:
                if e.status in (403, 404):
                    refuse(key)
                    in_a_row = 0
                    # a 404 is an answer about this one; only a 403 may be about the app
                    refused = refused + 1 if e.status == 403 else 0
                else:
                    error = str(e)
                    refused = 0
                    in_a_row += 1
            # One odd one must not cost the others.
            except Exception as e:  # pylint: disable=broad-exception-caught
                log.error("%s %s not copied: %s", noun, key, type(e).__name__)
                error = f"A {noun} could not be stored ({type(e).__name__})"
                refused = 0
                in_a_row += 1
            if refused == enough:  # not these: Reddit is refusing the app
                return f"Reddit refused {enough} {noun}s in a row"
            if in_a_row == 3:  # Reddit is down or limiting: leave the rest
                break
            self.cfg.sleep(0.5)
        return error

    def _copy_media(self, media_id: str) -> None:
        if media.full():
            raise RedditAPIError(words.DISK_FULL)
        store.put_media(media_id, media.fetch(media_id, *store.media_wanted(media_id)))

    def _copy_thread(self, thread_id: str) -> None:
        try:
            found = reddit.thread(self.cfg, self._token, thread_id)
        except reddit.Unauthorized:
            if not self._refresh():
                raise
            found = reddit.thread(self.cfg, self._token, thread_id)
        post, comments, missing, stopped = found
        threads.keep(self.user.id, thread_id, post, comments, missing)
        if stopped:  # what was read is kept, and the rest is asked for tomorrow
            store.postpone_thread(thread_id)
            raise stopped

    def unsave_item(
        self,
        fullname: str,
        save: bool = False,
        patience: reddit.Patience | None = None,
    ) -> bool:
        """
        Unsave an item on Reddit, or save it again.

        Args:
            fullname: Reddit fullname (e.g., t3_abc123 or t1_xyz789)
            save: Save it again instead
            patience: What is left of the person's wait, when some was already used

        Returns:
            True if successful
        """
        # Its own patience: one item's rate-limit waits must not use up the next item's.
        patience = patience or reddit.Patience(self.cfg, tap=True)
        call = reddit.save if save else reddit.unsave
        try:
            call(self.cfg, self._token, fullname, patience)
        except reddit.Unauthorized:
            if not refresh_access_token(self.user, patience.limit(self.cfg)):
                raise
            call(self.cfg, self._token, fullname, patience)
        return True


def sync_running() -> bool:
    """True when another sync is alive. The file lock is the truth: the persisted
    ``sync_in_progress`` flag survives a dead worker, so it is never trusted on its own.
    """
    return runs.busy(open_ledger())


ALREADY_RUNNING = "Sync already in progress"


def sync_user_items(
    user_id: int, full_sync: bool = False, trigger: str = "manual", alert: bool = True
) -> dict:
    """
    Sync saved items for a user, in this thread.

    Args:
        user_id: The user's database ID
        full_sync: Whether to do a full sync or incremental
        trigger: What started it, as the run ledger records it
        alert: Whether a failed sync sends its "Problem:" alert (off for ``sync --no-notify``)

    Returns:
        Dict with status and counts
    """
    user = store.get_user(user_id)

    if not user:
        return {"error": "User not found"}

    ledger = open_ledger()
    started = False
    try:
        with runs.only(ledger) as mine:
            if not mine:
                return {"error": ALREADY_RUNNING}
            started = True
            # Holding the lock means no sync is alive, so a true flag is stale: _run_sync
            # resets it.
            return _run_sync(ledger, user, full_sync, trigger, alert)
    except Exception as e:
        # Taking the lock writes to the ledger; once the sync started, it sent its own alert.
        if alert and not started:
            _alert("", e)
        raise


NOT_CONNECTED = "not-connected"


def synced(user_id: int, trigger: str) -> bool:
    """An incremental sync in this thread: False when another sync holds the lock, True when
    this one ran (its run records whether it succeeded)."""
    return sync_user_items(user_id, False, trigger).get("error") != ALREADY_RUNNING


def start(trigger: str = "manual") -> bool | str:
    """Start an incremental sync of the vault's account on a background thread, as
    ``runs.begin`` answers: True once it holds the lock, False when another sync holds it, or
    ``not-connected`` when no account is connected. Run now, the phone, connecting and the
    start-up catch-up all start it here; the sync takes the lock itself."""
    user = store.find_user()
    if user is None:
        return NOT_CONNECTED
    return runs.begin(open_ledger(), lambda t: synced(user.id, t), trigger)


def scheduled_sync(trigger: str = "schedule") -> bool:
    """The daily job: an incremental sync of the vault's one account, if it is connected.
    False only when another sync holds the lock: ``runs.scheduled`` then asks again."""
    user = store.find_user()
    if user is None:
        log.info("Scheduled sync skipped: Reddit is not connected")
        return True
    error = sync_user_items(user.id, False, trigger).get("error")
    if error == ALREADY_RUNNING:
        return False
    if error:
        log.error("Scheduled sync failed: %s", error)
    return True


def _alert(message: str, crash: BaseException | None) -> str:
    """The failed sync's alert: fieldkit's for a crash, else the run's own error. Returns the
    send's answer and never raises."""
    c = runtime.common
    if crash is not None:
        return notify.crashed(runtime.db, c, crash, noun="sync")
    return notify.send(
        c.apprise_urls,
        words.SYNC_FAILED_ALERT,
        message,
        c.link("/runs"),
        words.OPEN_RUNS,
        db=runtime.db,
        common=c,
        collapse="sync-failed",
    )


def _run_sync(
    ledger, user: store.User, full_sync: bool, trigger: str, alert: bool = True
) -> dict:
    """The sync itself, recorded in the run ledger as one run with one source, ``reddit``.
    A failed sync sends its alert first, so a ledger write that fails cannot silence it.
    """
    run_id = None
    sent = None  # the alert's answer: one alert a sync, even if finishing the run then fails
    first = None  # and one error: a retry after a failed ledger write keeps the first

    def failed(message: str, crash: BaseException | None = None) -> dict:
        nonlocal sent, first
        message = first = first or message
        if alert and sent is None:
            sent = _alert(message, crash)
        if run_id is not None:
            runs.source(ledger, run_id, "reddit", error=message)
            runs.finish(ledger, run_id, alerts=sent or "", error=message)
        return {"error": message}

    try:
        store.update_user(user.id, sync_in_progress=True)
        run_id = runs.start(ledger, trigger)

        # Check if token needs refresh
        if user.is_token_expired() and not refresh_access_token(user):
            return failed("Token refresh failed")

        sync_service = RedditSyncService(user, runtime.config)
        new_count, updated_count = sync_service.sync_saved_items(full_sync)
        runs.source(ledger, run_id, "reddit", count=sync_service.read)
        # Named only when they fall short: their counts would add to the items read.
        for name, copy in (
            ("threads", sync_service.copy_threads),
            ("pictures and videos", sync_service.copy_media),
            ("linked pages", sync_service.send_pages),
        ):
            if left := copy():
                runs.source(ledger, run_id, name, error=left)
        # The noun: a good sync ends the silence after the alert for a wait that gave up.
        runs.finish(ledger, run_id, noun="sync")

        return {
            "status": "success",
            "new_items": new_count,
            "updated_items": updated_count,
        }

    except RedditAPIError as e:
        return failed(str(e))

    except Exception as e:  # pylint: disable=broad-exception-caught  # noqa: BLE001
        # The stored text is written here: an exception's own text may hold anything.
        log.error("Sync error for user %s: %s", user.id, type(e).__name__)
        return failed("Sync failed unexpectedly", e)

    finally:
        # Always clear the flag, even when a ledger write above raised.
        store.update_user(user.id, sync_in_progress=False)


def unsave_user_item(
    user_id: int, item_id: str, seen: bool = False, save: bool = False
) -> dict:
    """
    Unsave an item for a user on Reddit and mark the local row archived. With ``save``, the
    way back: save an archived item on Reddit again and take it out of the archive.

    Args:
        user_id: The user's database ID
        item_id: The reddit_id of the item to unsave
        seen: Whether the page or phone showed the item archived (only one not archived
            offers Unsave)

    Returns:
        Dict with status; an error also carries the HTTP ``status`` it means, and a stale
        one the ``current`` archived value
    """
    user = store.get_user(user_id)

    if not user:
        return {"error": "User not found", "status": 404}

    # Use a real row's numeric key, never an arbitrary URL segment, as the lock
    # name. The named lock also covers other workers without locking SQLite.
    item = store.get_item(user_id, item_id)
    if not item:
        return {"error": "Item not found", "status": 404}
    with runs.only(store.get_db(), name=f"saved-{user_id}-{item.id}") as mine:
        # The row may have changed between looking up the key and taking the lock.
        current = store.get_item(user_id, item_id)
        if not current or current.id != item.id:
            return {"error": "Item not found", "status": 404}
        if not mine:
            return {
                "error": words.SAVE_BUSY,
                "status": 409,
                "current": bool(current.archived),
            }
        return _change_saved(user, current, seen, save)


def _change_saved(user: store.User, item: store.Record, seen: bool, save: bool) -> dict:
    """Keep the item locked from the state check through Reddit's reply and the write."""
    user_id, item_id = user.id, item.reddit_id
    archived = bool(item.archived)
    if archived != seen:
        return {"error": words.CHANGED, "status": 409, "current": archived}
    if archived != save:
        already = words.ALREADY_ARCHIVED if archived else words.ALREADY_SAVED
        return {"error": already, "status": 422}

    try:
        # One patience for the refresh and the write: the person waits for both
        sync_service = RedditSyncService(user, runtime.config)
        patience = reddit.Patience(sync_service.cfg, tap=True)

        # Check if token needs refresh
        if user.is_token_expired() and not refresh_access_token(
            user, patience.limit(sync_service.cfg)
        ):
            return {"error": "Token refresh failed", "status": 502}

        # Unsave on Reddit
        sync_service.unsave_item(item.reddit_fullname, save, patience)

        # Keep the row: the vault holds what was removed from Reddit.
        if save:
            store.unarchive_item(user_id, item_id)
        else:
            store.archive_item(user_id, item_id)

        return {"status": "success"}

    except reddit.Busy:
        return {"error": words.REDDIT_BUSY, "status": 502}

    except reddit.NoAnswer:
        return {"error": words.NO_ANSWER, "status": 502}

    except RedditAPIError as e:
        return {"error": str(e), "status": 502}

    except Exception as e:  # pylint: disable=broad-exception-caught  # noqa: BLE001
        log.error(
            "Unsave error for user %s, item %s: %s", user_id, item_id, type(e).__name__
        )
        what = "Save" if save else "Unsave"
        return {"error": f"{what} failed unexpectedly", "status": 502}
