"""Optional fixed language for story titles and summaries (STORY_LANGUAGE)."""


def language_rule(language: str) -> str:
    """Text added to the grading instructions; empty when no language is set."""
    language = (language or "").strip()
    if not language:
        return ""
    return (
        f"\n\nLANGUAGE: write the title and summary of EVERY story in {language}, "
        f"whatever the language of the source. Keep company names, product names and "
        f"figures exact. This does not affect the grade."
    )
