"""The RoboCupJunior regions, defined in code (issue #222).

This list is the source of truth: ``sync_regions`` runs after every ``migrate``, so a
deploy brings the Region table in line with it. Adding a region means editing this list
and shipping a release; the Django admin shows regions read-only.
"""

from django.apps import apps as global_apps
from django.db import DEFAULT_DB_ALIAS, router, transaction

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


def sync_regions(apps=None, using=DEFAULT_DB_ALIAS):
    """Create or update every listed region; delete unlisted ones nothing points at.

    A listed region is matched by slug, then by name, so a row that already holds the
    name is adopted rather than colliding with it. An unlisted region that still has
    tournaments or region admins is kept, since PROTECT blocks deleting it; if it holds
    a listed name that another row's slug claims, it is renamed "<name> (<its slug>)".
    """
    apps = apps or global_apps
    try:
        Region = apps.get_model("core", "Region")
        apps.get_model("core", "Tournament")
        apps.get_model("core", "RegionAdmin")
    except LookupError:  # migrated to before these models exist (or to zero)
        return
    if not router.allow_migrate_model(using, Region):
        return

    regions = Region.objects.using(using)
    with transaction.atomic(using=using):
        regions.exclude(slug__in=[slug for _, slug, _ in RCJ_REGIONS]).filter(
            tournaments__isnull=True, admins__isnull=True
        ).delete()
        for name, slug, country_codes in RCJ_REGIONS:
            region = regions.filter(slug=slug).first() or regions.filter(name=name).first()
            if region is None:
                region = Region(slug=slug)
            for other in regions.filter(name=name).exclude(pk=region.pk):
                other.name = f"{name} ({other.slug})"
                other.save(using=using, update_fields=["name"])
            region.name, region.slug, region.country_codes = name, slug, country_codes
            region.save(using=using)


def sync_regions_after_migrate(sender, using, apps=None, **kwargs):
    # flush (TransactionTestCase teardown) sends no apps; fall back to the live registry.
    sync_regions(apps, using)
