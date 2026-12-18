"""Tests for the optional story language rule. No network."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from story_language import language_rule


def test_unset_changes_nothing():
    assert language_rule("") == "" and language_rule("  ") == ""


def test_names_the_language():
    assert "EVERY story in French" in language_rule(" French ")
