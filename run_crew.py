"""
run_crew.py — Entry point for daily newsletter briefing crew.
Grades stories and writes tweets with GPT-4o or Claude, then renders the email in Python.
"""

import os
import sys
import json
import logging
import shutil
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from story_language import language_rule
from tweet_writer import mark_owned, write_tweets

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

# ─── Alabama Lite config fetch ────────────────────────────────────────────────
# If ALABAMA_API_KEY is set, pull instance config from the alabama-lite UI and
# override env vars so .env values are the fallback, not the source of truth.

_lite_api_key = os.environ.get("ALABAMA_API_KEY", "")
_lite_url = os.environ.get("ALABAMA_LITE_URL", "https://alabama.plzfix.ai").rstrip("/")

if _lite_api_key:
    try:
        import requests as _r
        _resp = _r.get(
            f"{_lite_url}/api/v1/config",
            headers={"Authorization": f"Bearer {_lite_api_key}"},
            timeout=10,
        )
        if _resp.ok:
            _cfg = _resp.json()
            # Simple env-var overrides
            _ENV_MAP = {
                "agent_name":              "AGENT_NAME",
                "story_categories":        "STORY_CATEGORIES",
                "story_subcategories":     "STORY_SUBCATEGORIES",
                "grade_criteria":          "GRADE_CRITERIA",
                "grade_criteria_addendum": "GRADE_CRITERIA_ADDENDUM",
                "post_language":           "POST_LANGUAGE",
                "post_style":              "POST_STYLE",
            }
            for _field, _var in _ENV_MAP.items():
                if _cfg.get(_field):
                    os.environ[_var] = _cfg[_field]

            # Context files — write to a sibling dir and point CONTEXT_DIR there
            _context_fields = {
                "profile.md":          _cfg.get("profile_md", ""),
                "voice_and_tone.md":   _cfg.get("voice_and_tone_md", ""),
                "topics_and_positions.md": _cfg.get("topics_md", ""),
            }
            if any(_context_fields.values()):
                _ctx_dir = os.path.join(os.path.dirname(__file__), "context_from_lite")
                os.makedirs(_ctx_dir, exist_ok=True)
                for _fname, _content in _context_fields.items():
                    _fpath = os.path.join(_ctx_dir, _fname)
                    if _content:
                        with open(_fpath, "w", encoding="utf-8") as _fh:
                            _fh.write(_content)
                    elif os.path.exists(_fpath):
                        os.remove(_fpath)
                os.environ["CONTEXT_DIR"] = _ctx_dir
        else:
            sys.stderr.write(
                f"[alabama-lite] Config fetch failed: HTTP {_resp.status_code} — "
                "falling back to .env values\n"
            )
    except Exception as _e:
        sys.stderr.write(f"[alabama-lite] Config fetch error: {_e} — falling back to .env values\n")

# ─── Sophie notification helper ───────────────────────────────────────────────

import requests as _req

def notify_sophie(message: str) -> None:
    """Fire-and-forget POST to Sophie's notify server on localhost:5555."""
    agent_name = os.environ.get("AGENT_NAME", "Alabama")
    try:
        _req.post(
            "http://localhost:5555/notify",
            json={"message": f"[{agent_name}] {message}"},
            timeout=5,
        )
    except Exception as e:
        log.warning(f"notify_sophie failed (non-fatal): {e}")

# ─── Logging ──────────────────────────────────────────────────────────────────


