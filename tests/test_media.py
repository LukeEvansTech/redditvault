"""Tests for the pictures and videos in copies: finding them, fetching them, and showing them."""

# pylint: disable=redefined-outer-name,unused-argument,missing-function-docstring  # fixtures are injected by name

import io
import re
import shutil
import time
from datetime import datetime, timedelta
from email.message import Message
from fractions import Fraction
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import AbstractHTTPHandler

import av
import pytest
from fieldkit import net
from webapp import media, store, threads, words
from webapp.reddit import RedditAPIError
from webapp.sync import sync_user_items

from .test_threads import SAVED, comment, last_run, page

PICTURE = {"url": "https://i.redd.it/pic1.png", "is_self": False, "post_hint": "image"}
VIDEO = {
    "is_self": False,
    "url": "https://v.redd.it/vid1",
    "media": {
        "reddit_video": {"fallback_url": "https://v.redd.it/vid1/DASH_720.mp4?source=f"}
    },
}
MANIFEST = "https://v.redd.it/vid1/DASHPlaylist.mpd"
PARTS = """<MPD><Representation id="1" bandwidth="900"><BaseURL>DASH_720.mp4</BaseURL></Representation>
<Representation id="2" bandwidth="100"><BaseURL>DASH_220.mp4</BaseURL></Representation>
<Representation id="3" bandwidth="64" codecs="mp4a"><BaseURL>AUDIO_64.mp4</BaseURL></Representation>
<Representation id="4" bandwidth="128"><BaseURL>AUDIO_128.mp4</BaseURL></Representation></MPD>"""


def inside(name, kind="image/png", **sizes):
    sizes = sizes or {"u": f"https://preview.redd.it/{name}.png?a=1&amp;s=2"}
    return {name: {"status": "valid", "e": "Image", "m": kind, "s": sizes}}


def clip(kind, container="mp4"):
    """A second of picture, or of sound, in an MP4 of its own, as Reddit keeps them."""
    held = io.BytesIO()
    with av.open(held, "w", format=container) as out:
        if kind == "video":
            stream = out.add_stream("mpeg4", rate=10)
            stream.width, stream.height, stream.pix_fmt = 32, 32, "yuv420p"
            frames = [av.VideoFrame(32, 32, "yuv420p") for _ in range(10)]
        else:
            stream = out.add_stream("aac", rate=8000, layout="mono")
            frames = [av.AudioFrame("fltp", "mono", 1024) for _ in range(8)]
        for n, frame in enumerate(frames):
            frame.pts = n if kind == "video" else n * 1024
            frame.time_base = Fraction(1, 10 if kind == "video" else 8000)
            if kind == "audio":
                frame.sample_rate = 8000
                for plane in frame.planes:
                    plane.update(bytes(plane.buffer_size))
            out.mux(stream.encode(frame))
        out.mux(stream.encode(None))
    return held.getvalue()


@pytest.fixture
def web(monkeypatch):
    """Reddit's file servers: an address answers what is put here, and any other is a 404."""
    made = SimpleNamespace(files={}, asked=[], deadlines=[])

    # pylint: disable-next=protected-access
    class RecordingWatchdog(net._Watchdog):
        """Keep the original deadline so each media request can report it."""

        def __init__(self, seconds=None):
            super().__init__(seconds)
            self.requested_deadline = seconds

    def do_open(handler, connection, req):
        url = req.full_url
        made.asked.append(url)
        # pylint: disable-next=protected-access
        made.deadlines.append(net._WATCHDOG.get().requested_deadline)
        kind, body, *size = made.files.get(url, (404, b""))
        if isinstance(kind, Exception):
            raise kind
        if kind == 302:
            headers = Message()
            headers["Location"] = body
            return SimpleNamespace(
                code=302,
                msg="Found",
                info=lambda: headers,
                close=lambda: None,
                read=bytes,
            )
        if isinstance(kind, int):
            raise HTTPError(url, kind, "no", Message(), None)
        answer = io.BytesIO(body)
        answer.code, answer.msg = 200, "OK"
        answer.info = lambda: answer.headers
        answer.headers = Message()
        answer.headers["Content-Type"] = kind
        answer.headers["Content-Length"] = str(size[0] if size else len(body))
        return answer

    monkeypatch.setattr(net, "_Watchdog", RecordingWatchdog)
    monkeypatch.setattr(AbstractHTTPHandler, "do_open", do_open)
    return made


