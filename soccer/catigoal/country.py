"""Resolve a free-text CatiGoal ``affiliation`` to an ISO-3166 alpha-2 code.

Strategy (validated empirically, 0 misclassifications over the three real
tournaments): try each ``-``-separated segment as an exact country name
(via django_countries' names + an RCJ alias map), then fall back to a
longest-match substring scan over the whole string. No pycountry dependency
(its fuzzy search returns KP for "Republic of Korea"; the alias map blocks
that). Returns None when no country is present (empty / composite-team /
non-country strings) — the caller applies a host default + review flag.
"""

import functools
import re

from django_countries import Countries

# Lowercased name -> ISO-2. Verified against the django_countries code set.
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
    """Casefolded country name -> ISO-2, from django_countries + the aliases."""
    m = {str(name).casefold(): code for code, name in Countries()}
    m.update(ALIAS)  # aliases win where they overlap
    return m


@functools.lru_cache(maxsize=1)
def _scan_pairs():
    """(name, code) pairs, longest name first, for substring scanning.
    Names shorter than 4 chars are excluded so 'uk'/'usa'/'uae' only match as
    whole segments, never as substrings inside an unrelated word."""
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
