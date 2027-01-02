"""Resolve a free-text CatiGoal ``affiliation`` to an ISO-3166 alpha-2 code (or None).

Each ``-``-separated segment is tried as an exact country name, then a
longest-match substring scan runs over the whole string.
"""

import functools
import re

from django.utils import translation
from django_countries import Countries

_ALIASES_BY_CODE = {
    "KR": ("republic of korea", "korea", "south korea"),  # not translated
    "TW": ("chinese taipei", "taiwan"),
    "IR": ("iran",),
    "RU": ("russia",),
    "GB": ("uk", "united kingdom"),
    "US": ("usa", "united states", "united states of america"),  # not translated
    "AE": ("uae", "united arab emirates"),  # not translated
    "BR": ("brasil",),
    "MO": ("macau", "macao"),
    "HK": ("hong kong",),
    "VN": ("vietnam",),
    "CZ": ("czech republic", "czechia"),
}
ALIAS = {name: code for code, names in _ALIASES_BY_CODE.items() for name in names}

_SEP = re.compile(r"\s*-\s*")


@functools.lru_cache(maxsize=1)
def _name_map():
    with translation.override("en"):  # the feed is in English, and the map is kept
        return {**{str(name).casefold(): code for code, name in Countries()}, **ALIAS}


@functools.lru_cache(maxsize=1)
def _scan_pairs():
    """Longest name first; names under 4 chars ('uk', 'usa') only match as whole segments."""
    return sorted(
        ((n, c) for n, c in _name_map().items() if len(n) >= 4), key=lambda kv: -len(kv[0])
    )


def resolve_country(affiliation):
    if not affiliation or not affiliation.strip():
        return None
    names = _name_map()
    for seg in _SEP.split(affiliation):
        code = names.get(seg.strip().casefold())
        if code:
            return code
    hay = re.sub(r"\s+", " ", affiliation).casefold()
    for name, code in _scan_pairs():
        if name in hay:
            return code
    return None