@pytest.fixture
def sync(app, user, saved_item, reddit_server, web):
    """Sync one saved post, whose thread is what is given."""
    reddit_server.on(SAVED, (200, {}, {"data": {"children": [], "after": None}}))

    def run(*children, post=None):
        reddit_server.on("GET /comments/abc123", page(*children, post=post))
        sync_user_items(user.id)
        return last_run(app)

    return run


def held():
    return sorted(p.name for p in media.folder().iterdir())


def make_due():
    store.get_db().run("UPDATE media SET due = '2000-01-01' WHERE due IS NOT NULL")


def test_every_kind_of_picture_and_video_is_found():
    gallery = {
        "gallery_data": {"items": [{"media_id": "b"}, {"media_id": "a"}]},
        "media_metadata": {**inside("a"), **inside("b")},
    }
    assert list(media.of(gallery)) == ["b", "a"]  # the gallery's own order
    assert media.of(gallery)["a"] == ["https://preview.redd.it/a.png?a=1&s=2"]
    assert media.of(VIDEO)["vid1"][0] == MANIFEST
    assert media.of({"crosspost_parent_list": [PICTURE]}) == media.of(PICTURE)
    shown = {"images": [{"source": {"url": "https://preview.redd.it/x?a=1&amp;b=2"}}]}
    assert media.of({**PICTURE, "preview": shown}) == {
        "pic1": ["https://i.redd.it/pic1.png", "https://preview.redd.it/x?a=1&b=2"]
    }
    moving = inside("g", "image/gif", gif="https://i.redd.it/g.gif", mp4="https://x/g")
    assert media.of({"media_metadata": moving}) == {"g": ["https://i.redd.it/g.gif"]}
    shown["images"][0]["id"] = "Rk9_x"
    other = {"url": "https://a.example/image.jpg", "post_hint": "image"}
    assert media.of({**other, "preview": shown}) == {
        "Rk9_x": ["https://preview.redd.it/x?a=1&b=2"]
    }
    own = {"v": {"e": "RedditVideo", "id": "v"}}
    assert media.of({"media_metadata": own}) == {
        "v": ["https://v.redd.it/v/DASHPlaylist.mpd"]
    }


@pytest.mark.parametrize(
    "entry",
    [
        {"url": "https://example.com/story.html"},
        {"url": "https://example.com/image.jpg", "post_hint": "image"},
        {"media_metadata": {"a": {"s": {"u": "https://example.com/a.png"}}}},
        {"media_metadata": {"giphy|abc": {"s": {"u": "https://x/y"}}}},
        {"media_metadata": {"../../etc": {"s": {"u": "https://x/y"}}}},
        {"media_metadata": {"gone": {"status": "failed"}}},
        {"media_metadata": ["odd"]},
        {"media": {"reddit_video": {"fallback_url": 5}}},
        {"gallery_data": {"items": [{}]}},
        {"url": "https://["},
        {"url": "https://i.redd.it/pic\n1.png"},
        {"url": "https://i.redd.it/pic1.png?a b"},
        {"url": "https://i.redd.it/pic1.png?a\x7fb"},
        {"media_metadata": {"a": {"s": {"u": "https://["}}}},
        {"media_metadata": {"a": {"s": {"u": 5}}}},
        {
            "url": "https://example.com/a.jpg",
            "post_hint": "image",
            "preview": {
                "images": [{"id": 5.5, "source": {"url": "https://i.redd.it/a"}}]
            },
        },
    ],
)
def test_what_is_not_a_picture_to_keep_is_left(entry):
    assert not media.of(entry)


