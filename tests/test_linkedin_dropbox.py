import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import linkedin_dropbox as ld

RESULT = {
    "selected_stories": [
        {"subject": "METR control assessment", "source": "https://metr.org/a", "grade": 9, "category": "3B"},
        {"subject": "Opus restrictions", "source": "https://example.fr/b", "grade": 8, "category": "3B"},
        {"subject": "Same link again", "source": "https://metr.org/a", "grade": 9, "category": "3B"},
        {"subject": "No link", "source": "not available", "grade": 9, "category": "3B"},
    ],
    "sub_category": "3B",
    "title": "Anthropic's control problem",
    "linkedin_post": "Line one.\n\nLine two #AI\n",
}


def _upload(store):
    return lambda path, data, overwrite: store.update({path: (data.decode(), overwrite)})


def test_story_note_layout():
    note = ld.build_note(RESULT)
    lines = note.splitlines()
    assert lines[:3] == ["# Story: Anthropic's control problem", "status: story", "## Why this story"]
    assert "Sub-category 3B" in lines[3] and "graded 8 to 9" in lines[3]
    i = lines.index("## Sources")
    assert lines[i + 1:i + 3] == ["- METR control assessment: https://metr.org/a",
                                  "- Opus restrictions: https://example.fr/b"]
    assert lines[i + 3] == "## Draft post"
    assert note.endswith("## Draft post\nLine one.\n\nLine two #AI\n")


def test_no_story_note():
    assert ld.build_note(None) == "status: no story\n"
    assert ld.build_note({"linkedin_post": "  "}) == "status: no story\n"


def test_save_paths_modes_and_failures():
    store, day = {}, datetime(2026, 12, 28, 23, 30)
    os.environ.pop("LINKEDIN_DROPBOX_ENABLED", None)
    assert ld.save_linkedin_note([RESULT], day, _upload(store)) == "off" and store == {}
    os.environ["LINKEDIN_DROPBOX_ENABLED"] = "true"
    assert ld.save_linkedin_note([], day, _upload(store)) == "saved /LinkedIn/2026-12-28.md"
    assert store["/LinkedIn/2026-12-28.md"] == ("status: no story\n", True)

    def boom(*a, **k):
        raise RuntimeError("409 conflict")
    assert ld.save_linkedin_note([RESULT], day, boom).startswith("FAILED: 409 conflict")
    os.environ.pop("LINKEDIN_DROPBOX_ENABLED")


def _e(name, tag="file", folder="/LinkedIn"):
    return {".tag": tag, "name": name, "path_display": f"{folder}/{name}"}


ENTRIES = [
    _e("2026-12-20.md"), _e("2026-12-21.md"), _e("2026-12-27.md"), _e("2025-01-01.md"),
    _e("2026-12-01.md", tag="folder"),              # a subfolder with a date name
    _e("2026-12-01.txt"), _e("notes 2026-12-01.md"), _e("2026-12-01.md.bak"), _e("2026-13-40.md"),
    _e("2026-12-01.md", folder="/LinkedIn/archive"),  # not directly in /LinkedIn
    _e("2026-12-01.md", folder="/Granola"),
]


def test_only_old_day_files_by_name_date():
    from datetime import date
    # 28 Dec: 21 Dec is exactly 7 days old (kept); 20 Dec is 8 days old (deleted)
    assert ld.old_day_files(ENTRIES, date(2026, 12, 28)) == ["/LinkedIn/2025-01-01.md", "/LinkedIn/2026-12-20.md"]


def test_cleanup_dry_run_and_failures():
    os.environ["LINKEDIN_DROPBOX_ENABLED"] = "true"
    day, calls = datetime(2026, 12, 28, 6), []
    dry = ld.clean_old_notes(day, dry_run=True, lister=lambda: ENTRIES, deleter=calls.append)
    assert dry.startswith("dry run, would delete 2") and calls == []

    def flaky(path):
        if "2025" in path:
            raise RuntimeError("409")
        calls.append(path)
    done = ld.clean_old_notes(day, lister=lambda: ENTRIES, deleter=flaky)
    assert calls == ["/LinkedIn/2026-12-20.md"] and "FAILED 1: /LinkedIn/2025-01-01.md" in done

    def no_list():
        raise RuntimeError("401")
    assert ld.clean_old_notes(day, lister=no_list).startswith("FAILED: listing")
    os.environ.pop("LINKEDIN_DROPBOX_ENABLED")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
