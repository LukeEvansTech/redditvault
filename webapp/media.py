"""Pictures and videos: which ones a post or comment holds, and fetching each into a folder beside
the database. They come from Reddit's file servers, which need no sign-in and no API call.
"""

import heapq
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from html import unescape
from pathlib import Path
from urllib import request
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

import av
from fieldkit import net

from . import runtime
from .reddit import RedditAPIError

KINDS = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
}
_ENDINGS = {kind: ending for ending, kind in KINDS.items()}
MAX_BYTES = 500_000_000  # one file
FILE_DEADLINE = 3600  # seconds for that file, including redirects
MAX_MANIFEST = 256 * 1024  # a video's list of its parts
# Left free: the database is on the same disk, and joining a video holds it twice over.
ROOM = 3 * MAX_BYTES
_ID = re.compile(
    r"[\w-]{1,80}", re.A
)  # it names the file; "giphy|…" and emotes are not kept
_ENTRY = re.compile(r"<Representation\b")
_RATE = re.compile(r'\bbandwidth="(\d+)"')
_FILE = re.compile(r"<BaseURL>([^<]+)</BaseURL>")
_NOT_IN_AN_ADDRESS = re.compile(r"[\s\x00-\x1f\x7f-\x9f]")


class _Useless(Exception):
    """This address will not give the file, however often it is asked."""

    def __init__(self, status: int = 404):
        super().__init__(status)
        self.status = status


def folder() -> Path:
    """Where the files are kept."""
    return runtime.common.data_dir / "media"


def full() -> bool:
    """Whether the disk is too full to fetch another."""
    folder().mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(folder()).free < ROOM


def _manifest(video_id: str) -> str:
    return f"https://v.redd.it/{video_id}/DASHPlaylist.mpd"


def _reddits(url: str) -> bool:
    """Whether this is a whole address on Reddit's file servers."""
    if _NOT_IN_AN_ADDRESS.search(url):
        return False
    try:
        return (urlsplit(url).hostname or "").endswith(".redd.it")
    except ValueError:
        return False


def _is_manifest(url: str) -> bool:
    """Whether this is the address of a video's manifest, as ``_manifest`` makes it."""
    if not _reddits(url):
        return False
    at = urlsplit(url)
    return at.hostname == "v.redd.it" and at.path.endswith("/DASHPlaylist.mpd")


def of(entry: dict) -> dict[str, list[str]]:
    """The pictures and videos of a post or comment, in the order Reddit shows them: each one's
    id, and the addresses to try for it, best first."""
    found: dict[str, list[str]] = {}
    try:
        entry = (entry.get("crosspost_parent_list") or [entry])[0]
        url = unescape(entry.get("url") or "")
        if video := (entry.get("media") or {}).get("reddit_video"):
            name = urlsplit(video["fallback_url"]).path.split("/")[1]
            found[name] = [_manifest(name), video["fallback_url"]]
        else:
            own = urlsplit(url).hostname == "i.redd.it"
            shown = (entry.get("preview") or {}).get("images") or []
            previews = [unescape(i["source"]["url"]) for i in shown[:1]]
            if own:
                found[Path(urlsplit(url).path).stem] = [url, *previews]
            elif entry.get("post_hint") == "image" and shown:
                # On another site: Reddit's copy of it, under Reddit's name for it.
                found[shown[0]["id"]] = previews
        inside = entry.get("media_metadata") or {}
        gallery = (entry.get("gallery_data") or {}).get("items") or []
        for name in dict.fromkeys([*(i["media_id"] for i in gallery), *inside]):
            about = inside.get(name) or {}
            best = about.get("s") or {}
            if about.get("e") == "RedditVideo":
                found[name] = [_manifest(name)]
            elif address := best.get("u") or best.get("gif") or best.get("mp4"):
                found[name] = [unescape(address)]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        pass  # Reddit's answer in a shape not seen before: what was found so far stands
    kept = {i: list(filter(_reddits, u)) for i, u in found.items()}
    return {i: u for i, u in kept.items() if u and _ID.fullmatch(str(i))}


def in_copy(copy: dict) -> dict[str, list[str]]:
    """All of them in a copied thread."""
    found = of(copy["post"])
    for comment in copy["comments"].values():
        found.update(of(comment))
    return found


