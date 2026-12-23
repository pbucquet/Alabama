"""Tests for the public newsletter. No network: Claude and Brevo are replaced."""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["STORY_CATEGORIES"] = "1:AI & Emerging Tech|2:Blockchain|3:Agentic AI|4:Consulting, AI Transformation, Digital Assets Transformation"

import newsletter as nl

POST = """OpenAI now releases AI in three tiers, and the tier depends on the risk.

Tier one is everyone. GPT-Live-1.2 hears, speaks and sees.

The pattern is simple: the more a model can do, the narrower its first audience.

👉 https://archive.superhuman.ai/2133960979360985268
👉 https://openai.com/index/voyager

#AI #OpenAI #FinancialServices"""

LEAD_STORY = {"category": "1A", "grade": 8, "title": "Voyager", "summary": "s", "source": "https://openai.com/index/voyager"}
STORIES = [
    LEAD_STORY,
    {"category": "1A", "grade": 9, "title": "Opus 5.6 launch", "summary": "a", "source": ""},
    {"category": "1A", "grade": 7, "title": "Opus 5.6 3D skills", "summary": "b", "source": "https://techcrunch.com/x"},
    {"category": "3B", "grade": 8, "title": "Self-preservation <agents>", "summary": "c", "source": "https://techcrunch.com/y"},
    {"category": "2B", "grade": 7, "title": "Block settlement", "summary": "d", "source": "https://fintechfutures.com/z"},
]
LINKEDIN = [{"linkedin_post": POST, "selected_stories": [LEAD_STORY]}]


class _Resp:
    def __init__(self, text):
        self.content = [type("B", (), {"type": "text", "text": text})()]


class _Client:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer, error, []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return _Resp(json.dumps(self.answer))


def test_story_of_the_day_reads_the_linkedin_post():
    lead = nl.story_of_the_day(LINKEDIN)
    assert lead["title"].startswith("OpenAI now releases AI in three tiers")
    assert len(lead["paragraphs"]) == 2
    assert lead["links"] == ["https://archive.superhuman.ai/2133960979360985268", "https://openai.com/index/voyager"]
    assert not any("#" in p or "👉" in p for p in lead["paragraphs"])
    assert nl.story_of_the_day([]) is None


def test_merges_and_keeps_every_story_once_with_real_links_only():
    # Stories after removing the lead: [0] Opus launch, [1] Opus 3D, [2] agents, [3] Block.
    client = _Client({
        "subject": "OpenAI ships AI in tiers", "preheader": "Also: Opus 5.6",
        "two_min": [{"lead": "Anthropic", "rest": "launches Opus 5.6."}],
        "items": [{"ids": [0, 1], "title": "Anthropic launches Opus 5.6", "summary": "merged"},
                  {"ids": [2, 2, 99], "title": "Agents", "summary": "c2"}],   # forgets [3], bad ids
    })
    issue = nl.build_issue(STORIES, LINKEDIN, client)
    names = [s["name"] for s in issue["sections"]]
    assert names == ["AI & Emerging Tech", "Blockchain", "Agentic AI"]   # category order, empty hidden
    items = [it for s in issue["sections"] for it in s["items"]]
    assert [it["title"] for it in items] == ["Anthropic launches Opus 5.6", "Block settlement", "Agents"]
    assert items[0]["links"] == ["https://techcrunch.com/x"]                # only links the stories had
    assert all("voyager" not in json.dumps(it) for it in items)             # lead story not repeated
    assert issue["count"] == 4 and issue["subject"] == "OpenAI ships AI in tiers"
    assert "Voyager" not in client.calls[0]["messages"][0]["content"].split("STORIES:")[1]


def test_claude_failure_falls_back_to_the_stories():
    issue = nl.build_issue(STORIES, LINKEDIN, _Client(error=RuntimeError("down")))
    assert sum(len(s["items"]) for s in issue["sections"]) == 4
    assert issue["two_min"][0]["rest"] == "Opus 5.6 launch"
    assert nl.build_issue([], [], None) is None


