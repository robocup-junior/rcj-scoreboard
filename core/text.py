"""Counts and lists of names in the sentences the app shows."""


def counted(n: int, singular: str, plural: str = "") -> str:
    """ "1 match", "3 matches"; ``plural`` defaults to ``singular`` with an "s"."""
    return f"{n} {singular if n == 1 else plural or singular + 's'}"


def listed(names: list[str], limit: int) -> str:
    """ "A, B and 3 more": the first ``limit`` names, then how many are left."""
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more
