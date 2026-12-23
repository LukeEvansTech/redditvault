"""Pictures and videos: which ones a post or comment holds, and fetching each into a folder beside
the database. They come from Reddit's file servers, which need no sign-in and no API call.
"""

import heapq
import re
import shutil
from collections.abc import Iterator
from html import unescape
from pathlib import Path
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
ROOM = 500_000_000  # left free: the database is on the same disk
_ID = re.compile(
    r"[\w-]{1,80}", re.A
)  # it names the file; "giphy|…" and emotes are not kept
_PART = re.compile(
    r'<Representation\b[^>]*\bbandwidth="(\d+)".*?<BaseURL>([^<]+)</BaseURL>', re.S
)


class _Useless(Exception):
    """This address will not give the file, however often it is asked."""


def folder() -> Path:
    """Where the files are kept."""
    return runtime.common.data_dir / "media"


def full() -> bool:
    """Whether the disk is too full to fetch another."""
    folder().mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(folder()).free < ROOM


def _manifest(video_id: str) -> str:
    return f"https://v.redd.it/{video_id}/DASHPlaylist.mpd"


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
        elif entry.get("post_hint") == "image" or urlsplit(url).hostname == "i.redd.it":
            shown = (entry.get("preview") or {}).get("images") or []
            found[Path(urlsplit(url).path).stem] = [
                url,
                *(unescape(i["source"]["url"]) for i in shown[:1]),
            ]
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
    return {name: urls for name, urls in found.items() if _ID.fullmatch(name)}


def in_copy(copy: dict) -> dict[str, list[str]]:
    """All of them in a copied thread."""
    found = of(copy["post"])
    for comment in copy["comments"].values():
        found.update(of(comment))
    return found


def _save(url: str, path: Path) -> str:
    """Fetch one file to ``path``; its ending, from what the server says it is."""
    try:
        with net.open_public(url) as answer:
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
            raise _Useless from None
        raise
    except ValueError:  # not a public web address
        raise _Useless from None
    if not done or done < size:
        raise OSError("cut short")
    return ending


def _parts(manifest: str) -> tuple[str, str | None]:
    """The best picture and the best sound a video's manifest lists: Reddit keeps them apart."""
    listed = sorted((int(rate), unescape(u)) for rate, u in _PART.findall(manifest))
    sound = [u for _, u in listed if "audio" in u.lower()]
    picture = [u for _, u in listed if "audio" not in u.lower()]
    if not picture:
        raise _Useless
    return picture[-1], sound[-1] if sound else None


def join(parts: list[Path], path: Path) -> None:
    """One MP4 of a video's picture and sound, neither re-encoded, that plays while it loads."""
    # Its kind is named, because the file it is written to is called .part.
    files = [av.open(str(p)) for p in parts]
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


def _video(manifest: str, path: Path) -> str:
    try:
        text = net.get_public(manifest).decode(errors="replace")
    except HTTPError as e:
        if e.code in (403, 404, 410):
            raise _Useless from None
        raise
    parts = []
    try:
        for n, name in enumerate(filter(None, _parts(text))):
            parts.append(path.with_suffix(f".{n}.part"))
            _save(urljoin(manifest, name), parts[-1])
        join(parts, path)
    except (av.FFmpegError, IndexError, ValueError):  # not a video this can join
        raise _Useless from None
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
    return ".mp4"


def fetch(media_id: str, addresses: list[str]) -> str:
    """Keep one picture or video, from the first address that gives it. Returns the file's name.
    A ``RedditAPIError`` of 404 says none of them will."""
    path = folder() / f"{media_id}.part"
    try:
        for url in addresses:
            try:
                ending = (_video if url.endswith(".mpd") else _save)(url, path)
            except _Useless:
                continue
            path.replace(path.with_suffix(ending))
            return media_id + ending
    except HTTPError as e:
        raise RedditAPIError(
            f"Reddit's file server answered {e.code}", e.code
        ) from None
    finally:
        path.unlink(missing_ok=True)
    raise RedditAPIError("Reddit no longer has this picture or video", 404)
