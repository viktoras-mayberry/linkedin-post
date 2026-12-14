import random
from types import SimpleNamespace

import pytest

from app.papers import Paper
from app.writer import (
    ANGLES,
    PAPER_TOPIC,
    TOPICS,
    ModelOutput,
    PostWriter,
    WriterError,
    clean_post_text,
)

POST_TEXT = "Most models fail in production for boring reasons.\n\n" + "Detail. " * 40 + "\n\n#MLOps #AI"


class FakeBedrock:
    def __init__(self, text=POST_TEXT, stop_reason="end_turn"):
        self.calls = []
        self._response = SimpleNamespace(
            stop_reason=stop_reason,
            parsed_output=ModelOutput(post=text, media_query=" server room "),
        )
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, **kwargs):
        self.calls.append(kwargs)
        return self._response


def test_write_returns_draft_and_sends_profile(settings):
    bedrock = FakeBedrock()
    draft = PostWriter(settings, client=bedrock, rng=random.Random(1)).write([])

    assert draft.text == POST_TEXT
    assert draft.media_query == "server room"
    assert draft.topic in TOPICS and draft.angle in ANGLES
    call = bedrock.calls[0]
    assert call["model"] == "anthropic.claude-opus-5-5"
    assert call["output_format"] is ModelOutput
    assert "I am an AI/ML Engineer and a Data Scientist." in call["system"]
    assert draft.topic in call["messages"][0]["content"]
    assert "thinking" not in call and "temperature" not in call


def test_write_lists_recent_openings(settings):
    history = [{"topic": TOPICS[0], "angle": ANGLES[0], "text": "An old opening line\n\nBody"}]
    bedrock = FakeBedrock()
    PostWriter(settings, client=bedrock, rng=random.Random(1)).write(history)
    assert "- An old opening line" in bedrock.calls[0]["messages"][0]["content"]


PAPER = Paper(
    arxiv_id="2612.16318",
    title="Big {Model}",
    authors=tuple(f"Author {n}" for n in range(1, 11)),
    abstract="We introduce a model with 560B parameters.",
    upvotes=122,
)


def test_write_about_a_paper_sends_the_abstract_and_keeps_the_link(settings):
    text = POST_TEXT.replace("\n\n#MLOps", "\n\nPaper: https://arxiv.org/abs/2612.16318\n\n#MLOps")
    bedrock = FakeBedrock(text=text)
    draft = PostWriter(settings, client=bedrock).write([], PAPER)

    prompt = bedrock.calls[0]["messages"][0]["content"]
    assert "Title: Big {Model}" in prompt
    assert "We introduce a model with 560B parameters." in prompt
    assert "Author 8, and 2 more" in prompt and "Author 9" not in prompt
    assert "Paper: https://arxiv.org/abs/2612.16318" in prompt
    assert draft.topic == PAPER_TOPIC and draft.angle == "Big {Model}"
    assert draft.text == text


def test_write_about_a_paper_adds_the_link_if_the_model_left_it_out(settings):
    draft = PostWriter(settings, client=FakeBedrock()).write([], PAPER)
    assert draft.text == POST_TEXT + "\n\nPaper: https://arxiv.org/abs/2612.16318"


def test_pick_brief_avoids_recent_topics_and_angles(settings):
    history = [{"topic": t, "angle": ANGLES[i % 3], "text": "x"} for i, t in enumerate(TOPICS[:12])]
    writer = PostWriter(settings, client=FakeBedrock(), rng=random.Random(7))
    for _ in range(50):
        topic, angle = writer.pick_brief(history)
        assert topic in TOPICS[12:]
        assert angle in ANGLES[3:]


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_write_rejects_incomplete_response(settings, stop_reason):
    writer = PostWriter(settings, client=FakeBedrock(stop_reason=stop_reason))
    with pytest.raises(WriterError):
        writer.write([])


@pytest.mark.parametrize("text", ["Too short.", "x" * 5000])
def test_write_rejects_out_of_range_length(settings, text):
    with pytest.raises(WriterError):
        PostWriter(settings, client=FakeBedrock(text=text)).write([])


def test_clean_post_text_strips_wrappers():
    assert clean_post_text('```\n"Hello **world**"\n```') == "Hello world"
    assert clean_post_text('"Quoted post"') == "Quoted post"
    assert clean_post_text("  Keep #Tags and a_b  ") == "Keep #Tags and a_b"
