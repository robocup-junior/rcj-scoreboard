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

from django.utils.translation import gettext_lazy, gettext_noop


@dataclass(frozen=True)
class Region:
    slug: str
    name: str
    country_codes: tuple[str, ...] = ()


# "Global" is for international events such as the RoboCup world championship.
RCJ_REGIONS = (
    Region("global", gettext_noop("Global")),
    Region("argentina", gettext_noop("Argentina"), ("AR",)),
    Region("australia", gettext_noop("Australia"), ("AU",)),
    Region("austria", gettext_noop("Austria"), ("AT",)),
    Region("brazil", gettext_noop("Brazil"), ("BR",)),
    Region("canada", gettext_noop("Canada"), ("CA",)),
    Region("china", gettext_noop("China"), ("CN",)),
    Region("croatia", gettext_noop("Croatia"), ("HR",)),
    Region("egypt", gettext_noop("Egypt"), ("EG",)),
    Region("france", gettext_noop("France"), ("FR",)),
    Region("germany", gettext_noop("Germany"), ("DE",)),
    Region("hungary", gettext_noop("Hungary"), ("HU",)),
    Region("india", gettext_noop("India"), ("IN",)),
    Region("indonesia", gettext_noop("Indonesia"), ("ID",)),
    Region("israel", gettext_noop("Israel"), ("IL",)),
    Region("italy", gettext_noop("Italy"), ("IT",)),
    Region("japan", gettext_noop("Japan"), ("JP",)),
    Region("kazakhstan", gettext_noop("Kazakhstan"), ("KZ",)),
    Region("malaysia", gettext_noop("Malaysia"), ("MY",)),
    Region("mexico", gettext_noop("Mexico"), ("MX",)),
    Region("netherlands", gettext_noop("Netherlands"), ("NL",)),
    Region("new-zealand", gettext_noop("New Zealand"), ("NZ",)),
    Region("panama", gettext_noop("Panama"), ("PA",)),
    Region("portugal", gettext_noop("Portugal"), ("PT",)),
    Region("republic-of-korea", gettext_noop("Republic of Korea"), ("KR",)),
    Region("russian-federation", gettext_noop("Russian Federation"), ("RU",)),
    Region("singapore", gettext_noop("Singapore"), ("SG",)),
    Region("slovakia", gettext_noop("Slovakia"), ("SK",)),
    Region("slovenia", gettext_noop("Slovenia"), ("SI",)),
    Region("sweden", gettext_noop("Sweden"), ("SE",)),
    Region("taiwan", gettext_noop("Taiwan"), ("TW",)),
    Region("thailand", gettext_noop("Thailand"), ("TH",)),
    Region("turkiye", gettext_noop("Türkiye"), ("TR",)),
    Region("united-arab-emirates", gettext_noop("United Arab Emirates"), ("AE",)),
    Region("uruguay", gettext_noop("Uruguay"), ("UY",)),
    Region("usa", gettext_noop("USA"), ("US",)),
)

REGIONS = {region.slug: region for region in RCJ_REGIONS}

_REGION_OF_COUNTRY = {code: region.slug for region in RCJ_REGIONS for code in region.country_codes}


def region_for_country(code) -> str | None:
    """The slug of the RCJ region whose country list holds ISO-2 ``code``, or None."""
    return _REGION_OF_COUNTRY.get((code or "").strip().upper())


def region_choices():
    """``(slug, name in the reader's language)``. ``Region.name`` itself stays English."""
    # A callable, so model fields reference it and editing the list needs no migration.
    return [(region.slug, gettext_lazy(region.name)) for region in RCJ_REGIONS]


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