def test_a_sync_keeps_the_pictures_and_the_page_shows_them(client, sync, web):
    web.files = {
        "https://i.redd.it/pic1.png": ("image/png", b"PNG!"),
        "https://preview.redd.it/c9.png?a=1&s=2": ("image/jpeg", b"JPG!"),
    }
    said = comment("c1", body="look ![img](c9) here", media_metadata=inside("c9"))
    status, _ = sync(said, post=PICTURE)
    assert status == "success"
    assert held() == ["c9.jpg", "pic1.png"]
    assert web.deadlines == [3600, 3600]
    assert store.waiting_media() == 0

    text = client.get("/item/abc123/copy").text
    assert 'src="/media/pic1.png"' in text and 'src="/media/c9.jpg"' in text
    assert "![img]" not in text and "not in this copy" not in text
    answer = client.get("/media/c9.jpg")
    assert (answer.content, answer.headers["content-type"]) == (b"JPG!", "image/jpeg")

    asked = len(web.asked)
    make_due()
    sync(said, post=PICTURE)
    assert len(web.asked) == asked  # what is held is not fetched again


def test_a_video_is_kept_with_its_sound_and_served_in_parts(client, sync, web):
    web.files = {
        MANIFEST: ("application/dash+xml", PARTS.encode()),
        "https://v.redd.it/vid1/DASH_720.mp4": ("video/mp4", clip("video")),
        "https://v.redd.it/vid1/AUDIO_128.mp4": ("video/mp4", clip("audio")),
    }
    assert sync(post=VIDEO)[0] == "success"
    assert held() == ["vid1.mp4"]  # and no part of one
    with av.open(str(media.folder() / "vid1.mp4")) as made:
        assert sorted(s.type for s in made.streams) == ["audio", "video"]
        assert sum(1 for _ in made.decode(video=0)) == 10
    whole = (media.folder() / "vid1.mp4").read_bytes()
    assert whole.index(b"moov") < whole.index(b"mdat")  # it plays before it is all here
    assert '<video class="video"' in client.get("/item/abc123/copy").text
    part = client.get("/media/vid1.mp4", headers={"Range": "bytes=4-7"})
    assert (part.status_code, part.content) == (206, b"ftyp")


@pytest.mark.parametrize(
    "manifest", [(404, b""), ("application/dash+xml", b"<MPD></MPD>")]
)
def test_a_video_with_no_manifest_is_kept_from_its_own_address(sync, web, manifest):
    fallback = VIDEO["media"]["reddit_video"]["fallback_url"]
    web.files = {MANIFEST: manifest, fallback: ("video/mp4", b"MP4!")}
    assert sync(post=VIDEO)[0] == "success"
    assert (media.folder() / "vid1.mp4").read_bytes() == b"MP4!"


@pytest.mark.parametrize("over", [0, 1])
def test_a_manifest_is_read_up_to_its_size_limit(sync, web, over):
    fallback = VIDEO["media"]["reddit_video"]["fallback_url"]
    listed = PARTS.encode().ljust(media.MAX_MANIFEST + over)
    web.files = {
        MANIFEST: ("application/dash+xml", listed),
        "https://v.redd.it/vid1/DASH_720.mp4": ("video/mp4", clip("video")),
        "https://v.redd.it/vid1/AUDIO_128.mp4": ("video/mp4", clip("audio")),
        fallback: ("video/mp4", b"MP4!"),
    }
    assert sync(post=VIDEO)[0] == "success"
    assert held() == ["vid1.mp4"]
    whole = (media.folder() / "vid1.mp4").read_bytes()
    assert (whole == b"MP4!") == bool(over)


@pytest.mark.parametrize("end", ["/>", "></Representation>"])
def test_an_empty_entry_leaves_the_next_groups_directory_alone(sync, web, end):
    empty = '<Representation bandwidth="999"' + end
    groups = (
        "<AdaptationSet>"
        '<Representation bandwidth="100"><BaseURL>clip.mp4</BaseURL></Representation>'
        f"{empty}</AdaptationSet>"
        "<AdaptationSet><BaseURL>clips/</BaseURL></AdaptationSet>"
    )
    web.files = {MANIFEST: ("application/dash+xml", f"<MPD>{groups}</MPD>".encode())}
    sync(post=VIDEO)
    assert web.asked[1] == MANIFEST.replace("DASHPlaylist.mpd", "clip.mp4")


