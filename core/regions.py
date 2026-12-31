"""The RoboCupJunior regions, defined in code only (issue #222).

This list is the source of truth and there is no Region table: ``Tournament.region`` and
``RegionAdmin.region`` store a slug from it. Adding a region means editing this list and
shipping a release; slugs must stay stable, since they are what the database stores.
"""

import functools
import zoneinfo
from collections import defaultdict
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class Region:
    slug: str
    name: str
    country_codes: tuple[str, ...] = ()


# "Global" is for international events such as the RoboCup world championship.
GLOBAL = "global"
RCJ_REGIONS = (
    Region(GLOBAL, "Global"),
    Region("argentina", "Argentina", ("AR",)),
    Region("australia", "Australia", ("AU",)),
    Region("austria", "Austria", ("AT",)),
    Region("brazil", "Brazil", ("BR",)),
    Region("canada", "Canada", ("CA",)),
    Region("china", "China", ("CN",)),
    Region("croatia", "Croatia", ("HR",)),
    Region("egypt", "Egypt", ("EG",)),
    Region("france", "France", ("FR",)),
    Region("germany", "Germany", ("DE",)),
    Region("hungary", "Hungary", ("HU",)),
    Region("india", "India", ("IN",)),
    Region("indonesia", "Indonesia", ("ID",)),
    Region("israel", "Israel", ("IL",)),
    Region("italy", "Italy", ("IT",)),
    Region("japan", "Japan", ("JP",)),
    Region("kazakhstan", "Kazakhstan", ("KZ",)),
    Region("malaysia", "Malaysia", ("MY",)),
    Region("mexico", "Mexico", ("MX",)),
    Region("netherlands", "Netherlands", ("NL",)),
    Region("new-zealand", "New Zealand", ("NZ",)),
    Region("panama", "Panama", ("PA",)),
    Region("portugal", "Portugal", ("PT",)),
    Region("republic-of-korea", "Republic of Korea", ("KR",)),
    Region("russian-federation", "Russian Federation", ("RU",)),
    Region("singapore", "Singapore", ("SG",)),
    Region("slovakia", "Slovakia", ("SK",)),
    Region("slovenia", "Slovenia", ("SI",)),
    Region("sweden", "Sweden", ("SE",)),
    Region("taiwan", "Taiwan", ("TW",)),
    Region("thailand", "Thailand", ("TH",)),
    Region("turkiye", "Türkiye", ("TR",)),
    Region("united-arab-emirates", "United Arab Emirates", ("AE",)),
    Region("uruguay", "Uruguay", ("UY",)),
    Region("usa", "USA", ("US",)),
)

REGIONS = {region.slug: region for region in RCJ_REGIONS}

_REGION_OF_COUNTRY = {code: region.slug for region in RCJ_REGIONS for code in region.country_codes}


def region_for_country(code) -> str | None:
    """The slug of the RCJ region whose country list holds ISO-2 ``code``, or None."""
    return _REGION_OF_COUNTRY.get((code or "").strip().upper())


def region_choices():
    # A callable, so model fields reference it and editing the list needs no migration.
    return [(region.slug, region.name) for region in RCJ_REGIONS]


#: What a person picks whose country is in none of the regions, stored as Global.
OWN_NOT_LISTED = _("My country is not listed")
#: What staff read for a person whose home region is Global (:func:`home_region_choices`).
NOT_LISTED = "Country not listed"


def home_region_choices(choices, *, not_listed=OWN_NOT_LISTED):
    """``choices`` of a region field for the region a person belongs to. Global, the region of
    international tournaments, stands for a country in none of the regions: it comes last, worded
    ``not_listed``. The blank choice stays."""
    return [*regions_with_countries(choices), (GLOBAL, not_listed)]


def regions_with_countries(choices):
    """``choices`` of a region field without Global: nobody decides for "not listed"."""
    return [(slug, name) for slug, name in choices if slug != GLOBAL]


def timezone_regions(slugs):
    """``{IANA zone: [region slug, ...]}`` for the zones in the countries of ``slugs``.

    For the region picker's "Suggested for your time zone" group (js/tournament_create.js).
    A zone matches only the regions of its own country, in ``slugs`` order; regions without
    countries (Global) never match.
    """
    by_country = defaultdict(list)
    for slug in slugs:
        for code in REGIONS[slug].country_codes:
            by_country[code].append(slug)
    return {
        zone: by_country[code] for zone, code in _zone_countries().items() if code in by_country
    }


@functools.cache
def _zone_countries():
    """``{zone: country code}`` from the tz database's ``zone.tab`` and its links."""
    countries = {}
    for line in _tz_file("zone.tab").splitlines():
        if line and not line.startswith("#"):
            code, _coordinates, zone, *_ = line.split("\t")
            countries[zone] = code
    # Old names that browsers still report, such as Asia/Calcutta for Asia/Kolkata.
    for link, target in _zone_links().items():
        if target in countries:
            countries.setdefault(link, countries[target])
    return countries


@functools.cache
def _zone_links():
    """``{old name: canonical name}`` from the ``L`` lines of ``tzdata.zi`` (tzdata's ``backward``)."""
    links = {}
    for line in _tz_file("tzdata.zi").splitlines():
        if line.startswith("L "):
            _, target, link = line.split()
            links[link] = target
    return links


def canonical_timezone(name):
    """The canonical IANA name for a legacy ``name`` (Asia/Calcutta -> Asia/Kolkata).

    Debian/Ubuntu ship the legacy names only in tzdata-legacy, which the production image
    lacks, while browsers still report them. Unknown names come back unchanged.
    """
    seen = set()
    while name in _zone_links() and name not in seen:
        seen.add(name)
        name = _zone_links()[name]
    return name


def timezone_aliases(canonical_names):
    """``{legacy name: canonical}`` for the aliases of ``canonical_names``, for the browser."""
    names = set(canonical_names)
    return {
        link: canonical
        for link in _zone_links()
        if link not in names and (canonical := canonical_timezone(link)) in names
    }


def _tz_file(name):
    """A tz database file from where ``zoneinfo`` looks: the system, then the tzdata package."""
    for directory in zoneinfo.TZPATH:
        path = Path(directory, name)
        if path.is_file():
            return path.read_text(encoding="utf-8")
    try:
        return resources.files("tzdata.zoneinfo").joinpath(name).read_text(encoding="utf-8")
    except ModuleNotFoundError, FileNotFoundError:
        return ""
