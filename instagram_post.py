"""
instagram_post.py — Instagram image + caption generator for Alabama.

Pipeline (Claude only, no OpenAI):
  1. Pick the best story not used on Instagram in the last 30 days
  2. Claude draws one simple symbolic illustration (claude_image.py)
  3. Upload the image to Cloudinary (permanent public URL)
  4. Claude writes the caption
  5. Save image + caption in Buffer as a DRAFT. Nothing is ever scheduled: a person
     approves each post in Buffer.

Skipped entirely unless INSTAGRAM_ENABLED=true, because each image costs money.

ENV VARS required:
  ANTHROPIC_API_KEY       — illustration and caption
  BUFFER_ACCESS_TOKEN     — Buffer
  INSTAGRAM_CHANNEL_ID    — Buffer channel ID for Instagram
  CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET — image hosting

ENV VARS optional:
  CONTEXT_DIR             — override for context/ directory
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import datetime, timezone

import importlib.util as _ilu
import requests

log = logging.getLogger(__name__)

# ─── Shared Buffer push ───────────────────────────────────────────────────────
from shared import models as shared_models
from shared.tools.buffer_tool import _graphql as _buffer_graphql

from claude_image import draw


# ─── Context loader ───────────────────────────────────────────────────────────

def _load_image_style() -> str:
    default_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "context")
    context_dir = os.environ.get("CONTEXT_DIR", default_dir)
    path = os.path.join(context_dir, "image_style.md")
    if not os.path.isfile(path):
        log.warning("context/image_style.md not found — using minimal style defaults.")
        return ""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _load_text_guidelines() -> str:
    default_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "context")
    context_dir = os.environ.get("CONTEXT_DIR", default_dir)
    path = os.path.join(context_dir, "instagram_text_guidelines.md")
    if not os.path.isfile(path):
        log.warning("context/instagram_text_guidelines.md not found — using default caption rules.")
        return ""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _load_author_context() -> str:
    default_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "context")
    context_dir = os.environ.get("CONTEXT_DIR", default_dir)
    chunks: list[str] = []
    for root, _, files in os.walk(context_dir):
        for fname in sorted(files):
            if fname.endswith(".md") and fname not in (
                "image_style.md", "content_types.md", "instagram_text_guidelines.md"
            ):
                path = os.path.join(root, fname)
                with open(path, "r", encoding="utf-8") as f:
                    rel = os.path.relpath(path, context_dir)
                    chunks.append(f"## [{rel}]\n{f.read()}")
    return "\n\n---\n\n".join(chunks)


# ─── Cloudinary upload ────────────────────────────────────────────────────────

def _upload_to_cloudinary(image_bytes: bytes) -> str:
    """Upload raw image bytes to Cloudinary and return the permanent URL."""
    cloud_name  = os.environ["CLOUDINARY_CLOUD_NAME"]
    api_key     = os.environ["CLOUDINARY_API_KEY"]
    api_secret  = os.environ["CLOUDINARY_API_SECRET"]

    timestamp = str(int(time.time()))
    folder = "alabama"
    params_to_sign = f"folder={folder}&timestamp={timestamp}"
    signature = hashlib.sha1(f"{params_to_sign}{api_secret}".encode()).hexdigest()

    resp = requests.post(
        f"https://api.cloudinary.com/v1_1/{cloud_name}/image/upload",
        data={
            "timestamp": timestamp,
            "api_key": api_key,
            "signature": signature,
            "folder": folder,
        },
        files={"file": ("image.jpg", image_bytes, "image/jpeg")},
        timeout=60,
    )
    resp.raise_for_status()
    permanent_url = resp.json()["secure_url"]
    log.info(f"Image uploaded to Cloudinary: {permanent_url}")
    return permanent_url


# ─── Caption writer ───────────────────────────────────────────────────────────

def _write_caption(
    story: dict,
    author_context: str,
    text_guidelines: str,
    is_owned: bool,
    client,
) -> str:
    """Write an Instagram caption following instagram_text_guidelines.md."""
    guidelines_block = (
        f"INSTAGRAM CAPTION GUIDELINES:\n{text_guidelines}\n\n---\n\n"
        if text_guidelines else ""
    )
    context_block = (
        f"ABOUT THE AUTHOR:\n{author_context}\n\n---\n\n" if author_context else ""
    )
    if is_owned:
        voice_note = (
            "This is the author's OWN content. Write in first person ('je', 'mon', 'ma'). "
            "Warm, personal, and inviting — promote the author's work without aggressive marketing."
        )
    else:
        voice_note = (
            "Write as a thoughtful reflective voice connected to the author's universe. "
            "Third person or universal 'on/nous', contemplative, no corporate language."
        )

    prompt = (
        f"{guidelines_block}"
        f"{context_block}"
        f"Write an Instagram caption for the following story.\n\n"
        f"VOICE NOTE: {voice_note}\n\n"
        f"ADDITIONAL RULES:\n"
        f"- Follow the guidelines above precisely for tone, structure, length and hashtags.\n"
        f"- Do NOT summarise the news — extract the psychological or symbolic question behind it.\n"
        f"- Return ONLY the caption text, nothing else.\n\n"
        f"STORY:\n"
        f"Subject : {story.get('subject', '')}\n"
        f"Summary : {story.get('summary', '')}\n"
        f"Source  : {story.get('source', '')}\n"
    )

    response = client.messages.create(
        model=shared_models.model("standard"),
        max_tokens=400 + 4000,  # room for thinking (Claude 5.5 thinks by default)
        timeout=120.0,
        messages=[{"role": "user", "content": prompt}],
    )
    return shared_models.response_text(response).strip()


# ─── Buffer draft ─────────────────────────────────────────────────────────────

# Buffer removes image.url on 2027-04-14. From then on, upload the file to
# https://uploads.buffer.com/uploads and pass image.id (the key needs assets:write).
_DRAFT_MUTATION = """
mutation CreatePost {
  createPost(input: {
    text: %s,
    channelId: %s,
    metadata: { instagram: { type: post, shouldShareToFeed: true } },
    schedulingType: automatic,
    mode: addToQueue,
    saveToDraft: true,
    assets: [{ image: { url: %s } }]
  }) {
    ... on PostActionSuccess { post { id status } }
    ... on MutationError { message }
  }
}
"""


def _save_buffer_draft(caption: str, image_url: str, channel_id: str) -> bool:
    """Save the post in Buffer as a draft. Returns False on failure; never raises."""
    mutation = _DRAFT_MUTATION % tuple(json.dumps(v) for v in (caption, channel_id, image_url))
    result = _buffer_graphql(mutation, os.environ.get("BUFFER_ACCESS_TOKEN", ""))
    created = (result.get("data") or {}).get("createPost") or {}
    post = created.get("post") or {}
    if post.get("id"):
        log.info(f"Buffer Instagram post created — ID: {post['id']} — status: {post.get('status')}")
        if post.get("status") != "draft":
            log.error("Buffer did not save the Instagram post as a draft. Check the queue.")
        return True
    log.error(f"Buffer Instagram draft failed: {created.get('message') or result}")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instagram_drafts.txt")
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"\n{'=' * 60}\n{datetime.now(timezone.utc).isoformat()} {image_url}\n{caption}\n")
    return False


# ─── Deduplication ───────────────────────────────────────────────────────────

_POSTED_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instagram_posted.json")
_POSTED_MAX_DAYS = 30  # forget URLs older than this


def _load_posted_urls() -> dict:
    """Return {url: iso_date_str} for recently posted stories."""
    if not os.path.isfile(_POSTED_LOG):
        return {}
    with open(_POSTED_LOG, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_posted_url(url: str) -> None:
    """Record a URL as posted today."""
    posted = _load_posted_urls()
    cutoff = datetime.now(timezone.utc).timestamp() - _POSTED_MAX_DAYS * 86400
    # prune old entries
    posted = {u: d for u, d in posted.items()
              if datetime.fromisoformat(d).timestamp() > cutoff}
    posted[url] = datetime.now(timezone.utc).isoformat()
    with open(_POSTED_LOG, "w", encoding="utf-8") as f:
        json.dump(posted, f, indent=2)


def _select_story(stories: list[dict]) -> dict:
    """Pick the highest-graded story whose URL hasn't been posted recently."""
    posted = _load_posted_urls()
    ranked = sorted(stories, key=lambda s: int(s.get("grade", 0)), reverse=True)
    for s in ranked:
        # Stories carry their link in "source"; a story without one cannot be tracked.
        if s.get("source", "") not in posted:
            log.info(f"Instagram story selected: grade={s.get('grade')} | {s.get('subject','')[:70]}")
            return s
    # all stories already posted — fall back to top story and log a warning
    log.warning("Instagram: all stories have been posted recently — reusing top story.")
    return ranked[0]


