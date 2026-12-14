"""Finds a stock photo or short video on Pexels to attach to a post."""
from __future__ import annotations

from dataclasses import dataclass

import httpx

PHOTO_SEARCH_URL = "https://api.pexels.com/v1/search"
VIDEO_SEARCH_URL = "https://api.pexels.com/v1/videos/search"
RESULTS_PER_SEARCH = 30

# LinkedIn accepts JPG, PNG and GIF images, and MP4 video from 75 KB to 500 MB.
CONTENT_TYPES = {"image": ("image/jpeg", "image/png"), "video": ("video/mp4",)}
MIN_VIDEO_BYTES = 75 * 1024
# Well under LinkedIn's limit: the file is held in memory while it is re-uploaded.
MAX_DOWNLOAD_BYTES = 60 * 1024 * 1024
MIN_VIDEO_SECONDS = 5
MAX_VIDEO_SECONDS = 60
MAX_VIDEO_HEIGHT = 720
DOWNLOAD_TIMEOUT_SECONDS = 120


class MediaError(RuntimeError):
    pass


@dataclass(frozen=True)
class Asset:
    kind: str  # "image" or "video"
    pexels_id: int
    download_url: str
    page_url: str
    preview_url: str
    author: str
    alt: str

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.pexels_id}"

    @property
    def credit(self) -> str:
        """The attribution line Pexels asks API users to show."""
        return f"{'Photo' if self.kind == 'image' else 'Video'} by {self.author} on Pexels"


def _photo_asset(photo: dict) -> Asset:
    return Asset(
        kind="image",
        pexels_id=photo["id"],
        download_url=photo["src"]["large2x"],
        page_url=photo["url"],
        preview_url=photo["src"]["medium"],
        author=photo["photographer"],
        alt=photo.get("alt") or "",
    )


def _video_asset(video: dict) -> Asset | None:
    if not MIN_VIDEO_SECONDS <= video["duration"] <= MAX_VIDEO_SECONDS:
        return None
    # The "hls" entries are playlists with no height, not downloadable files.
    files = [f for f in video["video_files"] if f["file_type"] == "video/mp4" and f.get("height")]
    if not files:
        return None
    fitting = [f for f in files if f["height"] <= MAX_VIDEO_HEIGHT]
    best = max(fitting, key=lambda f: f["height"]) if fitting else min(files, key=lambda f: f["height"])
    return Asset(
        kind="video",
        pexels_id=video["id"],
        download_url=best["link"],
        page_url=video["url"],
        preview_url=video["image"],
        author=video["user"]["name"],
        alt="",
    )


async def search(
    http: httpx.AsyncClient, api_key: str, kind: str, query: str, used: set[str]
) -> Asset | None:
    """The most relevant Pexels result for `query` that has not been posted before."""
    response = await http.get(
        PHOTO_SEARCH_URL if kind == "image" else VIDEO_SEARCH_URL,
        params={"query": query, "orientation": "landscape", "per_page": RESULTS_PER_SEARCH},
        headers={"Authorization": api_key},
    )
    if response.status_code != 200:
        raise MediaError(f"Pexels search failed ({response.status_code}): {response.text[:200]}")
    data = response.json()
    candidates = (
        [_photo_asset(photo) for photo in data["photos"]]
        if kind == "image"
        else [_video_asset(video) for video in data["videos"]]
    )
    return next((asset for asset in candidates if asset and asset.key not in used), None)


async def download(http: httpx.AsyncClient, asset: Asset) -> bytes:
    chunks, size = [], 0
    async with http.stream(
        "GET", asset.download_url, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT_SECONDS
    ) as response:
        content_type = response.headers.get("content-type", "").split(";")[0].strip()
        if response.status_code != 200 or content_type not in CONTENT_TYPES[asset.kind]:
            raise MediaError(
                f"Could not download {asset.key}: status {response.status_code}, type {content_type!r}"
            )
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_DOWNLOAD_BYTES:
                raise MediaError(f"{asset.key} is larger than {MAX_DOWNLOAD_BYTES} bytes")
            chunks.append(chunk)
    if asset.kind == "video" and size < MIN_VIDEO_BYTES:
        raise MediaError(f"{asset.key} is too small for LinkedIn ({size} bytes)")
    return b"".join(chunks)
