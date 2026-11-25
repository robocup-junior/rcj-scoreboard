"""Communication-module helpers: MAC normalisation, and the registry's saved-filter list key."""

import re

_MAC_SEPARATOR_RE = re.compile(r"[:\-.\s]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"

# core.web.saved_filters list key of the module registry's filter bar (one filter, soccer's).
MODULES_LIST = "inspection_modules"


def normalize_mac(raw: str) -> str:
    """``AA:BB:..`` for 12 hex digits with common separators; else stripped/upper for the validator.

    Hex is never harvested out of surrounding junk.
    """
    stripped = raw.strip().upper()
    candidate = _MAC_SEPARATOR_RE.sub("", stripped)
    if re.fullmatch(r"[0-9A-F]{12}", candidate):
        return ":".join(candidate[i : i + 2] for i in range(0, 12, 2))
    return stripped
