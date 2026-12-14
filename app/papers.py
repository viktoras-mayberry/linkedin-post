"""Picks a recent research paper from Hugging Face's Daily Papers feed.

The feed lists new arXiv papers the machine learning community is upvoting,
which filters the hundreds of papers a day down to the ones getting attention.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

import httpx

FEED_URL = "https://huggingface.co/api/daily_papers"
# The newest 50 entries cover roughly the last two publishing days.
FEED_SIZE = 50
_ARXIV_ID = re.compile(r"\d{4}\.\d{4,5}")


class PaperError(RuntimeError):
    pass


@dataclass(frozen=True)
class Paper:
    arxiv_id: str
    title: str
    authors: tuple[str, ...]
    abstract: str
    upvotes: int

    @property
    def url(self) -> str:
        return f"https://arxiv.org/abs/{self.arxiv_id}"


def paper_due(history: list[dict], today: date, every_days: int) -> bool:
    """Whether the next post should be about a paper: one every `every_days` days."""
    if every_days <= 0:
        return False
    last = next((entry for entry in reversed(history) if entry.get("paper")), None)
    if last is None:
        return True
    return (today - datetime.fromisoformat(last["posted_at"]).date()).days >= every_days


def _paper(item: dict) -> Paper | None:
    paper = item.get("paper") or {}
    arxiv_id, abstract = str(paper.get("id", "")), " ".join((paper.get("summary") or "").split())
    if not _ARXIV_ID.fullmatch(arxiv_id) or not abstract or not paper.get("title"):
        return None
    return Paper(
        arxiv_id=arxiv_id,
        title=" ".join(paper["title"].split()),
        authors=tuple(a["name"] for a in paper.get("authors", []) if a.get("name")),
        abstract=abstract,
        upvotes=int(paper.get("upvotes") or 0),
    )


async def pick(http: httpx.AsyncClient, used: set[str]) -> Paper | None:
    """The most upvoted recent paper that has not been posted about before."""
    response = await http.get(FEED_URL, params={"limit": FEED_SIZE})
    if response.status_code != 200:
        raise PaperError(f"Paper feed failed ({response.status_code}): {response.text[:200]}")
    candidates = [paper for paper in map(_paper, response.json()) if paper and paper.arxiv_id not in used]
    return max(candidates, key=lambda paper: paper.upvotes, default=None)
