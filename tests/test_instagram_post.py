"""Tests for the Instagram step. No network: Claude, Cloudinary and Buffer are replaced."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import claude_image
import instagram_post as ig

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1080" width="1080" height="1080">%s</svg>'


def _rejected(svg):
    try:
        claude_image.check_svg(svg)
    except ValueError:
        return True
    return False


def test_svg_check():
    claude_image.check_svg(SVG % '<circle r="5" fill="url(#g)"/>')
    with open(claude_image._REFERENCE, encoding="utf-8") as f:
        claude_image.check_svg(f.read())
    for bad in ("<script/>", "<text>a</text>", '<image href="http://x/y.png"/>', '<use href="file:///etc/passwd"/>',
                '<rect fill="url(http://x/y)"/>', "<circle"):
        assert _rejected(SVG % bad), bad


def test_draw_retries_then_keeps_first_drawing():
    answers = [ValueError("cut"), SVG % '<rect width="1080" height="1080" fill="#eee2cc"/>', ValueError("cut")]
    original = claude_image._ask

    def fake(*_):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    claude_image._ask = fake
    try:
        assert claude_image.draw({"title": "t"}, "", None)[:2] == b"\xff\xd8" and not answers
    finally:
        claude_image._ask = original


def _run(stories, response):
    sent = []
    keep = {n: getattr(ig, n) for n in ("draw", "_write_caption", "_upload_to_cloudinary", "_buffer_graphql", "_POSTED_LOG")}
    env = dict(os.environ)
    os.environ.update({k: "x" for k in ig._REQUIRED}, INSTAGRAM_ENABLED="true")
    ig._POSTED_LOG = os.path.join(tempfile.mkdtemp(), "posted.json")
    ig.draw = lambda *_: b"jpeg"
    ig._write_caption = lambda *_: 'Une "graine"\nsous la lune'
    ig._upload_to_cloudinary = lambda _: "https://example.com/i.jpg"
    ig._buffer_graphql = lambda q, _: sent.append(q) or response
    try:
        first = ig.generate_and_push_instagram(stories)
        second = ig.generate_and_push_instagram(stories)
    finally:
        for n, v in keep.items():
            setattr(ig, n, v)
        os.environ.clear()
        os.environ.update(env)
    return sent, first, second


def test_always_a_draft_and_never_the_same_story_twice():
    ok = {"data": {"createPost": {"post": {"id": "1", "status": "draft"}}}}
    stories = [{"grade": 8, "source": "a"}, {"grade": 7, "source": "b"}]
    sent, first, second = _run(stories, ok)
    assert all("saveToDraft: true" in q for q in sent) and json.dumps('Une "graine"\nsous la lune') in sent[0]
    assert first["instagram_pushed"] and first["story"]["source"] == "a" and second["story"]["source"] == "b"


def test_disabled_does_nothing():
    old = os.environ.pop("INSTAGRAM_ENABLED", None)
    try:
        assert ig.generate_and_push_instagram([{"grade": 9}]) is None
    finally:
        if old is not None:
            os.environ["INSTAGRAM_ENABLED"] = old
