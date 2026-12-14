from datetime import date

import httpx
import pytest

from app import papers

FEED = [
    {"paper": {"id": "2612.16318", "title": "Big\n Model", "summary": "We  introduce\na model.", "upvotes": 122,
               "authors": [{"name": "Team A"}, {"name": ""}]}},
    {"paper": {"id": "2612.17072", "title": "Robot Skills", "summary": "Robots learn.", "upvotes": 60, "authors": []}},
    {"paper": {"id": "not-an-arxiv-id", "title": "Odd", "summary": "x", "upvotes": 999, "authors": []}},
    {"paper": {"id": "2612.18627", "title": "No Abstract", "summary": "", "upvotes": 500, "authors": []}},
]


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_pick_returns_the_most_upvoted_valid_paper():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json=FEED)

    async with client(handler) as http:
        paper = await papers.pick(http, used=set())

    assert seen["url"] == "https://huggingface.co/api/daily_papers?limit=50"
    assert paper.arxiv_id == "2612.16318"
    assert paper.url == "https://arxiv.org/abs/2612.16318"
    assert paper.title == "Big Model"
    assert paper.abstract == "We introduce a model."
    assert paper.authors == ("Team A",)


async def test_pick_skips_papers_already_posted_about():
    async with client(lambda request: httpx.Response(200, json=FEED)) as http:
        second = await papers.pick(http, used={"2612.16318"})
        nothing = await papers.pick(http, used={"2612.16318", "2612.17072"})
    assert second.arxiv_id == "2612.17072"
    assert nothing is None


async def test_pick_raises_when_the_feed_is_down():
    async with client(lambda request: httpx.Response(503, text="down")) as http:
        with pytest.raises(papers.PaperError):
            await papers.pick(http, used=set())


def entry(day, paper=True):
    return {"posted_at": f"2026-12-{day:02d}T07:00:05+01:00", "paper": {"id": "x"} if paper else None}


@pytest.mark.parametrize(
    "history, every_days, expected",
    [
        ([], 1, True),
        ([], 0, False),
        ([entry(14)], 1, False),
        ([entry(13)], 1, True),
        ([entry(13)], 2, False),
        ([entry(12)], 2, True),
        ([entry(13), entry(14, paper=False)], 1, True),
        ([entry(14, paper=False)], 1, True),
    ],
)
def test_paper_due(history, every_days, expected):
    assert papers.paper_due(history, date(2026, 12, 14), every_days) is expected