# Keep Fieldkit's public connections and time limit in a media-only opener.
# pylint: disable=protected-access
class _MediaRedirect(net._Redirect):
    """A manifest stays a manifest, and each file stays on Reddit's servers."""

    def __init__(self, manifest: bool):
        self.check = _is_manifest if manifest else _reddits

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.check(newurl) or urlsplit(newurl).scheme not in ("http", "https"):
            fp.close()
            raise _Useless
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextmanager
def _open_media(url: str, *, manifest: bool = False):
    opener = request.OpenerDirector()
    for handler in (
        net._HTTP(),
        net._HTTPS(),
        request.UnknownHandler(),
        _MediaRedirect(manifest),
        request.HTTPDefaultErrorHandler(),
        request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    url = net.ascii_url(url)
    if urlsplit(url).scheme not in ("http", "https"):
        raise _Useless
    req = request.Request(url, headers={"User-Agent": net.agent(), "Referer": url})
    watch = net._Watchdog(120 if manifest else FILE_DEADLINE)
    token = net._WATCHDOG.set(watch)
    try:
        try:
            answer = opener.open(req, timeout=30)
        except Exception as exc:
            if watch.over():
                raise TimeoutError("deadline") from exc
            raise
        finally:
            net._WATCHDOG.reset(token)
        with answer:
            if watch.over():
                raise TimeoutError("deadline")
            yield answer
    finally:
        watch.drop()


# pylint: enable=protected-access


def _save(url: str, path: Path) -> str:
    """Fetch one file to ``path``; its ending, from what the server says it is."""
    if not _reddits(url):
        raise _Useless
    try:
        with _open_media(url) as answer:
            ending = _ENDINGS.get(answer.headers.get_content_type())
            size = int(answer.headers.get("Content-Length") or 0)
            if ending is None or size > MAX_BYTES:
                raise _Useless
            done = 0
            with path.open("wb") as f:
                while piece := answer.read(1 << 16):
                    done += len(piece)
                    if done > MAX_BYTES:
                        raise _Useless
                    f.write(piece)
    except HTTPError as e:
        if e.code in (403, 404, 410):
            raise _Useless(403 if e.code == 403 else 404) from None
        raise
    except ValueError:  # not a public web address
        raise _Useless from None
    if not done or done < size:
        raise OSError("cut short")
    return ending


def _listed(manifest: str) -> Iterator[tuple[int, str]]:
    """The rate and the file of each entry of a video's manifest that gives both."""
    for entry in _ENTRY.split(manifest)[1:]:
        tag, _, rest = entry.partition(">")
        if tag.rstrip().endswith("/"):
            continue
        body = rest.partition("</Representation")[0]
        if (rate := _RATE.search(tag)) and (file := _FILE.search(body)):
            yield int(rate[1]), unescape(file[1])


def _parts(manifest: str) -> tuple[str, str | None]:
    """The best picture and the best sound a video's manifest lists: Reddit keeps them apart."""
    listed = sorted(_listed(manifest))
    sound = [u for _, u in listed if "audio" in u.lower()]
    picture = [u for _, u in listed if "audio" not in u.lower()]
    if not picture:
        raise _Useless
    return picture[-1], sound[-1] if sound else None


def join(parts: list[Path], path: Path) -> None:
    """One MP4 of a video's picture and sound, neither re-encoded, that plays while it loads."""
    # The kind is named each time, because the files are called .part; Reddit's parts are MP4 too.
    files = [av.open(str(p), format="mp4") for p in parts]
    try:
        with av.open(
            str(path), "w", format="mp4", options={"movflags": "faststart"}
        ) as out:

            def packets(source) -> Iterator:
                stream = source.streams[0]
                made = out.add_stream_from_template(stream)
                for packet in source.demux(stream):
                    if packet.size:
                        packet.stream = made
                        yield packet

            # In time order: the writer holds in memory whatever runs ahead of the other part.
            for packet in heapq.merge(
                *[packets(f) for f in files], key=lambda p: (p.dts or 0) * p.time_base
            ):
                out.mux(packet)
    finally:
        for f in files:
            f.close()


def _video(manifest: str, path: Path, last: bool) -> str:
    if not _reddits(manifest):
        raise _Useless
    try:
        with _open_media(manifest, manifest=True) as answer:
            body = net.read_public(answer, limit=MAX_MANIFEST + 1)
    except HTTPError as e:
        if e.code in (403, 404, 410):
            raise _Useless(403 if e.code == 403 else 404) from None
        raise
    if len(body) > MAX_MANIFEST:
        raise _Useless
    text = body.decode(errors="replace")
    if "</MPD>" not in text:  # the sound is listed last, so half a list would lose it
        raise OSError("cut short")
    parts = []
    try:
        for n, name in enumerate(filter(None, _parts(text))):
            parts.append(path.with_suffix(f".{n}.part"))
            try:
                if _NOT_IN_AN_ADDRESS.search(name):
                    raise _Useless
                _save(urljoin(manifest, name), parts[-1])
            except _Useless as e:
                if n == 0:
                    raise
                if not last:
                    raise RedditAPIError(
                        "Reddit did not give a video's sound", e.status
                    ) from None
                parts.pop().unlink(missing_ok=True)
        join(parts, path)
    except (av.FFmpegError, IndexError, ValueError) as e:
        if isinstance(e, OSError):  # a full disk, say, which PyAV raises as its own
            raise
        raise _Useless from None  # not a video this can join
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
    return ".mp4"


def fetch(media_id: str, addresses: list[str], last: bool = False) -> str:
    """Keep one picture or video, from the first address that gives it. Returns the file's name.
    A video whose sound is refused is kept without it only on the ``last`` time of asking.
    A ``RedditAPIError`` of 403 or 404 says none of them will."""
    path = folder() / f"{media_id}.part"
    status = 404
    try:
        for url in addresses:
            try:
                if _is_manifest(url):
                    ending = _video(url, path, last)
                else:
                    ending = _save(url, path)
            except _Useless as e:
                status = e.status
                continue
            path.replace(path.with_suffix(ending))
            return media_id + ending
    except HTTPError as e:
        raise RedditAPIError(
            f"Reddit's file server answered {e.code}", e.code
        ) from None
    finally:
        path.unlink(missing_ok=True)
    raise RedditAPIError("Reddit no longer gives this picture or video", status)
