"""
newsletter.py — public daily newsletter ("The Daily Fix") sent to a Brevo list.

Separate from the briefing email, which stays the owner's audit trail.
Order: Story of the day (today's LinkedIn post) → Today in 2 min → one section per category.
Claude merges stories about the same event and writes the 2-minute summary; links always
come from the stories themselves, never from the model.

NEWSLETTER_MODE: off (default) | test (Brevo test send to NEWSLETTER_TEST_EMAIL only) | live (send to the list).
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
from datetime import datetime
from urllib.parse import urlparse

import requests

from config import get_categories
from shared import models as shared_models

log = logging.getLogger(__name__)

BREVO_API = "https://api.brevo.com/v3"

ORANGE = "#C94C13"      # plzfix.ai primary, hsl(19 83% 43%)
INK = "#1A1A1A"
GREY = "#737373"
LINE = "#E0E0E0"
CARD = "#F5F5F5"
TINT = "#F1ECE8"
FONT = "Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
HEAD = "'Space Grotesk', Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"

_e = html.escape


def _name() -> str:
    return os.environ.get("NEWSLETTER_NAME", "The Daily Fix").strip() or "The Daily Fix"


def _has_link(url) -> bool:
    return bool(url) and str(url).startswith("http")


def category_names() -> dict:
    """Category labels for readers. NEWSLETTER_CATEGORY_NAMES='4:Consulting & AI Transformation|…' overrides."""
    names = dict(get_categories())
    for pair in os.environ.get("NEWSLETTER_CATEGORY_NAMES", "").split("|"):
        if ":" in pair:
            key, label = pair.split(":", 1)
            if key.strip() and label.strip():
                names[key.strip()] = label.strip()
    return names


# ─── Story of the day ────────────────────────────────────────────────────────

def story_of_the_day(linkedin_results: list) -> dict | None:
    """Turn today's LinkedIn post into an article: first paragraph = title, 👉 lines = links, no hashtags."""
    if not linkedin_results or not (linkedin_results[0].get("linkedin_post") or "").strip():
        return None
    paras, links = [], []
    for block in re.split(r"\n\s*\n", linkedin_results[0]["linkedin_post"].strip()):
        lines = []
        for line in block.splitlines():
            line = line.strip()
            urls = re.findall(r"https?://\S+", line)
            if line.startswith("👉") or (urls and line == urls[0]):
                links += urls
            elif line and not all(w.startswith("#") for w in line.split()):
                lines.append(line)
        if lines:
            paras.append(" ".join(lines))
    if len(paras) < 2:
        return None
    if not links:
        links = [s["source"] for s in linkedin_results[0].get("selected_stories", []) if _has_link(s.get("source"))]
    return {"title": paras[0], "paragraphs": paras[1:], "links": list(dict.fromkeys(links)),
            "stories": linkedin_results[0].get("selected_stories", [])}


# ─── Claude: merge duplicates, write the 2-minute summary ────────────────────

_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["subject", "preheader", "two_min", "items"],
    "properties": {
        "subject": {"type": "string"},
        "preheader": {"type": "string"},
        "two_min": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["lead", "rest"],
            "properties": {"lead": {"type": "string"}, "rest": {"type": "string"}}}},
        "items": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["ids", "title", "summary"],
            "properties": {"ids": {"type": "array", "items": {"type": "integer"}},
                           "title": {"type": "string"}, "summary": {"type": "string"}}}},
    },
}

_PROMPT = """You are the editor of {name}, a daily newsletter for professionals in AI, digital assets and financial services.
Write in {language}. Plain, precise sentences. No hype, no emojis, no exclamation marks.

The lead story of today's issue is already written. Its headline: "{lead}"

Below are today's other stories, each with an id. Do this:
1. ITEMS. Merge stories that report the same event or announcement into one item (list all their ids).
   Never merge different events just because they share a company or topic. Every id must appear in exactly one item.
   For each item write a title (at most 12 words, sentence case, no full stop) and a summary
   (2–3 sentences, at most 70 words) that keeps the concrete facts: names, figures, dates.
   Add nothing that is not in the stories.
2. TWO_MIN. The 5 most important takeaways of the day as single lines (fewer if there are fewer items):
   "lead" is the subject in 1–3 words (bolded in the layout), "rest" completes the sentence (at most 18 words).
   Include the lead story's subject as one of them only if it is among the 5 most important.
3. SUBJECT. An email subject line of at most 60 characters that sums up the lead story above, and nothing else:
   it is what readers see first when they open the email. If there is no lead story today, return "".
4. PREHEADER. One sentence of at most 110 characters naming 2–3 other stories in the issue.

Return JSON only.

STORIES:
{stories}"""