def test_each_entry_of_a_manifest_is_read_on_its_own(sync, web):
    empty = '<Representation bandwidth="999">'  # names no file, so it is not a part
    second = '<Representation id="2"'
    listed = PARTS.replace(second, empty + second)
    listed = listed.replace("</MPD>", empty * 7000 + "</MPD>")
    assert len(listed) < media.MAX_MANIFEST
    web.files = {
        MANIFEST: ("application/dash+xml", listed.encode()),
        "https://v.redd.it/vid1/DASH_720.mp4": ("video/mp4", clip("video")),
        "https://v.redd.it/vid1/AUDIO_128.mp4": ("video/mp4", clip("audio")),
    }
    started = time.monotonic()
    assert sync(post=VIDEO)[0] == "success"
    assert time.monotonic() - started < 10  # a fraction of a second, on any machine
    assert held() == ["vid1.mp4"]
    assert web.asked == [
        MANIFEST,
        "https://v.redd.it/vid1/DASH_720.mp4",
        "https://v.redd.it/vid1/AUDIO_128.mp4",
    ]


@pytest.mark.parametrize("start", ["https://media.example/", "//media.example/"])
@pytest.mark.parametrize("part", ["DASH_720.mp4", "AUDIO_128.mp4"])
def test_a_videos_parts_come_only_from_reddits_file_servers(sync, web, start, part):
    fallback = VIDEO["media"]["reddit_video"]["fallback_url"]
    listed = PARTS.replace(part, start + part)
    web.files = {
        MANIFEST: ("application/dash+xml", listed.encode()),
        "https://v.redd.it/vid1/DASH_720.mp4": ("video/mp4", clip("video")),
        "https://v.redd.it/vid1/AUDIO_128.mp4": ("video/mp4", clip("audio")),
        f"https://media.example/{part}": ("video/mp4", clip("video")),
        fallback: ("video/mp4", b"MP4!"),
    }
    sync(post=VIDEO)
    assert {urlsplit(url).hostname for url in web.asked} == {"v.redd.it"}
    if part == "DASH_720.mp4":  # the picture: the video's own address is next
        assert (media.folder() / "vid1.mp4").read_bytes() == b"MP4!"
    else:  # the sound: asked for again, as when it is refused
        assert held() == [] and store.waiting_media() == 1


@pytest.mark.parametrize("space", ["&#9;", "&#10;"])
def test_part_names_are_checked_before_joining(sync, web, space):
    fallback = VIDEO["media"]["reddit_video"]["fallback_url"]
    listed = PARTS.replace("DASH_720", "DASH_" + space + "720")
    web.files = {
        MANIFEST: ("application/dash+xml", listed.encode()),
        fallback: ("video/mp4", b"MP4!"),
    }
    assert sync(post=VIDEO)[0] == "success"
    assert web.asked == [MANIFEST, fallback]


def test_a_part_that_is_not_an_mp4_is_not_joined(sync, web):
    fallback = VIDEO["media"]["reddit_video"]["fallback_url"]
    web.files = {
        MANIFEST: ("application/dash+xml", PARTS.encode()),
        "https://v.redd.it/vid1/DASH_720.mp4": (
            "video/mp4",
            clip("video", "matroska"),
        ),
        "https://v.redd.it/vid1/AUDIO_128.mp4": ("video/mp4", clip("audio")),
        fallback: ("video/mp4", b"MP4!"),
    }
    assert sync(post=VIDEO)[0] == "success"
    assert (media.folder() / "vid1.mp4").read_bytes() == b"MP4!"


@pytest.mark.parametrize("tail", ["?.mpd", "#.mpd", "?/DASHPlaylist.mpd"])
def test_only_a_videos_own_manifest_is_read_as_one(sync, web, tail):
    address = PICTURE["url"] + tail
    web.files = {address.partition("#")[0]: ("image/png", b"PNG!")}
    assert sync(post={**PICTURE, "url": address})[0] == "success"
    assert held() == ["pic1.png"]


