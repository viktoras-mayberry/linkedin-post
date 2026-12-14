"""Web service: LinkedIn login, a status page, and the background scheduler.

Run with:  uvicorn app.main:create_app --factory
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime
from html import escape

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse

from app import linkedin
from app.config import Settings, load_settings
from app.scheduler import NotLoggedIn, Poster, next_slots
from app.store import Store
from app.writer import PostWriter

logger = logging.getLogger(__name__)

# LinkedIn's authorization code lasts 30 minutes; a login older than that is stale.
OAUTH_STATE_TTL_SECONDS = 30 * 60
TOKEN_WARNING_DAYS = 7


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;"
        "padding:0 1rem;line-height:1.5}pre{white-space:pre-wrap;background:#f4f4f4;"
        "padding:1rem;border-radius:6px}.warn{color:#b00020}button,a.button{font-size:1rem;"
        "padding:.5rem 1rem;margin-right:.5rem}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body}</body></html>"
    )


def create_app(
    settings: Settings | None = None,
    writer: PostWriter | None = None,
    run_scheduler: bool = True,
) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = settings or load_settings()
    store = Store(settings.data_dir / "state.json")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(timeout=30) as http:
            app.state.poster = Poster(settings, store, http, writer or PostWriter(settings))
            task = asyncio.create_task(app.state.poster.run_forever()) if run_scheduler else None
            try:
                yield
            finally:
                if task:
                    task.cancel()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def require_key(key: str) -> None:
        if not hmac.compare_digest(key.encode(), settings.admin_key.encode()):
            raise HTTPException(status_code=403, detail="Wrong or missing key")

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    async def status(key: str = Query("")):
        require_key(key)
        state = store.read()
        now = datetime.now(settings.timezone)
        token = state["token"]
        key_q = escape(key, quote=True)

        if linkedin.token_is_valid(token):
            days_left = int((token["expires_at"] - time.time()) // 86400)
            warn = " class='warn'" if days_left < TOKEN_WARNING_DAYS else ""
            login = (
                f"<p>Logged in as <b>{escape(token['name'])}</b>. "
                f"<span{warn}>The login expires in {days_left} days.</span></p>"
            )
        else:
            login = "<p class='warn'>Not logged in to LinkedIn. Nothing will be posted until you log in.</p>"

        if settings.posting_enabled:
            upcoming = ", ".join(s.strftime("%a %H:%M") for s in next_slots(now, settings.post_times))
            schedule = f"<p>Next posts: {upcoming} ({escape(str(settings.timezone))}).</p>"
        else:
            schedule = "<p class='warn'>Automatic posting is paused (POSTING_ENABLED=false).</p>"

        if settings.media_enabled:
            media_line = f"<p>Media from Pexels: {escape(', '.join(settings.media_kinds))}, taking turns.</p>"
        else:
            media_line = "<p class='warn'>Media is off: posts are text only (set PEXELS_API_KEY).</p>"

        if settings.paper_every_days:
            every = "day" if settings.paper_every_days == 1 else f"{settings.paper_every_days} days"
            media_line += f"<p>One post every {every} is about a trending research paper.</p>"

        def media_note(entry: dict) -> str:
            note = " [paper]" if entry.get("paper") else ""
            if entry.get("paper_problem"):
                note += f" <span class='warn'>[no paper: {escape(entry['paper_problem'][:120])}]</span>"
            if entry.get("media"):
                note += f" [{escape(entry['media']['kind'])}]"
            elif entry.get("media_problem"):
                note += f" <span class='warn'>[text only: {escape(entry['media_problem'][:120])}]</span>"
            return note

        problems = "".join(
            f"<li>{escape(slot_key)}: {escape(slot['status'])} - {escape(slot.get('error') or '')}</li>"
            for slot_key, slot in sorted(state["slots"].items(), reverse=True)[:10]
            if slot.get("status") not in ("posted", None)
        )
        posts = "".join(
            f"<li>{escape(entry['posted_at'])}: "
            f"<a href='{escape(linkedin.post_url(entry['post_urn']), quote=True)}'>"
            f"{escape(entry['text'].splitlines()[0][:100])}</a>{media_note(entry)}</li>"
            for entry in reversed(state["history"][-10:])
        )
        return _page(
            "LinkedIn autoposter",
            login
            + schedule
            + media_line
            + f"<p><a class='button' href='/auth/login?key={key_q}'>Log in with LinkedIn</a>"
            f"<a class='button' href='/preview?key={key_q}'>Preview a post</a></p>"
            f"<form method='post' action='/post-now?key={key_q}'>"
            "<button>Publish a post now</button></form>"
            + (f"<h2>Problems</h2><ul>{problems}</ul>" if problems else "")
            + f"<h2>Recent posts</h2><ul>{posts or '<li>None yet.</li>'}</ul>",
        )

    @app.get("/auth/login")
    async def login(key: str = Query("")):
        require_key(key)
        oauth_state = secrets.token_urlsafe(32)
        store.update(
            lambda state: state.update(oauth_state={"value": oauth_state, "created_at": time.time()})
        )
        return RedirectResponse(linkedin.build_auth_url(settings, oauth_state))

    @app.get("/auth/callback", response_class=HTMLResponse)
    async def callback(
        code: str = Query(""),
        state: str = Query(""),
        error: str = Query(""),
        error_description: str = Query(""),
    ):
        # No key here: LinkedIn calls this URL. The state proves the login was
        # started from /auth/login, which does require the key.
        pending = store.read()["oauth_state"]
        if (
            not pending
            or not state
            or not hmac.compare_digest(state.encode(), pending["value"].encode())
            or time.time() - pending["created_at"] > OAUTH_STATE_TTL_SECONDS
        ):
            raise HTTPException(status_code=400, detail="Login link expired or not started here")
        store.update(lambda s: s.update(oauth_state=None))
        if error or not code:
            raise HTTPException(status_code=400, detail=f"LinkedIn login failed: {error_description or error}")

        http = app.state.poster.http
        try:
            token = await linkedin.exchange_code(http, settings, code)
            token.update(await linkedin.fetch_member(http, token["access_token"]))
        except linkedin.LinkedInError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        store.update(lambda s: s.update(token=token))
        logger.info("LinkedIn login stored for %s", token["person_urn"])
        return _page(
            "Logged in",
            f"<p>Logged in as <b>{escape(token['name'])}</b>. You can close this tab; "
            "posts will go out on schedule.</p>",
        )

    @app.get("/preview", response_class=HTMLResponse)
    async def preview(key: str = Query("")):
        require_key(key)
        poster = app.state.poster
        paper, paper_problem = await poster.next_paper()
        draft = await poster.draft(paper)
        media_html = ""
        if paper_problem:
            media_html = f"<p class='warn'>No paper this time: {escape(paper_problem)}</p>"
        if settings.media_enabled:
            try:
                asset = await poster.find_media(draft)
            except Exception as exc:
                media_html += f"<p class='warn'>Media search failed: {escape(str(exc))}</p>"
            else:
                if asset:
                    media_html += (
                        f"<p>{escape(asset.kind)} for &quot;{escape(draft.media_query)}&quot;: "
                        f"<a href='{escape(asset.page_url, quote=True)}'>{escape(asset.credit)}</a></p>"
                        f"<img src='{escape(asset.preview_url, quote=True)}' alt='' style='max-width:100%'>"
                    )
                else:
                    media_html += f"<p class='warn'>Pexels had nothing for &quot;{escape(draft.media_query)}&quot;.</p>"
        return _page(
            "Preview (not published)",
            f"<p>{escape(draft.topic)}<br>{escape(draft.angle)}</p><pre>{escape(draft.text)}</pre>"
            + media_html,
        )

    @app.post("/post-now", response_class=HTMLResponse)
    async def post_now(key: str = Query("")):
        require_key(key)
        try:
            entry = await app.state.poster.publish()
        except NotLoggedIn as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        url = escape(linkedin.post_url(entry["post_urn"]), quote=True)
        return _page("Published", f"<p><a href='{url}'>Open the post</a></p><pre>{escape(entry['text'])}</pre>")

    return app
