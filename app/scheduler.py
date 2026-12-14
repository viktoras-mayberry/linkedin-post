"""Decides when a post is due and publishes it.

A minute-by-minute check against the stored slot results, so a restart or a
redeploy around a posting time neither skips the post nor publishes it twice.
"""
from __future__ import annotations

import asyncio
import logging
import time as clock
from datetime import datetime, time, timedelta

import httpx

from app import linkedin, media, papers
from app.config import Settings
from app.store import Store
from app.writer import Draft, PostWriter

logger = logging.getLogger(__name__)

SLOT_FORMAT = "%Y-%m-%d %H:%M"
TICK_SECONDS = 60
# A slot missed while the service was down is still posted within this window.
GRACE = timedelta(hours=3)
MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=10)


class NotLoggedIn(RuntimeError):
    pass


def due_slots(now: datetime, post_times: tuple[time, ...]) -> list[str]:
    """Keys of the slots whose time has passed within the grace window."""
    keys = []
    for day in (now.date() - timedelta(days=1), now.date()):
        for post_time in post_times:
            slot = datetime.combine(day, post_time, tzinfo=now.tzinfo)
            if slot <= now < slot + GRACE:
                keys.append(slot.strftime(SLOT_FORMAT))
    return keys


def next_slots(now: datetime, post_times: tuple[time, ...], count: int = 2) -> list[datetime]:
    upcoming = []
    for offset in range(2):
        for post_time in post_times:
            slot = datetime.combine(now.date() + timedelta(days=offset), post_time, tzinfo=now.tzinfo)
            if slot > now:
                upcoming.append(slot)
    return upcoming[:count]