def edit_issue(stories: list, lead_title: str, client, language: str = "English") -> dict:
    """Ask Claude for merged items, the 2-minute summary, subject and preheader. Raises on failure."""
    payload = "\n\n".join(
        f"[{i}] {s.get('title') or s.get('subject', '')}\n{s.get('summary', '')}" for i, s in enumerate(stories)
    )
    response = client.messages.create(
        model=shared_models.model("standard"),
        max_tokens=16000,
        messages=[{"role": "user", "content": _PROMPT.format(
            name=_name(), language=language, lead=lead_title or "(none today)", stories=payload)}],
        extra_body={"output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": _SCHEMA}}},
    )
    text = shared_models.response_text(response)
    return json.loads(text[text.find("{"): text.rfind("}") + 1])


def _fallback(stories: list) -> dict:
    ranked = sorted(range(len(stories)), key=lambda i: -int(stories[i].get("grade", 0)))
    return {
        "subject": "",
        "preheader": "",
        "two_min": [{"lead": "", "rest": stories[i].get("title", "")} for i in ranked[:5]],
        "items": [{"ids": [i], "title": stories[i].get("title", ""), "summary": stories[i].get("summary", "")}
                  for i in range(len(stories))],
    }


def build_issue(stories: list, linkedin_results: list, client=None, language: str = "English") -> dict | None:
    """Everything the template needs. Returns None when there is nothing to send."""
    lead = story_of_the_day(linkedin_results)
    used = {s.get("source") or s.get("title") for s in (lead["stories"] if lead else [])}
    rest = [s for s in stories if (s.get("source") or s.get("title")) not in used]
    if not lead and not rest:
        return None

    edited = None
    if rest and client is not None:
        try:
            edited = edit_issue(rest, lead["title"] if lead else "", client, language)
        except Exception as exc:
            log.warning("Newsletter: Claude editing failed (%s) — using stories as they are", exc)
    edited = edited or _fallback(rest)

    # Validate: every story exactly once; links come only from the stories.
    seen, items = set(), []
    for it in edited.get("items", []):
        ids = [i for i in it.get("ids", []) if isinstance(i, int) and 0 <= i < len(rest) and i not in seen]
        if not ids:
            continue
        seen.update(ids)
        group = [rest[i] for i in ids]
        best = max(group, key=lambda s: int(s.get("grade", 0)))
        items.append({
            "title": (it.get("title") or best.get("title", "")).strip(),
            "summary": (it.get("summary") or best.get("summary", "")).strip(),
            "links": list(dict.fromkeys(s["source"] for s in group if _has_link(s.get("source")))),
            "category": str(best.get("category", "?"))[:1],
            "grade": int(best.get("grade", 0)),
        })
    for i, s in enumerate(rest):
        if i not in seen:
            items.append({"title": s.get("title", ""), "summary": s.get("summary", ""),
                          "links": [s["source"]] if _has_link(s.get("source")) else [],
                          "category": str(s.get("category", "?"))[:1], "grade": int(s.get("grade", 0))})

    count = (len(lead["stories"]) if lead else 0) + len(items)

    # No LinkedIn post today: the highest-graded item opens the issue as "Top story".
    if not lead and items:
        top = max(items, key=lambda it: it["grade"])
        items.remove(top)
        lead = {"label": "Top story", "title": top["title"], "paragraphs": [top["summary"]],
                "links": top["links"], "stories": []}
        edited["subject"] = top["title"]   # the subject names what opens the issue

    names = category_names()
    order = list(names)
    sections = []
    for key in order + sorted({it["category"] for it in items} - set(order)):
        group = sorted((it for it in items if it["category"] == key), key=lambda it: -it["grade"])
        if group:
            sections.append({"name": names.get(key, "More news"), "items": group})

    two_min = [t for t in edited.get("two_min", []) if (t.get("rest") or "").strip()][:5]
    subject = (edited.get("subject") or "").strip() or lead["title"]
    return {
        "lead": lead,
        "two_min": two_min,
        "sections": sections,
        "subject": subject[:90],
        "preheader": (edited.get("preheader") or "").strip(),
        "count": count,
    }


# ─── Rendering (table layout, inline styles: survives Gmail and Outlook) ─────

def _link(url: str) -> str:
    host = urlparse(url).netloc.removeprefix("www.").removeprefix("archive.")
    return (f'<a href="{_e(url)}" style="color:{ORANGE};text-decoration:none;font-weight:500">'
            f'{_e(host)}&nbsp;&rarr;</a>')


def _links(urls: list) -> str:
    return " &nbsp;·&nbsp; ".join(_link(u) for u in urls)