# ─── Main entry point ─────────────────────────────────────────────────────────

_REQUIRED = (
    "ANTHROPIC_API_KEY", "BUFFER_ACCESS_TOKEN", "INSTAGRAM_CHANNEL_ID",
    "CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET",
)


def generate_and_push_instagram(
    stories: list[dict],
    owned_source_labels: set | None = None,
) -> dict | None:
    """
    Select a story, draw it, upload it, write the caption, save a Buffer draft.

    Returns None if skipped or failed, else a dict with keys:
      story, image_url, caption, instagram_pushed, instagram_enabled
    """
    if os.environ.get("INSTAGRAM_ENABLED", "false").strip().lower() != "true":
        log.info("Instagram: INSTAGRAM_ENABLED is not true — skipping.")
        return None
    if not stories:
        log.info("Instagram: no stories — skipping.")
        return None
    missing = [k for k in _REQUIRED if not os.environ.get(k)]
    if missing:
        log.warning(f"Instagram: missing env vars {missing} — skipping.")
        return None

    from anthropic import Anthropic
    client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    story = _select_story(stories)
    is_owned = bool(
        story.get("is_owned_source")
        or (owned_source_labels and story.get("from_newsletter", "") in owned_source_labels)
    )

    try:
        # Caption first: it is cheap, so a failure there does not waste an image.
        caption = _write_caption(story, _load_author_context(), _load_text_guidelines(), is_owned, client)
        log.info(f"Instagram caption ({len(caption)} chars):\n{caption[:200]}…")
        image_url = _upload_to_cloudinary(draw(story, _load_image_style(), client))
    except Exception as e:
        log.error(f"Instagram generation failed: {e}", exc_info=True)
        return None

    saved = _save_buffer_draft(caption, image_url, os.environ["INSTAGRAM_CHANNEL_ID"])
    if saved and story.get("source"):
        _save_posted_url(story["source"])

    return {
        "story":             story,
        "image_url":         image_url,
        "caption":           caption,
        "instagram_pushed":  saved,
        "instagram_enabled": True,
    }
