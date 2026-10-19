"""The RoboCupJunior regions, defined in code (issue #222).

This list is the source of truth: ``sync_regions`` runs after every ``migrate``, so a
deploy brings the Region table in line with it. Adding a region means editing this list
and shipping a release; the Django admin shows regions read-only.
"""

from django.db import transaction

# (name, slug, country codes); slugs are fixed so they stay stable across renames.
# "Global" is for international events such as the RoboCup world championship.
RCJ_REGIONS = [
    ("Global", "global", []),
    ("Argentina", "argentina", ["AR"]),
    ("Australia", "australia", ["AU"]),
    ("Austria", "austria", ["AT"]),
    ("Brazil", "brazil", ["BR"]),
    ("Canada", "canada", ["CA"]),
    ("China", "china", ["CN"]),
    ("Croatia", "croatia", ["HR"]),
    ("Egypt", "egypt", ["EG"]),
    ("France", "france", ["FR"]),
    ("Germany", "germany", ["DE"]),
    ("Hungary", "hungary", ["HU"]),
    ("India", "india", ["IN"]),
    ("Indonesia", "indonesia", ["ID"]),
    ("Israel", "israel", ["IL"]),
    ("Italy", "italy", ["IT"]),
    ("Japan", "japan", ["JP"]),
    ("Kazakhstan", "kazakhstan", ["KZ"]),
    ("Malaysia", "malaysia", ["MY"]),
    ("Mexico", "mexico", ["MX"]),
    ("Netherlands", "netherlands", ["NL"]),
    ("New Zealand", "new-zealand", ["NZ"]),
    ("Panama", "panama", ["PA"]),
    ("Portugal", "portugal", ["PT"]),
    ("Republic of Korea", "republic-of-korea", ["KR"]),
    ("Russian Federation", "russian-federation", ["RU"]),
    ("Singapore", "singapore", ["SG"]),
    ("Slovakia", "slovakia", ["SK"]),
    ("Slovenia", "slovenia", ["SI"]),
    ("Sweden", "sweden", ["SE"]),
    ("Taiwan", "taiwan", ["TW"]),
    ("Thailand", "thailand", ["TH"]),
    ("Türkiye", "turkiye", ["TR"]),
    ("United Arab Emirates", "united-arab-emirates", ["AE"]),
    ("Uruguay", "uruguay", ["UY"]),
    ("USA", "usa", ["US"]),
]


@transaction.atomic
def sync_regions():
    """Create or update every listed region; delete unlisted ones nothing points at.

    An unlisted region that still has tournaments or region admins is kept, since
    deleting it would cascade into (or be blocked by) those rows.
    """
    from core.models import Region

    slugs = [slug for _, slug, _ in RCJ_REGIONS]
    Region.objects.exclude(slug__in=slugs).filter(
        tournaments__isnull=True, admins__isnull=True
    ).delete()
    for name, slug, country_codes in RCJ_REGIONS:
        Region.objects.update_or_create(
            slug=slug, defaults={"name": name, "country_codes": country_codes}
        )


def sync_regions_after_migrate(sender, **kwargs):
    sync_regions()