def test_no_linkedin_post_promotes_the_top_story():
    issue = nl.build_issue(STORIES, [], None)
    assert issue["lead"]["label"] == "Top story" and issue["lead"]["title"] == "Opus 5.6 launch"   # grade 9
    items = [it["title"] for s in issue["sections"] for it in s["items"]]
    assert "Opus 5.6 launch" not in items and len(items) == 4 and issue["count"] == 5
    _, body = nl.render_newsletter(issue, datetime(2026, 12, 21))
    assert "Top story" in body and "Story of the day" not in body
    edited = nl.build_issue(STORIES, [], _Client(json.dumps({                   # Claude's subject is not kept
        "subject": "Something else", "preheader": "", "two_min": [], "items": []})))
    assert edited["subject"] == edited["lead"]["title"] == "Opus 5.6 launch"
    one = nl.build_issue(STORIES[1:2], [], None)                                # a single story still renders
    assert one["lead"]["title"] == "Opus 5.6 launch" and one["sections"] == []
    nl.render_newsletter(one, datetime(2026, 12, 21))


def test_render_has_no_codes_or_grades_and_escapes():
    os.environ["NEWSLETTER_CATEGORY_NAMES"] = "4:Consulting & AI Transformation"
    issue = nl.build_issue(STORIES, LINKEDIN, None)
    subject, body = nl.render_newsletter(issue, datetime(2026, 12, 22), total_read=46)
    assert subject.startswith("The Daily Fix: ")
    assert "{{ unsubscribe }}" in body and "{{ mirror }}" in body
    assert "Grade" not in body and "/10" not in body and "[1A]" not in body and "3B" not in body
    assert "&lt;agents&gt;" in body and "<agents>" not in body
    assert "Tuesday 22 December 2026" in body and "picked from 46" in body
    assert nl.category_names()["4"] == "Consulting & AI Transformation"
    del os.environ["NEWSLETTER_CATEGORY_NAMES"]


def test_modes(monkeypatch=None):
    calls = []
    nl._brevo = lambda method, path, body=None: calls.append((method, path, body)) or {"id": 7}
    os.environ.pop("NEWSLETTER_MODE", None)
    assert nl.send_newsletter("s", "<p>", datetime(2026, 12, 22)) == "off" and not calls
    assert nl.run_newsletter(STORIES, LINKEDIN, datetime(2026, 12, 22), 46, None) == "off"

    os.environ.update(NEWSLETTER_MODE="test", BREVO_API_KEY="k", NEWSLETTER_LIST_ID="46",
                      NEWSLETTER_TEST_EMAIL="me@example.com", SENDER_EMAIL="sophie@plzfix.ai")
    status = nl.run_newsletter(STORIES, LINKEDIN, datetime(2026, 12, 22), 46, None)
    assert status.startswith("test sent to me@example.com"), status
    assert [c[1] for c in calls] == ["/emailCampaigns", "/emailCampaigns/7/sendTest"]   # never sendNow
    assert "recipients" not in calls[0][2]                                                # a test can't reach the list

    calls.clear()
    os.environ["NEWSLETTER_MODE"] = "live"
    assert nl.run_newsletter(STORIES, LINKEDIN, datetime(2026, 12, 22), 46, None).startswith("sent to list 46")
    assert calls[0][2]["recipients"] == {"listIds": [46]} and calls[1][1] == "/emailCampaigns/7/sendNow"

    def boom(*a, **k):
        raise RuntimeError("Brevo down")
    nl._brevo = boom
    assert nl.run_newsletter(STORIES, LINKEDIN, datetime(2026, 12, 22), 46, None).startswith("FAILED")
    for v in ("NEWSLETTER_MODE", "BREVO_API_KEY", "NEWSLETTER_LIST_ID", "NEWSLETTER_TEST_EMAIL"):
        os.environ.pop(v)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