@pytest.mark.parametrize(
    ("start", "target"),
    [
        (PICTURE["url"], "https://i.redd.invalid/pic1.png"),
        (MANIFEST, PICTURE["url"]),
    ],
)
def test_redirects_keep_the_rules_of_the_original_request(app, web, start, target):
    second = start + "?next"
    web.files = {start: (302, second), second: (302, target)}
    with pytest.raises(RedditAPIError):
        media.fetch("pic1", [start])
    assert web.asked == [start, second]


def test_a_file_keeps_the_file_rule_through_each_redirect(app, web):
    picture = PICTURE["url"]
    target = picture + "?next"
    web.files = {
        picture: (302, MANIFEST),
        MANIFEST: (302, target),
        target: ("image/png", b"PNG!"),
    }
    media.folder().mkdir(parents=True, exist_ok=True)
    assert media.fetch("pic1", [picture]) == "pic1.png"
    assert web.asked == [picture, MANIFEST, target]


def test_a_late_manifest_refusal_counts_as_a_timeout(app, web, monkeypatch):
    web.files = {MANIFEST: (404, b"")}
    # pylint: disable-next=protected-access
    monkeypatch.setattr(net._Watchdog, "over", lambda _watch: True)
    with pytest.raises(TimeoutError):
        media.fetch("vid1", [MANIFEST])


def test_each_address_is_checked_before_it_is_asked(app, web):
    good = PICTURE["url"]
    others = [
        "https://media.example/pic1.png",
        "https://media.example/DASHPlaylist.mpd",
        "https://[",
        "",
    ]
    web.files = {url: ("image/png", b"PNG!") for url in [*others, good]}
    assert not media.full()  # which makes the folder
    assert media.fetch("pic1", [*others, good]) == "pic1.png"
    assert web.asked == [good]


@pytest.mark.parametrize("why", ["half a manifest", "a full disk"])
def test_trouble_here_never_leaves_a_video_silent(sync, web, monkeypatch, why):
    web.files = {
        MANIFEST: ("application/dash+xml", PARTS.encode()),
        "https://v.redd.it/vid1/DASH_720.mp4": ("video/mp4", clip("video")),
        "https://v.redd.it/vid1/AUDIO_128.mp4": ("video/mp4", clip("audio")),
        VIDEO["media"]["reddit_video"]["fallback_url"]: ("video/mp4", b"MP4!"),
    }
    if why == "half a manifest":
        half = PARTS[: PARTS.index("AUDIO_64")].encode()
        web.files[MANIFEST] = ("application/dash+xml", half)
    else:

        def join(parts, path):
            raise av.error.OSError(28, "No space left on device")

        monkeypatch.setattr(media, "join", join)
    assert sync(post=VIDEO)[0] == "partial"
    assert held() == [] and store.waiting_media() == 1


def test_a_file_that_never_says_its_size_stops_at_the_limit(sync, web, monkeypatch):
    monkeypatch.setattr(media, "MAX_BYTES", 5)
    web.files = {"https://i.redd.it/pic1.png": ("image/png", b"123456", 0)}
    sync(post=PICTURE)
    assert held() == []


@pytest.mark.parametrize(("status", "asked"), [(404, 31), (403, 25)])
def test_a_gallery_that_is_gone_does_not_hold_up_the_rest(sync, web, status, asked):
    many = {}
    for n in range(30):
        many |= inside(f"p{n}", u=f"https://preview.redd.it/p{n}")
        web.files[f"https://preview.redd.it/p{n}"] = (status, b"")
    last = comment("c1", media_metadata=inside("z", u="https://preview.redd.it/z"))
    web.files["https://preview.redd.it/z"] = ("image/png", b"PNG!")
    run, sources = sync(last, post={"media_metadata": many})
    assert len(web.asked) == asked
    if status == 404:
        assert (run, held()) == ("success", ["z.png"])
    else:
        assert sources["pictures and videos"] == "Reddit refused 25 files in a row"


