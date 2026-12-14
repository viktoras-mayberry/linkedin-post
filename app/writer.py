"""Writes one LinkedIn post with Claude on Amazon Bedrock."""
from __future__ import annotations

import random
import re
from dataclasses import dataclass

from anthropic import AnthropicBedrockMantle
from pydantic import BaseModel, Field

from app.config import Settings
from app.papers import Paper

PAPER_TOPIC = "Research paper"
MAX_AUTHORS_LISTED = 8
MIN_POST_CHARS = 200
# LinkedIn's own limit is higher; this leaves room for the escaping added on publish.
MAX_POST_CHARS = 2800
RECENT_OPENINGS = 14

TOPICS = (
    "LLM application engineering: prompting, retrieval, evaluation, agents",
    "Classical machine learning: feature engineering, model selection, validation",
    "Deep learning fundamentals and training practice",
    "MLOps and running models in production",
    "Data engineering and data quality for machine learning",
    "Statistics and experiment design for data scientists",
    "Data analysis and visualisation practice",
    "Natural language processing and speech",
    "Computer vision",
    "Recommender systems and ranking",
    "Time series and forecasting",
    "Model evaluation, monitoring and drift",
    "Responsible AI: bias, privacy and safety",
    "Python and tooling for machine learning work",
    "SQL and working with databases as a data scientist",
    "Cost, latency and scaling of AI systems",
    "Turning a business problem into a machine learning problem",
    "Career growth and learning paths in AI and data science",
)

ANGLES = (
    "Explain one concept clearly for someone a year into the field",
    "A common mistake and what to do instead",
    "A practical checklist or step-by-step approach",
    "An opinion on a trade-off, with the reasoning on both sides",
    "A misconception and the more accurate picture",
    "A question to the audience, after giving your own short answer",
)

SYSTEM_PROMPT = """\
You write LinkedIn posts for the person described in the profile below. Each post is \
published automatically to their personal LinkedIn profile, under their name, with no \
human reading it first. Whatever you write is what their colleagues, clients and \
recruiters will see.

Because nobody reviews the post, accuracy matters more than polish:
- The profile is the only source of facts about the author. Do not describe jobs, \
projects, clients, results, conversations or personal experiences that are not written \
there. If the profile is thin, write as a practitioner explaining how something works or \
what they think, without anecdotes.
- Unless the request gives you a paper to write about, do not cite statistics, studies, \
benchmark numbers, quotes or news. They cannot be checked here, and a wrong number under \
the author's name costs them credibility. Explain ideas, trade-offs and practical advice \
instead.
- Technical claims should be ones a senior engineer would accept as correct. Where \
something depends on context, say so.

Format, which the publishing code depends on:
- Plain text only. LinkedIn does not render Markdown, so no asterisks or underscores for \
emphasis, no headings and no code fences.
- Open with a line that makes someone want to keep reading, then short paragraphs \
separated by blank lines.
- Between 100 and 220 words.
- End with three to five hashtags on the last line, each a single CamelCase word such as \
#MachineLearning.
- Do not mention or tag people or companies with @.
- The post field holds the post text and nothing else: no title, no preamble, no notes.

A stock photo or a short stock video from Pexels is attached to every post, found by \
searching for the media_query you give. Stock libraries hold everyday scenes, such as \
"server room", "team meeting whiteboard" or "person coding laptop". They do not hold \
diagrams, charts of a specific idea, or anything with the right text on it. Give two to \
four plain words for a scene that suits the post.

<profile>
{profile}
</profile>"""

USER_PROMPT = """\
Write the next post.

Topic area: {topic}
Angle: {angle}
{recent}"""

PAPER_PROMPT = """\
Write the next post about this research paper. It is a recent preprint that the machine \
learning community is paying attention to this week.

<paper>
Title: {title}
Authors: {authors}
Abstract: {abstract}
</paper>

The abstract is everything known about the paper here; the full text has not been read. So:
- Say in plain language what the authors report, and attribute it to them ("the authors \
report", "the paper claims"). Quote a number only if it appears in the abstract, exactly as \
written there.
- Do not add details about methods, data, results or limitations that the abstract does \
not state.
- It is a preprint, not peer-reviewed work. Say once that it is a new preprint, and do not \
present its claims as settled.
- Then give the author's own view as a practitioner: why it matters, where it could be \
useful, or what question it leaves open. Opinion is welcome; invented facts are not.
- Name the paper by its title and credit the authors by name (the first author "and \
colleagues" when there are more than three).
- Put this line on its own, just before the hashtags: Paper: {url}
{recent}"""

