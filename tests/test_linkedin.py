import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app import linkedin

TOKEN = {"access_token": "tok", "expires_at": time.time() + 3600, "person_urn": "urn:li:person:abc"}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Plain sentence.", "Plain sentence."),
        ("Recall (not accuracy) matters", "Recall \\(not accuracy\\) matters"),
        ("a_b * c | d ~ e", "a\\_b \\* c \\| d \\~ e"),
        ("email me @ work [now] {ok} <b>", "email me \\@ work \\[now\\] \\{ok\\} \\<b\\>"),
        ("End.\n\n#MachineLearning #AI", "End.\n\n#MachineLearning #AI"),
        ("The #1 mistake", "The \\#1 mistake"),
        ("C# and F#", "C\\# and F\\#"),
        ("back\\slash", "back\\\\slash"),
    ],
)
def test_escape_little_text(text, expected):
    assert linkedin.escape_little_text(text) == expected


def test_build_auth_url_carries_state_and_scopes(settings):
    query = parse_qs(urlparse(linkedin.build_auth_url(settings, "state-123")).query)
    assert query["state"] == ["state-123"]
    assert query["redirect_uri"] == ["https://poster.example.com/auth/callback"]
    assert query["scope"] == ["openid profile w_member_social"]
    assert query["response_type"] == ["code"]


def test_token_is_valid():
    assert not linkedin.token_is_valid(None)
    assert not linkedin.token_is_valid({"expires_at": 1000}, now=1000)
    assert linkedin.token_is_valid({"expires_at": 1000}, now=100)


async def test_create_post_sends_documented_request(settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, headers={"x-restli-id": "urn:li:share:42"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        urn = await linkedin.create_post(http, settings, TOKEN, "Hello (world)\n\n#AI")

    assert urn == "urn:li:share:42"
    assert seen["url"] == "https://api.linkedin.com/rest/posts"
    assert seen["headers"]["authorization"] == "Bearer tok"
    assert seen["headers"]["linkedin-version"] == "202611"
    assert seen["headers"]["x-restli-protocol-version"] == "2.0.0"
    assert seen["body"]["author"] == "urn:li:person:abc"
    assert seen["body"]["commentary"] == "Hello \\(world\\)\n\n#AI"
    assert seen["body"]["visibility"] == "PUBLIC"
    assert seen["body"]["lifecycleState"] == "PUBLISHED"


async def test_create_post_attaches_media(settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, headers={"x-restli-id": "urn:li:share:43"})

    media = {"id": "urn:li:image:C5", "altText": "Rows of servers"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await linkedin.create_post(http, settings, TOKEN, "Hello", media)
    assert seen["body"]["content"] == {"media": media}


async def test_upload_image_registers_then_puts_the_bytes(settings):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(
                200, json={"value": {"uploadUrl": "https://www.linkedin.com/dms-uploads/img", "image": "urn:li:image:C5"}}
            )
        return httpx.Response(201)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        urn = await linkedin.upload_image(http, settings, TOKEN, b"jpeg-bytes")

    register, put = requests
    assert urn == "urn:li:image:C5"
    assert str(register.url) == "https://api.linkedin.com/rest/images?action=initializeUpload"
    assert json.loads(register.content) == {"initializeUploadRequest": {"owner": "urn:li:person:abc"}}
    assert register.headers["linkedin-version"] == "202611"
    assert put.method == "PUT" and str(put.url) == "https://www.linkedin.com/dms-uploads/img"
    assert put.headers["authorization"] == "Bearer tok"
    assert put.content == b"jpeg-bytes"


async def test_upload_video_sends_each_part_and_finalizes_in_order(settings):
    content = bytes(range(10))
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        action = request.url.params.get("action")
        if action == "initializeUpload":
            return httpx.Response(
                200,
                json={
                    "value": {
                        "video": "urn:li:video:V1",
                        "uploadToken": "tok-1",
                        "uploadInstructions": [
                            {"uploadUrl": "https://www.linkedin.com/dms-uploads/part0", "firstByte": 0, "lastByte": 5},
                            {"uploadUrl": "https://www.linkedin.com/dms-uploads/part1", "firstByte": 6, "lastByte": 9},
                        ],
                    }
                },
            )
        if action == "finalizeUpload":
            return httpx.Response(200)
        return httpx.Response(200, headers={"etag": f"etag-{request.url.path[-1]}"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        urn = await linkedin.upload_video(http, settings, TOKEN, content)

    register, part0, part1, finalize = requests
    assert urn == "urn:li:video:V1"
    assert json.loads(register.content)["initializeUploadRequest"] == {
        "owner": "urn:li:person:abc",
        "fileSizeBytes": 10,
        "uploadCaptions": False,
        "uploadThumbnail": False,
    }
    assert part0.content == content[:6] and part1.content == content[6:]
    assert part0.headers["content-type"] == "application/octet-stream"
    assert "authorization" not in part0.headers
    assert json.loads(finalize.content) == {
        "finalizeUploadRequest": {
            "video": "urn:li:video:V1",
            "uploadToken": "tok-1",
            "uploadedPartIds": ["etag-0", "etag-1"],
        }
    }


async def test_upload_video_raises_when_a_part_fails(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("action") == "initializeUpload":
            part = {"uploadUrl": "https://www.linkedin.com/dms-uploads/part0", "firstByte": 0, "lastByte": 3}
            return httpx.Response(
                200, json={"value": {"video": "urn:li:video:V1", "uploadToken": "", "uploadInstructions": [part]}}
            )
        return httpx.Response(500, text="boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(linkedin.LinkedInError):
            await linkedin.upload_video(http, settings, TOKEN, b"abcd")


async def test_create_post_raises_on_rejection(settings):
    transport = httpx.MockTransport(lambda request: httpx.Response(401, text="EMPTY_ACCESS_TOKEN"))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(linkedin.LinkedInError) as error:
            await linkedin.create_post(http, settings, TOKEN, "Hello")
    assert error.value.status == 401


async def test_exchange_code_and_fetch_member(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/v2/accessToken":
            form = parse_qs(request.content.decode())
            assert form["code"] == ["the-code"]
            assert form["grant_type"] == ["authorization_code"]
            return httpx.Response(200, json={"access_token": "new-token", "expires_in": 5184000})
        assert request.headers["authorization"] == "Bearer new-token"
        return httpx.Response(200, json={"sub": "782bbtaQ", "name": "Jane Doe"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        token = await linkedin.exchange_code(http, settings, "the-code")
        member = await linkedin.fetch_member(http, token["access_token"])

    assert token["access_token"] == "new-token"
    assert token["expires_at"] - time.time() == pytest.approx(5184000, abs=5)
    assert member == {"person_urn": "urn:li:person:782bbtaQ", "name": "Jane Doe"}