def test_a_new_picture_is_asked_for_before_one_refused_before(sync, web):
    gone = {**inside("g", u="https://preview.redd.it/g")}
    sync(post={"media_metadata": gone})
    make_due()
    store.list_media("abc123", {"new": ["https://preview.redd.it/new"]})
    assert store.due_media() == ["new", "g"]


@pytest.mark.parametrize("status", [403, 404])
def test_a_video_is_kept_without_its_sound_only_after_three_refusals(sync, web, status):
    web.files = {
        MANIFEST: ("application/dash+xml", PARTS.encode()),
        "https://v.redd.it/vid1/DASH_720.mp4": ("video/mp4", clip("video")),
        "https://v.redd.it/vid1/AUDIO_128.mp4": (status, b""),
        VIDEO["media"]["reddit_video"]["fallback_url"]: ("video/mp4", b"MP4!"),
    }
    for _ in range(2):
        sync(post=VIDEO)
        assert held() == [] and store.waiting_media() == 1
        make_due()
    sync(post=VIDEO)
    with av.open(str(media.folder() / "vid1.mp4")) as made:
        assert [s.type for s in made.streams] == ["video"]
    assert held() == ["vid1.mp4"]


def test_a_newer_copy_asks_afresh_for_what_was_given_up(app, user, sync, web):
    for _ in range(3):
        sync(post=PICTURE)
        make_due()
    assert store.waiting_media() == 0 and held() == []
    web.files = {"https://i.redd.it/pic1.png": ("image/png", b"PNG!")}
    store.get_db().run("UPDATE threads SET due = '2000-01-01'")
    sync(post=PICTURE)
    assert held() == ["pic1.png"]


def test_a_saved_comment_shows_its_own_picture(client, app, user, sync, web):
    store.insert_item(
        user_id=user.id,
        reddit_id="c9",
        reddit_fullname="t1_c9",
        item_type="comment",
        subreddit="Python",
        author="x",
        permalink="https://reddit.com/r/Python/comments/abc123/a/c9",
        created_utc=datetime(2026, 1, 1),
        body="![img](p9)",
    )
    web.files = {"https://preview.redd.it/p9.png?a=1&s=2": ("image/png", b"PNG!")}
    sync(comment("c9", body="![img](p9)", media_metadata=inside("p9")))
    text = client.get("/item/c9/copy").text
    ids = re.findall(r' id="([^"]+)"', text)
    assert text.count('class="medium"') == 2 and len(ids) == len(set(ids))


def test_a_video_whose_sound_fails_today_is_asked_for_again_not_kept_silent(sync, web):
    web.files = {
        MANIFEST: ("application/dash+xml", PARTS.encode()),
        "https://v.redd.it/vid1/DASH_720.mp4": ("video/mp4", clip("video")),
        "https://v.redd.it/vid1/AUDIO_128.mp4": (503, b""),
        VIDEO["media"]["reddit_video"]["fallback_url"]: ("video/mp4", b"MP4!"),
    }
    status, sources = sync(post=VIDEO)
    assert status == "partial"
    assert sources["pictures and videos"] == "Reddit's file server answered 503"
    assert held() == [] and store.waiting_media() == 1


@pytest.mark.parametrize(
    "answer",
    [(404, b""), (410, b""), ("text/html", b"<p>gone"), ("image/png", b"P", 10**9)],
)
def test_the_next_address_is_tried_when_one_is_no_use(sync, web, answer):
    shown = {"images": [{"source": {"url": "https://preview.redd.it/x"}}]}
    web.files = {
        "https://i.redd.it/pic1.png": answer,
        "https://preview.redd.it/x": ("image/webp", b"WEBP"),
    }
    sync(post={**PICTURE, "preview": shown})
    assert held() == ["pic1.webp"]


@pytest.mark.parametrize("status", [403, 404, 410])
def test_a_picture_that_is_gone_is_asked_for_three_times(client, sync, web, status):
    web.files = {"https://i.redd.it/pic1.png": (status, b"")}
    for _ in range(4):
        assert sync(post=PICTURE)[0] == "success"
        make_due()
    assert web.asked == ["https://i.redd.it/pic1.png"] * 3
    assert store.waiting_media() == 0
    assert "1 picture or video not in this copy" in client.get("/item/abc123/copy").text