def _label(text: str) -> str:
    return (f'<div style="font-family:{FONT};font-size:11px;font-weight:600;letter-spacing:1.4px;'
            f'text-transform:uppercase;color:{ORANGE};margin:0 0 14px">{_e(text)}</div>')


def render_newsletter(issue: dict, date: datetime, total_read: int = 0) -> tuple[str, str]:
    """Return (subject, html). Brevo fills {{ unsubscribe }} and {{ mirror }}."""
    name = _name()
    date_text = f"{date:%A} {date.day} {date:%B %Y}"
    logo_url = os.environ.get("NEWSLETTER_LOGO_URL", "").strip()
    subscribe_url = os.environ.get("NEWSLETTER_SUBSCRIBE_URL", "").strip()
    p_style = f"font-family:{FONT};font-size:16px;line-height:1.65;color:{INK};margin:0 0 14px"

    picked = f"Today: {issue['count']} stories picked from {total_read}." if total_read > issue["count"] else ""
    out = [f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(name)} — {_e(date_text)}</title>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet">
<style>a:hover{{text-decoration:underline!important}} @media (max-width:620px){{.wrap{{width:100%!important}} .pad{{padding-left:22px!important;padding-right:22px!important}}}}</style>
</head>
<body style="margin:0;padding:0;background:{CARD}">
<div style="display:none;max-height:0;overflow:hidden">{_e(issue.get('preheader', ''))}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{CARD}"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" class="wrap" width="600" cellpadding="0" cellspacing="0" style="width:600px;background:#FFFFFF;border:1px solid {LINE};border-radius:9px">
<tr><td class="pad" style="padding:34px 44px 26px;border-bottom:3px solid {ORANGE}">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
    <td valign="middle">{f'<img src="{_e(logo_url)}" width="64" height="22" alt="plzfix.ai" style="display:block;border:0">' if logo_url else f'<span style="font-family:{HEAD};font-size:15px;font-weight:600;color:{ORANGE}">plzfix.ai</span>'}</td>
    <td valign="middle" align="right" style="font-family:{FONT};font-size:13px;color:{GREY}">{_e(date_text)}</td>
  </tr></table>
  <div style="font-family:{HEAD};font-size:30px;font-weight:600;letter-spacing:-0.5px;color:{INK};margin:22px 0 6px">{_e(name)}</div>
  <div style="font-family:{FONT};font-size:15px;color:{GREY};line-height:1.5">AI, digital assets and fintech, read for you every morning. {picked}</div>
</td></tr>"""]
    w = out.append

    lead = issue.get("lead")
    if lead:
        w(f'<tr><td class="pad" style="padding:34px 44px 18px">{_label(lead.get("label", "Story of the day"))}')
        w(f'<h1 style="font-family:{HEAD};font-size:25px;line-height:1.3;font-weight:600;letter-spacing:-0.3px;'
          f'color:{INK};margin:0 0 18px">{_e(lead["title"])}</h1>')
        for p in lead["paragraphs"]:
            w(f'<p style="{p_style}">{_e(p)}</p>')
        if lead["links"]:
            w(f'<p style="font-family:{FONT};font-size:14px;color:{GREY};margin:18px 0 0">Sources: {_links(lead["links"])}</p>')
        w("</td></tr>")

    if issue.get("two_min"):
        w(f'<tr><td class="pad" style="padding:18px 44px 30px"><div style="background:{TINT};border-radius:9px;padding:24px 26px">'
          f'{_label("Today in 2 min")}<table role="presentation" width="100%" cellpadding="0" cellspacing="0">')
        for t in issue["two_min"]:
            lead_words = f"<strong>{_e(t['lead'].strip())}</strong> " if (t.get("lead") or "").strip() else ""
            w(f'<tr><td valign="top" width="18" style="font-family:{FONT};font-size:15px;color:{ORANGE};padding:0 0 10px;font-weight:700">&bull;</td>'
              f'<td style="font-family:{FONT};font-size:15px;line-height:1.55;color:{INK};padding:0 0 10px">{lead_words}{_e(t["rest"].strip())}</td></tr>')
        w("</table></div></td></tr>")

    for section in issue.get("sections", []):
        w(f'<tr><td class="pad" style="padding:6px 44px 10px"><div style="border-top:1px solid {LINE};padding-top:28px">{_label(section["name"])}')
        for i, it in enumerate(section["items"]):
            gap = 12 if i == len(section["items"]) - 1 else 26
            w(f'<div style="margin:0 0 {gap}px">'
              f'<h2 style="font-family:{HEAD};font-size:19px;line-height:1.35;font-weight:600;color:{INK};margin:0 0 8px">{_e(it["title"])}</h2>'
              f'<p style="font-family:{FONT};font-size:15px;line-height:1.6;color:#3A3A3A;margin:0 0 8px">{_e(it["summary"])}</p>'
              + (f'<div style="font-family:{FONT};font-size:13px">{_links(it["links"])}</div>' if it["links"] else "")
              + "</div>")
        w("</div></td></tr>")

    subscribe = (f'<p style="font-family:{FONT};font-size:14px;line-height:1.6;color:{INK};margin:0 0 14px">Forwarded this? '
                 f'<a href="{_e(subscribe_url)}" style="color:{ORANGE};font-weight:600;text-decoration:none">Subscribe to {_e(name)}</a></p>'
                 if subscribe_url else "")
    w(f"""<tr><td class="pad" style="padding:26px 44px 34px;border-top:1px solid {LINE};background:#FAFAFA;border-radius:0 0 9px 9px">
  {subscribe}
  <p style="font-family:{FONT};font-size:12px;line-height:1.6;color:{GREY};margin:0">
    Curated by <a href="https://plzfix.ai" style="color:{GREY}">plzfix.ai</a> from the newsletters and sources we follow, with AI and human judgement.<br>
    You receive this because you subscribed to {_e(name)}. <a href="{{{{ unsubscribe }}}}" style="color:{GREY}">Unsubscribe</a> · <a href="{{{{ mirror }}}}" style="color:{GREY}">View in browser</a>
  </p>
