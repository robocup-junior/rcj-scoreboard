"""Free names: what a new or copied row is called when the name it would take is in use."""

from itertools import count


def numbered(n: int) -> str:
    return f" ({n})"


def spaced(n: int) -> str:
    return f" {n}"


def copied(n: int) -> str:
    return " (copy)" if n == 2 else f" (copy {n - 1})"


def free_name(taken, name: str, max_length: int, suffix=numbered) -> str:
    """``name``, else the first of ``name (2)``, ``name (3)``, ... that is not in ``taken``,
    whatever its case. The name is cut, never the suffix, to fit ``max_length``. ``suffix`` gives
    the ending of the n-th try: ``numbered``, ``spaced`` (``name 2``) or ``copied`` (``name
    (copy)``, ``name (copy 2)``)."""
    taken = {t.lower() for t in taken}
    for n in count(1):
        end = "" if n == 1 else suffix(n)
        candidate = name[: max_length - len(end)].rstrip() + end
        if candidate.lower() not in taken:
            return candidate


def free_name_in(rows, name: str, suffix=numbered) -> str:
    """:func:`free_name` for a new row beside ``rows`` (a queryset of a model with a ``name``)."""
    max_length = rows.model._meta.get_field("name").max_length
    return free_name(rows.values_list("name", flat=True), name, max_length, suffix)