class Poster:
    def __init__(self, settings: Settings, store: Store, http: httpx.AsyncClient, writer: PostWriter):
        self.settings = settings
        self.store = store
        self.http = http
        self.writer = writer
        self._lock = asyncio.Lock()

    def _token(self) -> dict:
        token = self.store.read()["token"]
        if not linkedin.token_is_valid(token):
            raise NotLoggedIn("LinkedIn login is missing or expired; log in again from the status page")
        return token

    async def next_paper(self) -> tuple[papers.Paper | None, str | None]:
        """The paper for the next post, if a paper post is due: (paper, problem).

        A failure here is not a failed post; the post is then about a general topic.
        """
        history = self.store.read()["history"]
        today = datetime.now(self.settings.timezone).date()
        if not papers.paper_due(history, today, self.settings.paper_every_days):
            return None, None
        try:
            used = {entry["paper"]["id"] for entry in history if entry.get("paper")}
            paper = await papers.pick(self.http, used)
        except Exception as error:
            logger.warning("No paper for this post (%r); writing a general post", error)
            return None, str(error) or repr(error)
        return paper, None if paper else "The paper feed had nothing new"

    async def draft(self, paper: papers.Paper | None = None) -> Draft:
        return await asyncio.to_thread(self.writer.write, self.store.read()["history"], paper)

    async def find_media(self, draft: Draft) -> media.Asset | None:
        """A Pexels photo or video for the draft, taking turns between the enabled kinds."""
        if not self.settings.media_enabled:
            return None
        history = self.store.read()["history"]
        used = {entry["media"]["key"] for entry in history if entry.get("media")}
        kinds = list(self.settings.media_kinds)
        last = next((e["media"]["kind"] for e in reversed(history) if e.get("media")), None)
        if last in kinds:
            # Start with the kind after the one used last; the rest are fallbacks.
            start = kinds.index(last) + 1
            kinds = kinds[start:] + kinds[:start]
        for kind in kinds:
            asset = await media.search(
                self.http, self.settings.pexels_api_key, kind, draft.media_query, used
            )
            if asset:
                return asset
        return None

    async def _upload_media(
        self, token: dict, draft: Draft
    ) -> tuple[media.Asset | None, dict | None, str | None]:
        """Find, download and upload media: (asset, Posts API media object, problem).

        A failure here is not a failed post; the post goes out as text only.
        """
        if not self.settings.media_enabled:
            return None, None, None
        try:
            asset = await self.find_media(draft)
            if asset is None:
                return None, None, f"Pexels had nothing unused for {draft.media_query!r}"
            content = await media.download(self.http, asset)
            if asset.kind == "image":
                urn = await linkedin.upload_image(self.http, self.settings, token, content)
                return asset, {"id": urn, "altText": asset.alt or draft.media_query}, None
            urn = await linkedin.upload_video(self.http, self.settings, token, content)
            return asset, {"id": urn, "title": draft.media_query}, None
        except Exception as error:
            logger.warning("No media for this post (%r); publishing text only", error)
            return None, None, str(error) or repr(error)

    async def publish(self, slot_key: str | None = None) -> dict:
        """Write a post, publish it, and record it. Returns the history entry."""
        async with self._lock:
            token = self._token()
            paper, paper_problem = await self.next_paper()
            draft = await self.draft(paper)
            asset, post_media, media_problem = await self._upload_media(token, draft)
            text = f"{draft.text}\n\n{asset.credit}" if asset else draft.text
            if slot_key:
                # Marked before the request: if the service dies mid-publish the slot is
                # left as "publishing" and is not retried, so it cannot post twice.
                self._set_slot(slot_key, status="publishing")
            post_urn = await linkedin.create_post(self.http, self.settings, token, text, post_media)
            entry = {
                "posted_at": datetime.now(self.settings.timezone).isoformat(timespec="seconds"),
                "slot": slot_key,
                "topic": draft.topic,
                "angle": draft.angle,
                "text": text,
                "media": {"key": asset.key, "kind": asset.kind, "page_url": asset.page_url}
                if asset
                else None,
                "media_problem": media_problem,
                "paper": {"id": paper.arxiv_id, "title": paper.title, "url": paper.url}
                if paper
                else None,
                "paper_problem": paper_problem,
                "post_urn": post_urn,
            }
            self.store.update(lambda state: state["history"].append(entry))
            return entry

    def _set_slot(self, key: str, **fields) -> None:
        self.store.update(lambda state: state["slots"].setdefault(key, {"attempts": 0}).update(fields))

    async def tick(self, now: datetime | None = None) -> None:
        if not self.settings.posting_enabled:
            return
        now = now or datetime.now(self.settings.timezone)
        for key in due_slots(now, self.settings.post_times):
            slot = self.store.read()["slots"].get(key, {})
            if slot.get("status") in ("posted", "publishing", "failed"):
                continue
            if clock.time() - slot.get("last_attempt_at", 0) < RETRY_AFTER.total_seconds():
                continue
            await self._run_slot(key, slot.get("attempts", 0))

    async def _run_slot(self, key: str, attempts: int) -> None:
        try:
            entry = await self.publish(slot_key=key)
        except NotLoggedIn as error:
            # Not counted as an attempt: the slot goes out if the login arrives in time.
            logger.warning("Slot %s is waiting: %s", key, error)
            self._set_slot(key, status="waiting_login", last_attempt_at=clock.time(), error=str(error))
        except httpx.TransportError as error:
            sent = not isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout))
            if sent and self.store.read()["slots"].get(key, {}).get("status") == "publishing":
                # The request may have reached LinkedIn, so retrying could post twice.
                logger.error("Slot %s: connection lost while publishing, not retrying: %r", key, error)
                self._set_slot(key, error=f"Connection lost while publishing: {error!r}")
            else:
                self._record_failure(key, attempts, error)
        except Exception as error:
            self._record_failure(key, attempts, error)
        else:
            logger.info("Slot %s posted: %s", key, entry["post_urn"])
            self._set_slot(key, status="posted", post_urn=entry["post_urn"], error=None)

    def _record_failure(self, key: str, attempts: int, error: Exception) -> None:
        attempts += 1
        status = "failed" if attempts >= MAX_ATTEMPTS else "retrying"
        logger.error("Slot %s attempt %d/%d failed: %r", key, attempts, MAX_ATTEMPTS, error)
        self._set_slot(
            key, status=status, attempts=attempts, last_attempt_at=clock.time(), error=str(error)
        )

    async def run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Scheduler tick failed")
            await asyncio.sleep(TICK_SECONDS)
