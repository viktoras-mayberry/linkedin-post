import json
import time as clock
from dataclasses import replace
from datetime import datetime, time
from zoneinfo import ZoneInfo

import httpx
import pytest

from app import scheduler
from app.scheduler import NotLoggedIn, Poster, due_slots, next_slots
from app.writer import Draft, WriterError

LAGOS = ZoneInfo("Africa/Lagos")
TIMES = (time(7, 0), time(14, 0))
DRAFT = Draft(
    topic="Computer vision",
    angle="A common mistake",
    text="Opening line\n\nBody #AI",
    media_query="server room",
)


class FakeWriter:
    def __init__(self, error=None):
        self.error = error
        self.calls = 0
        self.papers = []

    def write(self, history, paper=None):
        self.calls += 1
        self.papers.append(paper)
        if self.error:
            raise self.error
        return DRAFT


def linkedin_transport(posts, status=201, error=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if error:
            raise error
        posts.append(request)
        return httpx.Response(status, headers={"x-restli-id": f"urn:li:share:{len(posts)}"}, text="no")

    return httpx.MockTransport(handler)


def log_in(store):
    token = {"access_token": "tok", "expires_at": clock.time() + 86400, "person_urn": "urn:li:person:a", "name": "A"}
    store.update(lambda state: state.update(token=token))


def at(hour, minute=0, day=12):
    return datetime(2026, 12, day, hour, minute, tzinfo=LAGOS)


@pytest.mark.parametrize(
    "now, expected",
    [
        (at(6, 59), []),
        (at(7, 0), ["2026-12-12 07:00"]),
        (at(9, 59), ["2026-12-12 07:00"]),
        (at(10, 0), []),
        (at(14, 30), ["2026-12-12 14:00"]),
        (at(17, 0), []),
    ],
)
def test_due_slots(now, expected):
    assert due_slots(now, TIMES) == expected


def test_due_slots_covers_a_late_slot_past_midnight():
    assert due_slots(at(0, 30, day=13), (time(23, 0),)) == ["2026-12-12 23:00"]


def test_next_slots():
    assert next_slots(at(8), TIMES) == [at(14), at(7, day=13)]


async def test_tick_posts_a_due_slot_once(settings, store):
    log_in(store)
    posts = []
    async with httpx.AsyncClient(transport=linkedin_transport(posts)) as http:
        poster = Poster(settings, store, http, FakeWriter())
        await poster.tick(at(7, 1))
        await poster.tick(at(7, 2))

    state = store.read()
    assert len(posts) == 1
    assert state["slots"]["2026-12-12 07:00"]["status"] == "posted"
    assert state["history"][0]["post_urn"] == "urn:li:share:1"
    assert state["history"][0]["topic"] == "Computer vision"


async def test_tick_does_nothing_outside_a_slot_or_when_paused(settings, store):
    log_in(store)
    posts = []
    async with httpx.AsyncClient(transport=linkedin_transport(posts)) as http:
        await Poster(settings, store, http, FakeWriter()).tick(at(11))
        paused = replace(settings, posting_enabled=False)
        await Poster(paused, store, http, FakeWriter()).tick(at(7, 1))
    assert posts == []


async def test_tick_waits_for_login_without_using_attempts(settings, store):
    posts = []
    async with httpx.AsyncClient(transport=linkedin_transport(posts)) as http:
        poster = Poster(settings, store, http, FakeWriter())
        await poster.tick(at(7, 1))
        slot = store.read()["slots"]["2026-12-12 07:00"]
        assert slot["status"] == "waiting_login" and slot["attempts"] == 0

        # Logged in ten minutes later: the same slot now goes out.
        log_in(store)
        store.update(lambda state: state["slots"]["2026-12-12 07:00"].update(last_attempt_at=0))
        await poster.tick(at(7, 12))
    assert len(posts) == 1


async def test_failures_retry_then_give_up(settings, store, monkeypatch):
    log_in(store)
    monkeypatch.setattr(scheduler, "RETRY_AFTER", scheduler.timedelta(0))
    writer = FakeWriter(error=WriterError("model unavailable"))
    async with httpx.AsyncClient(transport=linkedin_transport([])) as http:
        poster = Poster(settings, store, http, writer)
        for minute in range(1, 6):
            await poster.tick(at(7, minute))

    slot = store.read()["slots"]["2026-12-12 07:00"]
    assert writer.calls == scheduler.MAX_ATTEMPTS
    assert slot["status"] == "failed"
    assert "model unavailable" in slot["error"]


async def test_failed_attempt_is_not_retried_immediately(settings, store):
    log_in(store)
    writer = FakeWriter(error=WriterError("model unavailable"))
    async with httpx.AsyncClient(transport=linkedin_transport([])) as http:
        poster = Poster(settings, store, http, writer)
        await poster.tick(at(7, 1))
        await poster.tick(at(7, 2))
    assert writer.calls == 1


async def test_linkedin_rejection_is_retried(settings, store, monkeypatch):
    log_in(store)
    monkeypatch.setattr(scheduler, "RETRY_AFTER", scheduler.timedelta(0))
    async with httpx.AsyncClient(transport=linkedin_transport([], status=500)) as http:
        await Poster(settings, store, http, FakeWriter()).tick(at(7, 1))
    slot = store.read()["slots"]["2026-12-12 07:00"]
    assert slot["status"] == "retrying" and slot["attempts"] == 1


async def test_lost_connection_while_publishing_is_never_retried(settings, store, monkeypatch):
    log_in(store)
    monkeypatch.setattr(scheduler, "RETRY_AFTER", scheduler.timedelta(0))
    writer = FakeWriter()
    transport = linkedin_transport([], error=httpx.ReadTimeout("timed out"))
    async with httpx.AsyncClient(transport=transport) as http:
        poster = Poster(settings, store, http, writer)
        await poster.tick(at(7, 1))
        await poster.tick(at(7, 2))

    assert writer.calls == 1
    assert store.read()["slots"]["2026-12-12 07:00"]["status"] == "publishing"


async def test_publish_requires_login(settings, store):
    async with httpx.AsyncClient(transport=linkedin_transport([])) as http:
        with pytest.raises(NotLoggedIn):
            await Poster(settings, store, http, FakeWriter()).publish()


# --- media ---------------------------------------------------------------


def media_world(requests, pexels_status=200, image_upload_status=201, feed_status=200):
    """Stands in for Pexels, its CDN and LinkedIn; records every request."""

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        host, path, action = request.url.host, request.url.path, request.url.params.get("action")
        if host == "huggingface.co":
            if feed_status != 200:
                return httpx.Response(feed_status, text="feed down")
            feed = [
                {"paper": {"id": "2612.00001", "title": "Quiet Paper", "summary": "An abstract.", "upvotes": 2, "authors": []}},
                {"paper": {"id": "2612.00002", "title": "Loud Paper", "summary": "An abstract.", "upvotes": 90, "authors": [{"name": "A. Bello"}]}},
            ]
            return httpx.Response(200, json=feed)
        if host == "api.pexels.com" and path == "/v1/search":
            photos = [
                {
                    "id": n,
                    "url": f"https://www.pexels.com/photo/{n}/",
                    "photographer": "Ada (Obi)",
                    "alt": "Rows of servers",
                    "src": {"large2x": f"https://cdn.pexels.test/{n}.jpg", "medium": f"https://cdn.pexels.test/{n}-m.jpg"},
                }
                for n in (11, 12)
            ]
            return httpx.Response(pexels_status, json={"photos": photos})
        if host == "api.pexels.com" and path == "/v1/videos/search":
            clip = {
                "id": 21,
                "url": "https://www.pexels.com/video/21/",
                "image": "https://cdn.pexels.test/21.jpg",
                "duration": 15,
                "user": {"name": "Cy Vu"},
                "video_files": [
                    {"file_type": "video/mp4", "width": 1280, "height": 720, "link": "https://cdn.pexels.test/21.mp4"}
                ],
            }
            return httpx.Response(pexels_status, json={"videos": [clip]})
        if host == "cdn.pexels.test":
            video = path.endswith(".mp4")
            return httpx.Response(
                200,
                content=b"v" * 100_000 if video else b"jpeg",
                headers={"content-type": "video/mp4" if video else "image/jpeg"},
            )
        if path == "/rest/images" and action == "initializeUpload":
            return httpx.Response(
                200, json={"value": {"uploadUrl": "https://www.linkedin.com/dms-uploads/img", "image": "urn:li:image:I1"}}
            )
        if path == "/rest/videos" and action == "initializeUpload":
            part = {"uploadUrl": "https://www.linkedin.com/dms-uploads/vid", "firstByte": 0, "lastByte": 99_999}
            return httpx.Response(
                200, json={"value": {"video": "urn:li:video:V1", "uploadToken": "", "uploadInstructions": [part]}}
            )
        if path == "/rest/videos" and action == "finalizeUpload":
            return httpx.Response(200)
        if path == "/dms-uploads/img":
            return httpx.Response(image_upload_status)
        if path == "/dms-uploads/vid":
            return httpx.Response(200, headers={"etag": "part-1"})
        if path == "/rest/posts":
            return httpx.Response(201, headers={"x-restli-id": f"urn:li:share:{len(requests)}"})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    return httpx.MockTransport(handler)


def with_media(settings, kinds=("image", "video")):
    return replace(settings, pexels_api_key="pexels-key", media_kinds=kinds)


def post_bodies(requests):
    return [json.loads(r.content) for r in requests if r.url.path == "/rest/posts"]


async def test_publish_attaches_an_image_and_credits_it(settings, store):
    log_in(store)
    requests = []
    async with httpx.AsyncClient(transport=media_world(requests)) as http:
        entry = await Poster(with_media(settings), store, http, FakeWriter()).publish()

    body = post_bodies(requests)[0]
    assert body["content"] == {"media": {"id": "urn:li:image:I1", "altText": "Rows of servers"}}
    assert body["commentary"].endswith("\n\nPhoto by Ada \\(Obi\\) on Pexels")
    assert entry["media"] == {"key": "image:11", "kind": "image", "page_url": "https://www.pexels.com/photo/11/"}
    assert entry["media_problem"] is None


async def test_media_kinds_take_turns_and_assets_are_not_reused(settings, store):
    log_in(store)
    requests = []
    async with httpx.AsyncClient(transport=media_world(requests)) as http:
        poster = Poster(with_media(settings), store, http, FakeWriter())
        entries = [await poster.publish() for _ in range(3)]

    assert [e["media"]["key"] for e in entries] == ["image:11", "video:21", "image:12"]
    video_body = post_bodies(requests)[1]
    assert video_body["content"] == {"media": {"id": "urn:li:video:V1", "title": "server room"}}
    assert video_body["commentary"].endswith("Video by Cy Vu on Pexels")


async def test_falls_back_to_the_other_kind_when_one_has_nothing_left(settings, store):
    log_in(store)
    requests = []
    async with httpx.AsyncClient(transport=media_world(requests)) as http:
        poster = Poster(with_media(settings, kinds=("video", "image")), store, http, FakeWriter())
        entries = [await poster.publish() for _ in range(3)]
    # The only video is used first; after the image turn there is no unused video left.
    assert [e["media"]["key"] for e in entries] == ["video:21", "image:11", "image:12"]


@pytest.mark.parametrize("world", [{"pexels_status": 401}, {"image_upload_status": 500}])
async def test_media_failure_still_publishes_text_only(settings, store, world):
    log_in(store)
    requests = []
    async with httpx.AsyncClient(transport=media_world(requests, **world)) as http:
        entry = await Poster(with_media(settings, kinds=("image",)), store, http, FakeWriter()).publish()

    body = post_bodies(requests)[0]
    assert "content" not in body
    assert body["commentary"] == "Opening line\n\nBody #AI"
    assert entry["media"] is None and entry["media_problem"]


async def test_no_media_requests_without_a_pexels_key(settings, store):
    log_in(store)
    requests = []
    async with httpx.AsyncClient(transport=media_world(requests)) as http:
        entry = await Poster(settings, store, http, FakeWriter()).publish()
    assert [r.url.path for r in requests] == ["/rest/posts"]
    assert entry["media"] is None and entry["media_problem"] is None


# --- papers --------------------------------------------------------------


async def test_first_post_of_the_day_is_about_the_top_paper(settings, store):
    log_in(store)
    writer = FakeWriter()
    async with httpx.AsyncClient(transport=media_world([])) as http:
        poster = Poster(replace(settings, paper_every_days=1), store, http, writer)
        first = await poster.publish()
        second = await poster.publish()

    assert writer.papers[0].title == "Loud Paper" and writer.papers[1] is None
    assert first["paper"] == {
        "id": "2612.00002",
        "title": "Loud Paper",
        "url": "https://arxiv.org/abs/2612.00002",
    }
    assert second["paper"] is None and second["paper_problem"] is None


async def test_a_paper_is_not_written_about_twice(settings, store):
    log_in(store)
    writer = FakeWriter()
    async with httpx.AsyncClient(transport=media_world([])) as http:
        poster = Poster(replace(settings, paper_every_days=1), store, http, writer)
        await poster.publish()
        # Pretend the first paper post went out yesterday, so another is due.
        yesterday = (datetime.now(LAGOS) - scheduler.timedelta(days=1)).isoformat(timespec="seconds")
        store.update(lambda state: state["history"][0].update(posted_at=yesterday))
        await poster.publish()
    assert [p.title for p in writer.papers] == ["Loud Paper", "Quiet Paper"]


async def test_feed_failure_falls_back_to_a_general_post(settings, store):
    log_in(store)
    writer = FakeWriter()
    requests = []
    async with httpx.AsyncClient(transport=media_world(requests, feed_status=503)) as http:
        entry = await Poster(replace(settings, paper_every_days=1), store, http, writer).publish()

    assert writer.papers == [None]
    assert entry["paper"] is None and "503" in entry["paper_problem"]
    assert len(post_bodies(requests)) == 1
