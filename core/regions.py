"""The RoboCupJunior regions, defined in code only (issue #222).

This list is the source of truth and there is no Region table: ``Tournament.region`` and
``RegionAdmin.region`` store a slug from it. Adding a region means editing this list and
shipping a release; slugs must stay stable, since they are what the database stores.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Region:
    slug: str
    name: str
    country_codes: tuple[str, ...] = ()


# "Global" is for international events such as the RoboCup world championship.
RCJ_REGIONS = (
    Region("global", "Global"),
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


def region_choices():
    # A callable, so model fields reference it and editing the list needs no migration.
    return [(region.slug, region.name) for region in RCJ_REGIONS]
