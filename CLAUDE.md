# Alabama — Claude Code Instructions

## What Alabama does
Alabama is a public, generalised AI-powered daily newsletter briefing agent.
It reads newsletter emails (via AgentMail) and/or web sources (RSS feeds, web pages listed in `sources.md`),
extracts and grades stories with GPT-4o, pushes tweets and a LinkedIn post via Buffer,
and sends a daily HTML briefing email via SMTP.

## Repo layout
- `run_crew.py` — main entry point; orchestrates all steps end-to-end
- `crew.py` — CrewAI crew for composing and sending the briefing email
- `tools.py` — AgentMail read/send wrappers + Buffer tweet tool
- `fetch_web_sources.py` — fetches RSS feeds and web pages from `sources.md`
- `linkedin_post.py` — selects top stories and writes/pushes the LinkedIn post
- `config.py` — parses `STORY_CATEGORIES` and `STORY_SUBCATEGORIES` from env
- `cleanup_inbox.py` — removes processed AgentMail threads older than 7 days
- `context/` — author voice/profile/topics markdown files (gitignored, private)
  - `context/image_style.md` — visual identity (how the image should look)
  - `context/content_types.md` — content-type logic (what kind of image to produce)
- `instagram_post.py` — Instagram image + caption; uses image_style.md + content_types.md
- `linkedin_dropbox.py` — saves the day's LinkedIn post (or `status: no story`) to Dropbox `/LinkedIn/YYYY-MM-DD.md`, then moves day files whose name date is more than 7 days old to Dropbox's deleted files (restorable; only `YYYY-MM-DD.md` directly in `/LinkedIn`). Off unless `LINKEDIN_DROPBOX_ENABLED=true` (patrick only). Never blocks the run.
- `newsletter.py` — public newsletter ("The Daily Fix") sent to a Brevo list; off unless `NEWSLETTER_MODE` is `test` or `live`. The briefing email stays the owner's audit trail and reports the newsletter's status.
- `sources.md` — list of web URLs to fetch daily (gitignored, private)
- `sources.md.example` — committed template for `sources.md`
- `.env.example` — committed reference for all env vars

## Session rules
1. At the START of every session: `git pull` in this repo
2. At the END of every session: `git add -A && git commit -m "..." && git push`
3. Never leave uncommitted changes
4. Work on a feature branch for anything non-trivial

## Git / GitHub
- Remote: https://github.com/pbucquet/Alabama
- Default branch: `main`
- Commit message co-author line: `Co-Authored-By: Patrick and Claude Code`
- Never use `Co-Authored-By: Claude Sonnet` or any Anthropic email

## Environment variables
Required (Alabama exits if missing):
- `OPENAI_API_KEY` — GPT-4o for extraction and tweets (defaults; `EXTRACTION_MODEL` / `TWEET_MODEL=sonnet` use Claude), LinkedIn fallback
- `SENDER_EMAIL`, `SENDER_APP_PASSWORD`, `SENDER_SMTP_SERVER`, `SENDER_SMTP_PORT`
- `SENDER_DISPLAY_NAME` — optional sender name shown in the inbox
- `RECIPIENT_EMAIL`

Optional (relevant step is skipped if absent):
- `ANTHROPIC_API_KEY` — Claude Sonnet for LinkedIn posts; falls back to GPT-4o
- `AGENTMAIL_API_KEY` + `SENDER_INBOX_ID` — newsletter email ingestion
- `BUFFER_ACCESS_TOKEN` + `BUFFER_CHANNEL_ID` — tweet publishing
- `LINKEDIN_CHANNEL_ID` — LinkedIn publishing
- `TWITTER_CHANNEL_ID` — companion tweet from LinkedIn post
- `CONTEXT_DIR` — override for the context/ directory path
- `STORY_CATEGORIES` — pipe-separated `key:label` pairs (default: 4 categories)
- `STORY_SUBCATEGORIES` — pipe-separated `key:label` pairs (default: A–D)

## Category system
Stories get a two-character code: parent category (number) + sub-category (letter).
Both axes are configured via env vars in `STORY_CATEGORIES` / `STORY_SUBCATEGORIES`.
Defaults: `1=AI, 2=Blockchain, 3=Fintech, 4=Consulting` × `A=New Products, B=Funding, C=Use Cases, D=Impact`.
The last category in `STORY_CATEGORIES` wins LinkedIn tie-breaks (treated as rarest).
Config parsing lives in `config.py` — import from there, never hardcode category strings.

## Key behaviours to preserve
- GPT-4o extraction prompt is built dynamically from `config.py` — never hardcode categories in prompts
- Grade filter (≥5) happens in Python after GPT-4o returns all stories, not inside the prompt
- `last_run.json` stores the previous run timestamp; the fetch window uses a 12h overlap to avoid gaps
- Buffer pushes fall back to a local draft file (`tweets_draft.txt`, `linkedin_drafts.txt`) on failure — never raise exceptions that kill the run
- `sources.md` and `context/` are gitignored — never commit them

## EC2 deployment
- EC2 host: `ubuntu@34.237.132.163` (key: `~/.ssh/crewAI.pem`)
- Repo path on EC2: `/home/ubuntu/patrick`
- Venv: `/home/ubuntu/patrick/venv/` (Alabama's own, fully independent)
- To deploy: push to GitHub, then `ssh -i ~/.ssh/crewAI.pem ubuntu@34.237.132.163 "cd /home/ubuntu/patrick && git pull origin main"`
- Do not edit files directly on EC2
- Cron: `30 10 * * *` (10:30 UTC) for `run_crew.py`, `11 11 * * *` for `cleanup_inbox.py`

## EC2 context symlinks (Patrick's voice — do not commit these files)
- `context/profile.md` → `/home/ubuntu/sophie/context/patrick_profile.md`
- `context/voice_and_tone.md` → `/home/ubuntu/sophie/context/voice_and_tone.md`
- `context/topics_and_positions.md` → `/home/ubuntu/sophie/context/topics_and_positions.md`
- Updates to Sophie's context files are automatically picked up by Alabama

## Other EC2 agents — do not touch
- `/home/ubuntu/Justine/` — separate Alabama deployment for a different user (Justine), own venv, own .env, own context. Leave it alone.
- `/home/ubuntu/newsletter-crew/` — decommissioned (no cron, no venv). Exists as reference only.

## Testing safely
Never run `run_crew.py` as a test, even from a copy without Buffer credentials: importing
CrewAI loads the `.env` found above the venv, which puts the real credentials back, and the
run then queues real posts (happened 2026-12-18). Use the tests in `tests/`, or call single functions.