</td></tr>
</table></td></tr></table>
</body></html>""")

    return f"{name}: {issue['subject']}", "\n".join(out)


# ─── Sending through Brevo ───────────────────────────────────────────────────

def _brevo(method: str, path: str, body: dict | None = None) -> dict:
    r = requests.request(method, BREVO_API + path, json=body, timeout=30,
                         headers={"api-key": os.environ["BREVO_API_KEY"], "accept": "application/json"})
    if r.status_code >= 300:
        raise RuntimeError(f"Brevo {method} {path} → {r.status_code}: {r.text[:300]}")
    return r.json() if r.content else {}


def send_newsletter(subject: str, body_html: str, date: datetime) -> str:
    """Create a Brevo campaign and send it (live) or test-send it (test). Returns a status line."""
    mode = os.environ.get("NEWSLETTER_MODE", "off").strip().lower()
    if mode not in ("test", "live"):
        return "off"
    for var in ("BREVO_API_KEY", "NEWSLETTER_LIST_ID"):
        if not os.environ.get(var):
            raise RuntimeError(f"{var} not set")
    test_to = [a.strip() for a in os.environ.get("NEWSLETTER_TEST_EMAIL", "").split(",") if a.strip()]
    if mode == "test" and not test_to:
        raise RuntimeError("NEWSLETTER_MODE=test needs NEWSLETTER_TEST_EMAIL")

    body = {
        "name": f"{_name()} {date:%Y-%m-%d}" + (" (test)" if mode == "test" else ""),
        "subject": subject,
        "sender": {"name": os.environ.get("NEWSLETTER_SENDER_NAME") or os.environ.get("SENDER_DISPLAY_NAME") or _name(),
                   "email": os.environ.get("NEWSLETTER_SENDER_EMAIL") or os.environ["SENDER_EMAIL"]},
        "htmlContent": body_html,
    }
    if mode == "live":
        # A test campaign gets no recipients: it can never reach the list, and Brevo
        # refuses a campaign whose list it considers empty.
        body["recipients"] = {"listIds": [int(os.environ["NEWSLETTER_LIST_ID"])]}
    campaign = _brevo("POST", "/emailCampaigns", body)
    cid = campaign["id"]
    if mode == "test":
        _brevo("POST", f"/emailCampaigns/{cid}/sendTest", {"emailTo": test_to})
        return f"test sent to {', '.join(test_to)} (campaign {cid}, not sent to the list)"
    _brevo("POST", f"/emailCampaigns/{cid}/sendNow")
    return f"sent to list {os.environ['NEWSLETTER_LIST_ID']} (campaign {cid})"


def run_newsletter(stories: list, linkedin_results: list, date: datetime, total_read: int, client) -> str:
    """Build, render and send. Never raises: the audit email must go out whatever happens here."""
    if os.environ.get("NEWSLETTER_MODE", "off").strip().lower() not in ("test", "live"):
        return "off"
    try:
        language = os.environ.get("STORY_LANGUAGE", "").strip() or "English"
        issue = build_issue(stories, linkedin_results, client, language)
        if not issue:
            return "skipped (no stories today)"
        subject, body_html = render_newsletter(issue, date, total_read)
        return send_newsletter(subject, body_html, date)
    except Exception as exc:
        log.error("Newsletter step failed: %s", exc, exc_info=True)
        return f"FAILED: {str(exc)[:200]}"
