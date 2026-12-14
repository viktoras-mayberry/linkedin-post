"""LinkedIn OAuth login and the Posts API, for one member's personal profile."""
from __future__ import annotations

import re
import time
from urllib.parse import urlencode

import httpx

from app.config import Settings

AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
POSTS_URL = "https://api.linkedin.com/rest/posts"
IMAGES_URL = "https://api.linkedin.com/rest/images"
VIDEOS_URL = "https://api.linkedin.com/rest/videos"
UPLOAD_TIMEOUT_SECONDS = 300

# openid + profile identify the member; w_member_social allows posting as them.
SCOPES = "openid profile w_member_social"

# A hashtag is left alone; every other reserved character of LinkedIn's "little"
# text format is escaped, otherwise the post is cut short at that character.
_LITTLE_TOKEN = re.compile(r"(?<!\S)#[^\W\d]\w*|[\\|{}@\[\]()<>#*_~]")


class LinkedInError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def build_auth_url(settings: Settings, state: str) -> str:
    query = urlencode(
        {
            "response_type": "code",
            "client_id": settings.linkedin_client_id,
            "redirect_uri": settings.redirect_uri,
            "state": state,
            "scope": SCOPES,
        }
    )
    return f"{AUTH_URL}?{query}"


def token_is_valid(token: dict | None, now: float | None = None) -> bool:
    if not token:
        return False
    return token["expires_at"] - (time.time() if now is None else now) > 60


def escape_little_text(text: str) -> str:
    def escape(match: re.Match) -> str:
        token = match.group(0)
        return token if len(token) > 1 else "\\" + token

    return _LITTLE_TOKEN.sub(escape, text)


def post_url(post_urn: str) -> str:
    return f"https://www.linkedin.com/feed/update/{post_urn}/"


async def exchange_code(http: httpx.AsyncClient, settings: Settings, code: str) -> dict:
    """Trade the code from the OAuth callback for an access token."""
    response = await http.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": settings.linkedin_client_id,
            "client_secret": settings.linkedin_client_secret,
            "redirect_uri": settings.redirect_uri,
        },
    )
    if response.status_code != 200:
        raise LinkedInError(
            f"Token exchange failed ({response.status_code}): {response.text}", response.status_code
        )
    data = response.json()
    return {
        "access_token": data["access_token"],
        "expires_at": int(time.time()) + int(data["expires_in"]),
    }


async def fetch_member(http: httpx.AsyncClient, access_token: str) -> dict:
    """Name and person URN of the member who just logged in."""
    response = await http.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
    if response.status_code != 200:
        raise LinkedInError(
            f"Could not read the member profile ({response.status_code}): {response.text}",
            response.status_code,
        )
    data = response.json()
    return {"person_urn": f"urn:li:person:{data['sub']}", "name": data.get("name", "")}


def _api_headers(settings: Settings, token: dict) -> dict:
    return {
        "Authorization": f"Bearer {token['access_token']}",
        "X-Restli-Protocol-Version": "2.0.0",
        "Linkedin-Version": settings.linkedin_api_version,
    }


async def _initialize_upload(
    http: httpx.AsyncClient, settings: Settings, token: dict, url: str, request: dict
) -> dict:
    response = await http.post(
        url,
        params={"action": "initializeUpload"},
        headers=_api_headers(settings, token),
        json={"initializeUploadRequest": {"owner": token["person_urn"], **request}},
    )
    if response.status_code != 200:
        raise LinkedInError(
            f"LinkedIn refused the upload ({response.status_code}): {response.text}", response.status_code
        )
    return response.json()["value"]


async def upload_image(http: httpx.AsyncClient, settings: Settings, token: dict, content: bytes) -> str:
    """Upload a JPG or PNG to the member's account and return its image URN."""
    upload = await _initialize_upload(http, settings, token, IMAGES_URL, {})
    response = await http.put(
        upload["uploadUrl"],
        content=content,
        headers={"Authorization": f"Bearer {token['access_token']}"},
        timeout=UPLOAD_TIMEOUT_SECONDS,
    )
    if response.status_code not in (200, 201):
        raise LinkedInError(
            f"Image upload failed ({response.status_code}): {response.text}", response.status_code
        )
    return upload["image"]


async def upload_video(http: httpx.AsyncClient, settings: Settings, token: dict, content: bytes) -> str:
    """Upload an MP4 to the member's account and return its video URN."""
    upload = await _initialize_upload(
        http,
        settings,
        token,
        VIDEOS_URL,
        {"fileSizeBytes": len(content), "uploadCaptions": False, "uploadThumbnail": False},
    )
    # LinkedIn says which byte range goes to which URL; each part's ETag is its ID.
    part_ids = []
    for part in upload["uploadInstructions"]:
        response = await http.put(
            part["uploadUrl"],
            content=content[part["firstByte"] : part["lastByte"] + 1],
            headers={"Content-Type": "application/octet-stream"},
            timeout=UPLOAD_TIMEOUT_SECONDS,
        )
        if response.status_code not in (200, 201) or "etag" not in response.headers:
            raise LinkedInError(
                f"Video part upload failed ({response.status_code}): {response.text}",
                response.status_code,
            )
        part_ids.append(response.headers["etag"])

    response = await http.post(
        VIDEOS_URL,
        params={"action": "finalizeUpload"},
        headers=_api_headers(settings, token),
        json={
            "finalizeUploadRequest": {
                "video": upload["video"],
                "uploadToken": upload["uploadToken"],
                "uploadedPartIds": part_ids,
            }
        },
    )
    if response.status_code != 200:
        raise LinkedInError(
            f"LinkedIn could not finish the video upload ({response.status_code}): {response.text}",
            response.status_code,
        )
    return upload["video"]


async def create_post(
    http: httpx.AsyncClient, settings: Settings, token: dict, text: str, media: dict | None = None
) -> str:
    """Publish a post on the member's profile and return its URN.

    `media` is the Posts API media object for an uploaded image or video:
    {"id": <urn>, "altText": ...} or {"id": <urn>, "title": ...}.
    """
    body = {
        "author": token["person_urn"],
        "commentary": escape_little_text(text),
        "visibility": settings.post_visibility,
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    if media:
        body["content"] = {"media": media}
    response = await http.post(POSTS_URL, headers=_api_headers(settings, token), json=body)
    if response.status_code != 201:
        raise LinkedInError(
            f"LinkedIn rejected the post ({response.status_code}): {response.text}",
            response.status_code,
        )
    post_urn = response.headers.get("x-restli-id")
    if not post_urn:
        raise LinkedInError("LinkedIn accepted the post but returned no post ID", 201)
    return post_urn
