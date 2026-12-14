import httpx
import pytest

from app import media

PHOTOS = {
    "photos": [
        {
            "id": 11,
            "url": "https://www.pexels.com/photo/servers-11/",
            "photographer": "Ada Obi",
            "alt": "Rows of servers",
            "src": {"large2x": "https://images.pexels.com/11-large2x.jpg", "medium": "https://images.pexels.com/11-m.jpg"},
        },
        {
            "id": 12,
            "url": "https://www.pexels.com/photo/laptop-12/",
            "photographer": "Bo Li",
            "alt": None,
            "src": {"large2x": "https://images.pexels.com/12-large2x.jpg", "medium": "https://images.pexels.com/12-m.jpg"},
        },
    ]
}


def video(video_id, duration, files):
    return {
        "id": video_id,
        "url": f"https://www.pexels.com/video/{video_id}/",
        "image": f"https://images.pexels.com/videos/{video_id}.jpg",
        "duration": duration,
        "user": {"name": "Cy Vu"},
        "video_files": files,
    }


def mp4(height, link):
    return {"quality": "hd", "file_type": "video/mp4", "width": height * 16 // 9, "height": height, "link": link}


HLS = {"quality": "hls", "file_type": "video/mp4", "width": None, "height": None, "link": "https://v/x.m3u8"}


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_search_photo_sends_key_and_returns_first_result():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json=PHOTOS)

    async with client(handler) as http:
        asset = await media.search(http, "pexels-key", "image", "server room", used=set())

    assert seen["auth"] == "pexels-key"
    assert seen["url"].startswith("https://api.pexels.com/v1/search?query=server+room")
    assert asset.key == "image:11"
    assert asset.download_url == "https://images.pexels.com/11-large2x.jpg"
    assert asset.credit == "Photo by Ada Obi on Pexels"
    assert asset.alt == "Rows of servers"


async def test_search_skips_media_that_was_already_posted():
    async with client(lambda request: httpx.Response(200, json=PHOTOS)) as http:
        asset = await media.search(http, "k", "image", "q", used={"image:11"})
        nothing = await media.search(http, "k", "image", "q", used={"image:11", "image:12"})
    assert asset.key == "image:12" and asset.alt == ""
    assert nothing is None


async def test_search_video_picks_a_short_clip_and_a_720p_file():
    videos = {
        "videos": [
            video(1, 300, [mp4(720, "https://v/too-long.mp4")]),
            video(2, 20, [HLS]),
            video(3, 20, [mp4(2160, "https://v/3-4k.mp4"), mp4(720, "https://v/3-720.mp4"), mp4(360, "https://v/3-360.mp4"), HLS]),
        ]
    }

    def handler(request):
        assert request.url.path == "/v1/videos/search"
        return httpx.Response(200, json=videos)

    async with client(handler) as http:
        asset = await media.search(http, "k", "video", "q", used=set())

    assert asset.key == "video:3"
    assert asset.download_url == "https://v/3-720.mp4"
    assert asset.credit == "Video by Cy Vu on Pexels"


async def test_search_video_falls_back_to_the_smallest_file_above_720p():
    videos = {"videos": [video(4, 10, [mp4(2160, "https://v/4k.mp4"), mp4(1080, "https://v/1080.mp4")])]}
    async with client(lambda request: httpx.Response(200, json=videos)) as http:
        asset = await media.search(http, "k", "video", "q", used=set())
    assert asset.download_url == "https://v/1080.mp4"


async def test_search_raises_when_pexels_rejects_the_key():
    async with client(lambda request: httpx.Response(401, text="unauthorized")) as http:
        with pytest.raises(media.MediaError):
            await media.search(http, "bad", "image", "q", used=set())


def asset(kind="image"):
    return media.Asset(kind, 1, "https://cdn.example.com/file", "https://pexels/p", "https://pexels/t", "A", "")


async def test_download_returns_the_bytes():
    def handler(request):
        return httpx.Response(200, content=b"jpeg-bytes", headers={"content-type": "image/jpeg"})

    async with client(handler) as http:
        assert await media.download(http, asset()) == b"jpeg-bytes"


@pytest.mark.parametrize(
    "kind, status, content_type, body",
    [
        ("image", 404, "image/jpeg", b"x"),
        ("image", 200, "image/webp", b"x"),
        ("video", 200, "text/html", b"x" * 100_000),
        ("video", 200, "video/mp4", b"tiny"),
    ],
)
async def test_download_rejects_what_linkedin_would_not_accept(kind, status, content_type, body):
    def handler(request):
        return httpx.Response(status, content=body, headers={"content-type": content_type})

    async with client(handler) as http:
        with pytest.raises(media.MediaError):
            await media.download(http, asset(kind))


async def test_download_stops_at_the_size_cap(monkeypatch):
    monkeypatch.setattr(media, "MAX_DOWNLOAD_BYTES", 1000)

    def handler(request):
        return httpx.Response(200, content=b"x" * 5000, headers={"content-type": "image/jpeg"})

    async with client(handler) as http:
        with pytest.raises(media.MediaError):
            await media.download(http, asset())
