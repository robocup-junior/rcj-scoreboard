"""Domain helpers for soccer robot inspection."""

import re

_MAC_HEX_RE = re.compile(r"[0-9A-Fa-f]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"


def normalize_mac(raw: str) -> str:
    """Normalise a MAC to uppercase colon-separated form.

    Accepts colon/dash/dot/space/no separators. If the input does not
    contain exactly 12 hex digits, returns the stripped uppercase string
    unchanged; ``Module.save()`` then runs the field's MAC validator,
    which rejects it.
    """
    hex_only = "".join(_MAC_HEX_RE.findall(raw)).upper()
    if len(hex_only) == 12:
        return ":".join(hex_only[i : i + 2] for i in range(0, 12, 2))
    return raw.strip().upper()
