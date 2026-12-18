import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tweet_writer import fit_tweet, mark_owned, write_tweet, write_tweets

URL = "https://example.com/" + "x" * 200


class Claude:
    def __init__(self, *answers):
        self.answers, self.calls, self.messages = list(answers), [], self

    def create(self, **kw):
        self.calls.append(kw)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return NS(content=[NS(type="thinking"), NS(type="text", text=answer)], stop_reason="end_turn")


def gpt(answer):
    reply = NS(choices=[NS(message=NS(content=answer))])
    return NS(chat=NS(completions=NS(create=lambda **kw: reply)))


def test_code_adds_the_link_once():
    assert write_tweet({"source": URL}, None, Claude(f'"News. {URL}"')) == f"News. {URL}"


def test_no_link_and_placeholder_links():
    for source in ("", None, "No URL", "N/A"):
        assert write_tweet({"source": source}, None, Claude("News.")) == "News."


def test_retries_then_shortens_to_the_limit():
    client = Claude("word " * 40)
    tweet = write_tweet({"source": URL}, None, client)
    text = tweet.removesuffix(" " + URL)
    assert len(client.calls) == 5
    assert len(text) + 24 <= 140 and text.endswith("word…")


def test_retry_succeeds():
    assert write_tweet({"source": URL}, None, Claude("w" * 117, "Short.")) == f"Short. {URL}"


def test_falls_back_to_gpt():
    assert write_tweet({}, gpt("From GPT."), Claude(RuntimeError("down"))) == "From GPT."
    assert write_tweet({}, gpt("From GPT.")) == "From GPT."


def test_top_two_by_grade():
    stories = [{"grade": g, "summary": f"s{g}"} for g in (6, 9, 8)]
    client = Claude("T")
    assert write_tweets(stories, None, client) == ["T", "T"]
    assert ["s9" in client.calls[0]["messages"][0]["content"],
            "s8" in client.calls[1]["messages"][0]["content"]] == [True, True]


def test_ownership_comes_from_inputs():
    items = [
        {"from": "BCG X", "thread_id": "t1"},
        {"from": "My blog", "thread_id": "web:https://me.com/a?x=1", "is_owned_source": True},
    ]
    stories = [
        {"from_newsletter": "BCG X", "source": "", "is_owned_source": True},
        {"from_newsletter": "My blog", "source": ""},
        {"from_newsletter": "Blog", "source": "https://me.com/a"},
    ]
    mark_owned(stories, items)
    assert [s["is_owned_source"] for s in stories] == [False, True, True]


def test_companion_tweet_keeps_its_link():
    assert fit_tweet(f"Short. {URL}") == f"Short. {URL}"
    long = fit_tweet("word " * 40 + URL)
    assert long.endswith(f"word… {URL}") and len(long) - len(URL) + 23 <= 140
    assert fit_tweet("No link.") == "No link."
