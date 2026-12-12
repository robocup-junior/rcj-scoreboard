"""Small helpers shared by the league adapters."""


def map_count(value) -> int:
    """Any value as a count of at least 0; junk is 0."""
    try:
        return max(int(value or 0), 0)
    except TypeError, ValueError, OverflowError:
        return 0
