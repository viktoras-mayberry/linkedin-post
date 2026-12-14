import time
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.main import create_app
from app.writer import Draft

KEY = "test-admin-key-0123456789"


class FakeWriter:
    def write(self, history, paper=None):
        return Draft(
            topic="Computer vision",
            angle="A common mistake",
            text="Opening <line>\n\nBody",
            media_query="server room",
        )


def make_client(settings):
    return TestClient(create_app(settings, writer=FakeWriter(), run_scheduler=False), follow_redirects=False)


def test_health_needs_no_key(settings):
    with make_client(settings) as client:
        assert client.get("/health").json() == {"ok": True}


def test_admin_pages_reject_a_wrong_key(settings):
    with make_client(settings) as client:
        assert client.get("/").status_code == 403
        assert client.get("/?key=wrong").status_code == 403
        assert client.get("/auth/login?key=wrong").status_code == 403
        assert client.get("/preview").status_code == 403
        assert client.post("/post-now?key=wrong").status_code == 403


def test_status_page_when_logged_out(settings):
    with make_client(settings) as client:
        page = client.get(f"/?key={KEY}")
    assert page.status_code == 200
    assert "Not logged in to LinkedIn" in page.text
    assert "Africa/Lagos" in page.text
    assert "Media is off" in page.text


def test_login_redirects_to_linkedin_and_stores_state(settings, store):
    with make_client(settings) as client:
        response = client.get(f"/auth/login?key={KEY}")
    assert response.status_code == 307
    location = urlparse(response.headers["location"])
    assert location.netloc == "www.linkedin.com"
    assert parse_qs(location.query)["state"] == [store.read()["oauth_state"]["value"]]


def test_callback_rejects_unknown_or_stale_state(settings, store):
    with make_client(settings) as client:
        assert client.get("/auth/callback?code=c&state=guess").status_code == 400

        store.update(lambda s: s.update(oauth_state={"value": "real", "created_at": time.time() - 3600}))
        assert client.get("/auth/callback?code=c&state=real").status_code == 400
    assert store.read()["token"] is None


def test_preview_escapes_and_does_not_publish(settings, store):
    with make_client(settings) as client:
        page = client.get(f"/preview?key={KEY}")
    assert "Opening &lt;line&gt;" in page.text
    assert store.read()["history"] == []


def test_post_now_requires_login(settings):
    with make_client(settings) as client:
        assert client.post(f"/post-now?key={KEY}").status_code == 409
