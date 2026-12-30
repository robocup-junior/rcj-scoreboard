"""What someone typed into a field that is read without a form."""


def plain_text(text: str | None, limit: int) -> str:
    """``text`` as it is kept: no NUL characters, which the database refuses, no space around it
    and at most ``limit`` characters."""
    return (text or "").replace("\x00", "").strip()[:limit]
