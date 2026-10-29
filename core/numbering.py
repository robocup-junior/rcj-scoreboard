"""Natural ordering of names that carry a number ("Table 2" before "Table 10")."""

import re


def natural_name_key(value):
    """Sort key for a name, or for any object with a ``name``: digit runs compare as numbers."""
    name = value.name if hasattr(value, "name") else value
    return tuple(
        (1, int(part)) if part.isdigit() else (0, part.casefold())
        for part in re.split(r"(\d+)", name)
    )