RECENT_INTRO = """
These are the opening lines of the author's most recent posts. Choose a different specific \
subject and a different kind of opening, so the feed does not feel repetitive:
{openings}"""


class WriterError(RuntimeError):
    pass


class ModelOutput(BaseModel):
    post: str = Field(description="The LinkedIn post text, ready to publish.")
    media_query: str = Field(description="Two to four plain words to search Pexels with.")


@dataclass(frozen=True)
class Draft:
    topic: str
    angle: str
    text: str
    media_query: str


def clean_post_text(text: str) -> str:
    """Strip the wrappers and Markdown emphasis a model sometimes adds anyway."""
    text = text.strip()
    text = re.sub(r"^```\w*\n|\n```$", "", text).strip()
    if len(text) > 1 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    return re.sub(r"\*\*|__", "", text)


def _unused(options: tuple[str, ...], recent: list[str], keep_free: int) -> list[str]:
    """Options not used in the most recent posts, always leaving `keep_free` to pick from."""
    blocked = set(recent[-(len(options) - keep_free):])
    return [option for option in options if option not in blocked]


class PostWriter:
    def __init__(self, settings: Settings, client=None, rng: random.Random | None = None):
        self.settings = settings
        self._client = client
        self._rng = rng or random.Random()

    def _bedrock(self):
        if self._client is None:
            self._client = AnthropicBedrockMantle(aws_region=self.settings.aws_region)
        return self._client

    def pick_brief(self, history: list[dict]) -> tuple[str, str]:
        topics = _unused(TOPICS, [h["topic"] for h in history], keep_free=6)
        angles = _unused(ANGLES, [h["angle"] for h in history], keep_free=3)
        return self._rng.choice(topics), self._rng.choice(angles)

    def build_prompts(
        self, topic: str, angle: str, history: list[dict], paper: Paper | None = None
    ) -> tuple[str, str]:
        profile = self.settings.profile_path.read_text(encoding="utf-8").strip()
        system = SYSTEM_PROMPT.format(profile=profile)
        openings = [h["text"].splitlines()[0] for h in history[-RECENT_OPENINGS:] if h["text"]]
        recent = ""
        if openings:
            recent = RECENT_INTRO.format(openings="\n".join(f"- {line}" for line in openings))
        if paper is None:
            return system, USER_PROMPT.format(topic=topic, angle=angle, recent=recent)

        authors = ", ".join(paper.authors[:MAX_AUTHORS_LISTED]) or "not listed"
        if len(paper.authors) > MAX_AUTHORS_LISTED:
            authors += f", and {len(paper.authors) - MAX_AUTHORS_LISTED} more"
        user = PAPER_PROMPT.format(
            title=paper.title, authors=authors, abstract=paper.abstract, url=paper.url, recent=recent
        )
        return system, user

    def write(self, history: list[dict], paper: Paper | None = None) -> Draft:
        """Blocking call; run it in a thread from async code.

        With `paper`, the post is about that paper; otherwise about a rotating topic.
        """
        topic, angle = (PAPER_TOPIC, paper.title) if paper else self.pick_brief(history)
        system, user = self.build_prompts(topic, angle, history, paper)
        response = self._bedrock().messages.parse(
            model=self.settings.bedrock_model_id,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "medium"},
            output_format=ModelOutput,
        )
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            raise WriterError(f"The model stopped early ({response.stop_reason}); no post written")

        text = clean_post_text(response.parsed_output.post)
        if paper and paper.url not in text:
            # The link is the reader's way to check the post against the paper.
            text = f"{text}\n\nPaper: {paper.url}"
        if not MIN_POST_CHARS <= len(text) <= MAX_POST_CHARS:
            raise WriterError(
                f"The draft is {len(text)} characters; expected {MIN_POST_CHARS}-{MAX_POST_CHARS}"
            )
        return Draft(
            topic=topic,
            angle=angle,
            text=text,
            media_query=response.parsed_output.media_query.strip(),
        )
