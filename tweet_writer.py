"""
tweet_writer.py — Write the daily tweets.

The model writes only the text; this module appends the link and enforces the
length, because models miscount characters and invent placeholders for missing links.
"""

from __future__ import annotations

import json
import logging
import re

from shared import models as shared_models

log = logging.getLogger(__name__)

TWEET_LIMIT = 140    # as Twitter counts it
LINK_LENGTH = 23     # Twitter counts every URL as 23 characters
_SAFETY_MARGIN = 16  # ask for less than the limit so a miscount still fits
_ATTEMPTS = 5
# Structured output: the tweet comes back in its own field, so the model's working
# ("Count: let me check length…") can no longer end up in the tweet (2026-12-23).
_SCHEMA = {
    "type": "object",
    "properties": {"tweet": {"type": "string"}},
    "required": ["tweet"],
    "additionalProperties": False,
}


def mark_owned(stories: list[dict], items: list[dict]) -> None:
    """Set `is_owned_source` from the inputs: the model's own guess is unreliable."""
    owned = [i for i in items if i.get("is_owned_source")]
    labels = {i["from"] for i in owned}
    urls = {i.get("thread_id", "").removeprefix("web:").split("?")[0] for i in owned} - {""}
    for s in stories:
        s["is_owned_source"] = s.get("from_newsletter") in labels or s.get("source") in urls


def _prompt(story: dict, max_chars: int, previous: str = "") -> str:
    if story.get("is_owned_source"):
        voice = (
            "- This is the author's OWN content. Write in first person ('I', 'my'). "
            "Tone: personal and inviting, promoting the author's work. No hashtags. No emojis."
        )
    else:
        voice = "- Factual and punchy. Third person. No hashtags. No emojis."
    return (
        "Write the text of a single tweet about this story.\n"
        f"{voice}\n"
        "- Use only facts from the summary.\n"
        f"- {max_chars} characters or fewer.\n"
        "- Do not include a link or a placeholder for one.\n"
        "- Return only the tweet text.\n\n"
        f"Story summary: {story.get('summary', '')}"
    ) + (
        f"\n\nYour previous draft was {len(previous)} characters, too long: \"{previous}\"\n"
        f"Rewrite it in {max_chars} characters or fewer: keep one fact, drop the rest."
        if previous else ""
    )


def _ask(prompt: str, openai_client, anthropic_client) -> str:
    if anthropic_client:
        try:
            resp = anthropic_client.messages.create(
                model=shared_models.model("standard"),
                max_tokens=4000,  # room for thinking plus the tweet
                messages=[{"role": "user", "content": prompt}],
                extra_body={"output_config": {"effort": "low",
                                              "format": {"type": "json_schema", "schema": _SCHEMA}}},
            )
            return _tweet_field(shared_models.response_text(resp))
        except Exception as e:
            log.warning(f"Claude tweet failed ({e}) — using GPT-4o")
    resp = openai_client.chat.completions.create(
        model=shared_models.model("openai"),
        max_tokens=100,
        messages=[{"role": "user", "content": prompt}],
    )
    return resp.choices[0].message.content


def _tweet_field(answer: str) -> str:
    """The `tweet` field of a structured answer; the answer itself if it is not JSON."""
    try:
        return str(json.loads(answer)["tweet"])
    except (ValueError, KeyError, TypeError):
        return answer


def _shorten(text: str, limit: int) -> str:
    """Cut at a word boundary."""
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def fit_tweet(tweet: str) -> str:
    """Shorten a tweet that already has a link, keeping its first link whole."""
    match = re.search(r"https?://\S+", tweet)
    url = match.group(0) if match else ""
    text = " ".join(re.sub(r"https?://\S+", "", tweet).split())
    limit = TWEET_LIMIT - (LINK_LENGTH + 1 if url else 0)
    if len(text) > limit:
        text = _shorten(text, limit)
    return f"{text} {url}".strip()


def write_tweet(story: dict, openai_client, anthropic_client=None) -> str | None:
    url = str(story.get("source") or "").strip()
    if not url.startswith("http"):
        url = ""
    limit = TWEET_LIMIT - (LINK_LENGTH + 1 if url else 0)
    target = limit - _SAFETY_MARGIN

    text = ""
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            answer = _ask(_prompt(story, target, text), openai_client, anthropic_client)
        except Exception as e:
            log.error(f"Tweet generation failed (attempt {attempt}): {e}")
            continue
        answer = re.sub(r"https?://\S+", "", answer)
        text = " ".join(answer.split()).strip('"') or text
        if text and len(text) <= limit:
            break
        log.warning(f"Tweet text is {len(text)} chars, max {limit} (attempt {attempt}/{_ATTEMPTS})")
    if not text:
        log.error("Tweet generation produced no output — skipping this story.")
        return None
    if len(text) > limit:
        # Never cut it: a truncated draft can carry the model's working (2026-12-23).
        log.warning(f"Tweet still {len(text)} chars after {_ATTEMPTS} attempts — discarded.")
        return None
    tweet = f"{text} {url}" if url else text
    log.info(f"Tweet written ({len(text) + TWEET_LIMIT - limit} Twitter chars): {tweet}")
    return tweet


def write_tweets(stories: list[dict], openai_client, anthropic_client=None) -> list[str]:
    """Write one tweet for each of the 2 highest-graded stories."""
    top2 = sorted(stories, key=lambda s: int(s.get("grade", 0)), reverse=True)[:2]
    tweets = [write_tweet(s, openai_client, anthropic_client) for s in top2]
    return [t for t in tweets if t]