log_path = os.path.join(os.path.dirname(__file__), "logs", "crew.log")
os.makedirs(os.path.dirname(log_path), exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(log_path),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

# ─── Helpers ──────────────────────────────────────────────────────────────────

def _enabled(var: str, default: bool = True) -> bool:
    """Read a boolean env var. Absent → default. 'true'/'1'/'yes' → True. Anything else → False."""
    val = os.environ.get(var)
    if val is None:
        return default
    return val.strip().lower() in ("true", "1", "yes")

# ─── Validate environment ─────────────────────────────────────────────────────

REQUIRED_ENV = ["OPENAI_API_KEY"]

# SMTP vars only required when EMAIL_ENABLED (default true)
if _enabled("EMAIL_ENABLED"):
    REQUIRED_ENV += ["RECIPIENT_EMAIL", "SENDER_EMAIL", "SENDER_APP_PASSWORD"]

missing = [k for k in REQUIRED_ENV if not os.environ.get(k)]
if missing:
    log.error(f"Missing required environment variables: {missing}")
    sys.exit(1)

# ─── Today's date ─────────────────────────────────────────────────────────────

try:
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
except ImportError:
    et = timezone(timedelta(hours=-4))

today_et = datetime.now(et).strftime("%B %d, %Y")
today_iso = datetime.now(et).strftime("%Y-%m-%d")

log.info(f"=== Daily Newsletter Crew starting — {datetime.now().isoformat()} ===")
log.info(f"=== Today: {today_et} ===")

# ─── Step 1: Determine fetch window ───────────────────────────────────────────
# CRITICAL: Read the old timestamp BEFORE writing the new one.

last_run_path = os.path.join(os.path.dirname(__file__), "last_run.json")
backup_path = last_run_path + ".bak"

# Read previous run timestamp first
since = datetime.now(timezone.utc) - timedelta(hours=36)  # safe default
try:
    with open(last_run_path, "r") as f:
        last_run = json.load(f)
    since = datetime.fromisoformat(last_run["last_run_at"]) - timedelta(hours=12)
    log.info(f"Using last_run timestamp (with 12h overlap): {since.isoformat()}")
    #since = datetime.fromisoformat(last_run["last_run_at"])
    #log.info(f"Using last_run timestamp: {since.isoformat()}")
except FileNotFoundError:
    log.info(f"No last_run.json found — using 24h fallback: {since.isoformat()}")
except Exception as e:
    log.warning(f"Could not read last_run.json ({e}) — using 24h fallback: {since.isoformat()}")

# Back up old file before overwriting
try:
    if os.path.exists(last_run_path):
        shutil.copy2(last_run_path, backup_path)
except Exception as e:
    log.warning(f"Could not back up last_run.json: {e}")

# Now write current timestamp for the NEXT run
with open(last_run_path, "w") as f:
    json.dump({
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        "today_date": today_et,
    }, f, indent=2)

log.info(f"Fetch window: {since.isoformat()} → now")

# ─── Step 2: Fetch emails ─────────────────────────────────────────────────────

import re

from shared.text import clean_json, strip_html  # noqa: E402  (same functions, shared copy)

emails = []
agentmail_key = os.environ.get("AGENTMAIL_API_KEY", "")
inbox_id = os.environ.get("SENDER_INBOX_ID", "")

if agentmail_key and inbox_id:
    try:
        from agentmail import AgentMail
        client_am = AgentMail(api_key=agentmail_key)
        threads = client_am.inboxes.threads.list(
            inbox_id=inbox_id,
            after=since,
            limit=50,
            include_spam=True,
        )
        log.info(f"Fetched {len(threads.threads)} email threads from AgentMail")
        for thread in threads.threads:
            try:
                detail = client_am.inboxes.threads.get(
                    inbox_id=inbox_id,
                    thread_id=thread.thread_id,
                )
                msg = detail.messages[0] if detail.messages else None
                if not msg:
                    continue
                body = msg.text or ""
                if not body and msg.html:
                    body = strip_html(msg.html)
                body = clean_json(body)
                emails.append({
                    "thread_id": thread.thread_id,
                    "subject": msg.subject or "(no subject)",
                    "from": msg.from_ or "",
                    "body_text": body[:6000],
                })
            except Exception as e:
                log.warning(f"Error reading thread {thread.thread_id}: {e}")
        log.info(f"Successfully read {len(emails)} emails")
    except Exception as e:
        log.warning(f"AgentMail fetch failed (non-fatal): {e}", exc_info=True)
else:
    log.info("AGENTMAIL_API_KEY or SENDER_INBOX_ID not set — skipping newsletter email fetch")

total_fetched = len(emails)

# ─── Step 2b: Fetch web sources ───────────────────────────────────────────────

owned_source_labels: set[str] = set()
try:
    from fetch_web_sources import fetch_web_sources, get_owned_urls
    _repo_root = os.path.dirname(os.path.abspath(__file__))
    web_items = fetch_web_sources(sources_path=os.path.join(_repo_root, "sources.md"), since=since)
    if web_items:
        emails.extend(web_items)
        owned_source_labels = {
            item["from"] for item in web_items if item.get("is_owned_source")
        }
        log.info(
            f"Added {len(web_items)} item(s) from web sources — "
            f"{len(owned_source_labels)} owned source label(s) — "
            f"total inputs: {len(emails)}"
        )
except Exception as e:
    log.warning(f"Web source fetch failed (non-fatal): {e}", exc_info=True)

# ─── Step 3: Extract and grade stories ───────────────────────────────────────
# The model returns ALL relevant stories (any grade).
# Grade filtering happens in Python so we can count accurately.

all_extracted_stories = []
stories = []  # grade >= 5

if emails:
    import anthropic as _anthropic
    import openai
    from alabama_core.config import get_categories, get_subcategories, get_all_codes
    from alabama_core.extract_stories import extract_stories as _extract_stories

    oc = openai.OpenAI(api_key=os.environ["OPENAI_API_KEY"])

    # EXTRACTION_MODEL: "sonnet" or "haiku" for Claude; default is GPT-4o
    _extraction_model = os.environ.get("EXTRACTION_MODEL", "").strip().lower()
    _ac_extract = (
        _anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        if _extraction_model in ("haiku", "sonnet") and os.environ.get("ANTHROPIC_API_KEY")
        else None
    )

    # Load existing stories for deduplication
    state_path = os.path.join(os.path.dirname(__file__), "daily_brief.json")
    existing_sources = []
    fresh = []
    try:
        with open(state_path, "r") as f:
            existing = json.load(f)
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        fresh = [
            s for s in existing.get("stories", [])
            if datetime.fromisoformat(
                s.get("timestamp", "2000-01-01").replace("Z", "+00:00")
            ) > cutoff
        ]
        existing_sources = [s.get("source", "") for s in fresh if s.get("source")]
        log.info(f"Loaded {len(fresh)} existing stories for deduplication ({len(existing_sources)} sources)")
    except FileNotFoundError:
        log.info("No existing state file — starting fresh")
    except Exception as e:
        log.warning(f"Could not load state: {e}")

    _default_grade_criteria = (
        "Grade stories 1–10 using these thresholds:\n"
        "1–2: off-topic, purely promotional, or no factual substance.\n"
        "3–4: real topic but weak signal — vague, speculative, unverified, or too narrow/local to matter beyond a very small audience.\n"
        "5–6: relevant and factual, but limited impact — recap of already-known developments, an incremental step, or a single isolated actor with no broader implication.\n"
        "7–8: meaningful development — a notable event, study, decision, or shift with clear implications beyond the immediate context; well-sourced.\n"
        "9–10: landmark — redefines or significantly disrupts the field; involves major actors or authoritative sources; genuinely new, not a recap; high relevance for anyone working in this space."
    )
    _grade_criteria = os.environ.get("GRADE_CRITERIA", _default_grade_criteria)
    _addendum = os.environ.get("GRADE_CRITERIA_ADDENDUM", "").strip()
    if _addendum:
        _grade_criteria += "\n\nINSTANCE-SPECIFIC ADJUSTMENTS:\n" + _addendum
    _grade_criteria += language_rule(os.environ.get("STORY_LANGUAGE", ""))
    _cats = get_categories()
    _subcats = get_subcategories()
    _codes = ",".join(get_all_codes())

    all_extracted_stories = _extract_stories(
        items=emails,
        cats=_cats,
        subcats=_subcats,
        codes=_codes,
        grade_criteria=_grade_criteria,
        existing_sources=existing_sources,
        openai_client=oc,
        anthropic_client=_ac_extract,
        use_haiku=bool(_ac_extract),
        claude_role="standard" if _extraction_model == "sonnet" else "fast",
    )
    mark_owned(all_extracted_stories, emails)

    # Hard dedup: remove any story whose source URL was already seen (GPT-4o hint is unreliable)
    _seen_sources = set(existing_sources)
    _deduped = []
    for s in all_extracted_stories:
        src = s.get("source", "").strip()
        if src and src in _seen_sources:
            log.info(f"Dedup: skipping already-seen story '{s.get('title', '')}' ({src[:60]})")
            continue
        if src:
            _seen_sources.add(src)
        _deduped.append(s)
    all_extracted_stories = _deduped

    # Filter by grade in Python — gives accurate counts
    _min_brief_grade = int(os.environ.get("MIN_BRIEF_GRADE", "5"))
    stories = [s for s in all_extracted_stories if int(s.get("grade", 0)) >= _min_brief_grade]

    log.info(
        f"Story extraction complete: "
        f"{total_fetched} emails fetched | "
        f"{len(all_extracted_stories)} stories extracted | "
        f"{len(stories)} stories included (grade>={_min_brief_grade})"
    )

    # Save state — store all extracted stories (not just the filtered ones)
    # so the deduplication list stays complete regardless of MIN_BRIEF_GRADE
    all_stories = fresh + all_extracted_stories
    try:
        with open(state_path, "w") as f:
            json.dump({
                "stories": all_stories,
                "updated": datetime.now(timezone.utc).isoformat(),
            }, f, indent=2)
        log.info(f"State saved: {len(all_stories)} total stories on disk")
    except Exception as e:
        log.error(f"State save failed: {e}")

# ─── Step 4: Write and push tweets directly via Python ───────────────────────

import importlib.util as _ilu
from shared.tools.buffer_tool import push_to_buffer as _push_to_buffer  # noqa: E402


def push_tweet_to_buffer(tweet_text: str) -> bool:
    token      = os.environ.get("BUFFER_ACCESS_TOKEN", "")
    channel_id = os.environ.get("BUFFER_CHANNEL_ID", "")
    draft_path = os.path.join(os.path.dirname(__file__), "tweets_draft.txt")
    ok = _push_to_buffer(tweet_text, channel_id, token, label="tweet", draft_path=draft_path)
    if not ok:
        notify_sophie(f"Buffer push failed (tweet). Draft saved to tweets_draft.txt.")
    return ok


log.info("=== Step 4: Writing and pushing tweets ===")
tweet_texts = []
tweet_push_results = []  # parallel list: True/False per tweet
if stories and _enabled("TWITTER_ENABLED"):
    # TWEET_MODEL=sonnet uses Claude Sonnet; default is GPT-4o
    _ac_tweets = (
        _anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        if os.environ.get("TWEET_MODEL", "").strip().lower() == "sonnet" and os.environ.get("ANTHROPIC_API_KEY")
        else None
    )
    tweet_texts = write_tweets(stories, oc, _ac_tweets)
    log.info(f"Tweets written: {len(tweet_texts)}")
    if os.environ.get("BUFFER_ACCESS_TOKEN") and os.environ.get("BUFFER_CHANNEL_ID"):
        pushed = 0
        for tweet in tweet_texts:
            ok = push_tweet_to_buffer(tweet)
            tweet_push_results.append(ok)
            if ok:
                pushed += 1
        log.info(f"Tweets pushed to Buffer: {pushed}/{len(tweet_texts)}")
    else:
        tweet_push_results = [False] * len(tweet_texts)
        log.info("BUFFER_CHANNEL_ID not set — tweets written but not pushed to Buffer")
elif not _enabled("TWITTER_ENABLED"):
    log.info("TWITTER_ENABLED=false — skipping tweets")
else:
    log.info("No stories — skipping tweets")

# ─── Step 4b: Generate and push LinkedIn post(s) ─────────────────────────────

log.info("=== Step 4b: Generating LinkedIn post(s) from top stories ===")
linkedin_results = []
linkedin_step_crashed = False
try:
    from linkedin_post import generate_and_push_linkedin_posts
    linkedin_results = generate_and_push_linkedin_posts(stories, owned_source_labels=owned_source_labels)
    for lr in linkedin_results:
        status = "✓ pushed" if lr["linkedin_pushed"] else "✗ draft saved"
        story = lr.get('story', {})
        log.info(
            f"LinkedIn [{status}] grade={story.get('grade')} | "
            f"{story.get('subject', '')[:60]}"
        )
        if not lr["linkedin_pushed"] and _enabled("LINKEDIN_ENABLED") and os.environ.get("LINKEDIN_CHANNEL_ID"):
            notify_sophie("Buffer push failed (LinkedIn). Post saved to linkedin_drafts.txt.")
except Exception as e:
    log.error(f"LinkedIn post step failed: {e}", exc_info=True)
    linkedin_step_crashed = True
    notify_sophie(f"LinkedIn post step crashed: {str(e)[:120]}")

# ─── Step 4b2: Save the LinkedIn post to Dropbox ─────────────────────────────
# Off unless LINKEDIN_DROPBOX_ENABLED is true. Never stops the steps below.
# Skipped if the LinkedIn step crashed, so a crash is not recorded as "no story".

if not linkedin_step_crashed:
    try:
        from linkedin_dropbox import save_linkedin_note
        linkedin_dropbox_status = save_linkedin_note(linkedin_results, datetime.now(et))
    except Exception as e:
        linkedin_dropbox_status = f"FAILED: {e}"
        log.error(f"LinkedIn Dropbox step crashed: {e}", exc_info=True)
    if linkedin_dropbox_status != "off":
        log.info(f"LinkedIn Dropbox: {linkedin_dropbox_status}")
    if linkedin_dropbox_status.startswith("FAILED"):
        notify_sophie(f"LinkedIn post not saved to Dropbox — {linkedin_dropbox_status[:120]}")

    # Clean-up: day files more than 7 days old (date in the name), restorable delete.
    try:
        from linkedin_dropbox import clean_old_notes
        cleanup_status = clean_old_notes(datetime.now(et))
    except Exception as e:
        cleanup_status = f"FAILED: {e}"
    if cleanup_status != "off":
        log.info(f"LinkedIn Dropbox clean-up: {cleanup_status}")

# ─── Step 4c: Generate Instagram image + caption ─────────────────────────────

log.info("=== Step 4c: Generating Instagram image and caption ===")
instagram_result = None
try:
    from instagram_post import generate_and_push_instagram
    instagram_result = generate_and_push_instagram(stories, owned_source_labels=owned_source_labels)
    if instagram_result:
        status = "✓ Buffer draft" if instagram_result["instagram_pushed"] else "(not saved)"
        log.info(
            f"Instagram [{status}] image={instagram_result['image_url'][:60]}… | "
            f"caption={instagram_result['caption'][:60]}…"
        )
        if instagram_result.get("instagram_enabled") and not instagram_result["instagram_pushed"]:
            notify_sophie("Buffer push failed (Instagram). Check instagram_drafts.txt.")
except Exception as e:
    log.error(f"Instagram step failed: {e}", exc_info=True)
    notify_sophie(f"Instagram step crashed: {str(e)[:120]}")

# ─── Step 4d: Public newsletter (The Daily Fix) via Brevo ────────────────────
# Off unless NEWSLETTER_MODE is test or live. Never stops the audit email below.

log.info("=== Step 4d: Public newsletter ===")
from newsletter import run_newsletter
import anthropic as _anthropic_news
_ac_news = (
    _anthropic_news.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    if os.environ.get("ANTHROPIC_API_KEY") else None
)
newsletter_status = run_newsletter(
    stories, linkedin_results, datetime.now(et), len(all_extracted_stories), _ac_news
)
log.info(f"Newsletter: {newsletter_status}")
if newsletter_status.startswith("FAILED"):
    notify_sophie(f"Newsletter {newsletter_status[:120]}")

# ─── Step 5: Render and send email ───────────────────────────────────────────

from email_renderer import render_briefing_email, send_briefing_email

email_subject_prefix = os.environ.get("EMAIL_SUBJECT_PREFIX", "Daily Newsletter Briefing")

tweets_dict = {
    "tweet1":        tweet_texts[0] if len(tweet_texts) > 0 else "",
    "tweet1_pushed": tweet_push_results[0] if len(tweet_push_results) > 0 else False,
    "tweet2":        tweet_texts[1] if len(tweet_texts) > 1 else "",
    "tweet2_pushed": tweet_push_results[1] if len(tweet_push_results) > 1 else False,
}

linkedin_posts = [
    {
        "sub_category":    lr["sub_category"],
        "stories_used":    len(lr["selected_stories"]),
        "top_grade":       max((s.get("grade", 0) for s in lr["selected_stories"]), default=0),
        "linkedin_post":   lr["linkedin_post"],
        "linkedin_pushed": lr["linkedin_pushed"],
    }
    for lr in linkedin_results
]

try:
    subject, body_html = render_briefing_email(
        today_date=today_et,
        email_subject_prefix=email_subject_prefix,
        stories=stories,
        emails=[{"from": e["from"], "subject": e["subject"]} for e in emails],
        total_fetched=total_fetched,
        total_extracted=len(all_extracted_stories),
        total_included=len(stories),
        tweets=tweets_dict,
        linkedin_posts=linkedin_posts,
        instagram=instagram_result or {},
        newsletter_status=newsletter_status,
    )
    if _enabled("EMAIL_ENABLED"):
        result = send_briefing_email(subject, body_html)
        log.info("=== Email sent successfully ===")
        log.info(f"Result: {result}")
    else:
        log.info("EMAIL_ENABLED=false — briefing email rendered but not sent")
except Exception as e:
    log.error(f"Email step failed: {e}", exc_info=True)
    sys.exit(1)
