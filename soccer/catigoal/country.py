"""Resolve a free-text CatiGoal ``affiliation`` to an ISO-3166 alpha-2 code.

Each ``-``-separated segment is tried as an exact country name (django_countries
plus an RCJ alias map), then a longest-match substring scan runs over the whole
string. Returns None when no country is present; the caller applies a default.
"""

import functools
import re

from django_countries import Countries

ALIAS = {
    "republic of korea": "KR",
    "korea": "KR",
    "south korea": "KR",
    "chinese taipei": "TW",
    "taiwan": "TW",
    "iran": "IR",
    "russia": "RU",
    "uk": "GB",
    "united kingdom": "GB",
    "usa": "US",
    "united states": "US",
    "united states of america": "US",
    "uae": "AE",
    "united arab emirates": "AE",
    "brasil": "BR",
    "macau": "MO",
    "macao": "MO",
    "hong kong": "HK",
    "vietnam": "VN",
    "czech republic": "CZ",
    "czechia": "CZ",
}

_SEP = re.compile(r"\s*-\s*")


@functools.lru_cache(maxsize=1)
def _name_map():
    m = {str(name).casefold(): code for code, name in Countries()}
    m.update(ALIAS)
    return m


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
