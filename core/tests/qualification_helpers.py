"""Helpers shared by the qualification tests."""


def level_rows(*rows):
    """POST data of the Levels rows, each ``(stored level, name, order)``, stored ones first.
    An empty stored level is a new row; one starting with "-" has Remove ticked."""
    data = {
        "level-TOTAL_FORMS": len(rows),
        "level-INITIAL_FORMS": sum(bool(key) for key, _, _ in rows),
        "level-MIN_NUM_FORMS": 0,
        "level-MAX_NUM_FORMS": 1000,
    }
    for index, (key, name, order) in enumerate(rows):
        if key.startswith("-"):
            key = key[1:]
            data[f"level-{index}-DELETE"] = "on"
        data |= {f"level-{index}-key": key, f"level-{index}-name": name}
        data[f"level-{index}-ORDER"] = order
    return data
