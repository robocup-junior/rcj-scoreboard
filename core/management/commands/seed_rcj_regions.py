"""Create the RoboCupJunior regions with active teams in 2026 (issue #222).

Opt-in on purpose: the list changes every year, so it lives here rather than in a data
migration, and nothing changes on a deployment until an operator runs the command.

A listed region is skipped when an existing region already has its slug, its name or
one of its country codes, so a deployment that already has e.g. "United States" does not
get a second "USA" next to it. Safe to re-run.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import Region

# (name, slug, country codes); slugs are fixed so they stay stable across renames.
RCJ_REGIONS = [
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


class Command(BaseCommand):
    help = "Create the RoboCupJunior regions that are not on this deployment yet."

    @transaction.atomic
    def handle(self, *args, **options):
        existing = list(Region.objects.all())
        slugs = {region.slug for region in existing}
        names = {region.name for region in existing}
        codes = {str(code) for region in existing for code in region.country_codes}

        created = 0
        for name, slug, country_codes in RCJ_REGIONS:
            if slug in slugs:
                self.stdout.write(f"Skipped {name}: slug '{slug}' exists.")
            elif name in names:
                self.stdout.write(f"Skipped {name}: name exists.")
            elif clash := codes.intersection(country_codes):
                self.stdout.write(f"Skipped {name}: country {', '.join(sorted(clash))} exists.")
            else:
                Region.objects.create(name=name, slug=slug, country_codes=country_codes)
                created += 1

        self.stdout.write(
            self.style.SUCCESS(f"Created {created} of {len(RCJ_REGIONS)} RoboCupJunior regions.")
        )