@pytest.mark.parametrize(
    "answer",
    [
        ("image/png", b"half", 8),
        ("image/png", b"", 0),
        (TimeoutError(), b""),
        (500, b""),
    ],
)
def test_a_picture_cut_short_or_not_answered_is_asked_for_tomorrow(sync, web, answer):
    web.files = {"https://i.redd.it/pic1.png": answer}
    status, sources = sync(post=PICTURE)
    assert status == "partial" and sources["pictures and videos"]
    assert held() == []
    due = store.get_db().one("SELECT due FROM media")["due"]
    wait = datetime.fromisoformat(due) - datetime.utcnow()
    assert timedelta(hours=22) < wait < timedelta(hours=24)
    web.files = {"https://i.redd.it/pic1.png": ("image/png", b"whole")}
    make_due()
    assert sync(post=PICTURE)[0] == "success" and held() == ["pic1.png"]


def test_nothing_is_fetched_when_the_disk_is_nearly_full(sync, web, monkeypatch):
    free = SimpleNamespace(free=media.ROOM - 1)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: free)
    status, sources = sync(post=PICTURE)
    assert (status, sources["pictures and videos"]) == ("partial", words.DISK_FULL)
    assert not web.asked


def test_copies_made_before_pictures_were_kept_get_theirs(app, user, sync, web):
    web.files = {"https://i.redd.it/pic1.png": ("image/png", b"PNG!")}
    post = {**PICTURE, "id": "abc123", "created_utc": 1}
    threads.keep(user.id, "abc123", post, {}, set())
    assert sync()[0] == "success"
    assert held() == ["pic1.png"]


def test_the_home_page_counts_what_waits(client, sync, web):
    web.files = {"https://i.redd.it/pic1.png": (500, b"")}
    sync(post=PICTURE)
    assert "1 picture or video still to copy" in client.get("/").text


@pytest.mark.parametrize("name", ["pic1.jpg", "other.png", "vault.db", "..%2Fvault.db"])
def test_only_a_held_file_is_served(client, sync, web, name):
    web.files = {"https://i.redd.it/pic1.png": ("image/png", b"PNG!")}
    sync(post=PICTURE)
    assert client.get(f"/media/{name}").status_code == 404


def test_a_newer_copy_keeps_the_picture_reddit_removed():
    old = {**PICTURE, "media_metadata": inside("a")}
    new = {"url": "https://www.reddit.com/r/x", "media_metadata": inside("b")}
    joined = threads.join(old, new)
    assert set(media.of(joined)) == {"pic1", "a", "b"}
    failed = {"media_metadata": {"a": {"status": "failed"}}}
    assert "a" in media.of(threads.join(joined, failed))
    assert threads.join({}, new) == new


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        ('a ![img](x1) ![img](x2 "cap") b', "a [picture] [picture] b"),
        ("![gif](giphy|Ab9|downsized)", "https://giphy.com/gifs/Ab9"),
        ("the [docs](https://a.b/c\\_d) here", "the docs (https://a.b/c_d) here"),
        ("[https://a.b/c](https://a.b/c)", "https://a.b/c"),
        ("\\~5 snake\\_case", "~5 snake_case"),
        ("`\\- [a](b)`", "\\- [a](b)"),
        ("a[0] (b)", "a[0] (b)"),
    ],
)
def test_reddits_own_marks_read_as_words(typed, shown):
    text = re.sub(r"<[^>]+>", "", threads.prose(typed)).strip()
    assert text == shown


@pytest.mark.parametrize(
    "start", ["![gif](giphy|", "![img](", "[a](", "[", "![img](a ", "`", "[a](b "]
)
@pytest.mark.parametrize("again", [False, True])
def test_hostile_text_is_read_quickly(start, again):
    text = start * (40_000 // len(start)) if again else start + "a" * 40_000
    began = time.monotonic()
    threads.prose(text)
    assert time.monotonic() - began < 2
