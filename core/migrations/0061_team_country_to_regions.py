import logging
from collections import Counter

from django.db import migrations

logger = logging.getLogger(__name__)

# core.regions.RCJ_REGIONS as of this migration (country code -> region slug), frozen so the
# migration does not change meaning when the region list does.
REGION_OF_COUNTRY = {'AR': 'argentina', 'AU': 'australia', 'AT': 'austria', 'BR': 'brazil', 'CA': 'canada', 'CN': 'china', 'HR': 'croatia', 'EG': 'egypt', 'FR': 'france', 'DE': 'germany', 'HU': 'hungary', 'IN': 'india', 'ID': 'indonesia', 'IL': 'israel', 'IT': 'italy', 'JP': 'japan', 'KZ': 'kazakhstan', 'MY': 'malaysia', 'MX': 'mexico', 'NL': 'netherlands', 'NZ': 'new-zealand', 'PA': 'panama', 'PT': 'portugal', 'KR': 'republic-of-korea', 'RU': 'russian-federation', 'SG': 'singapore', 'SK': 'slovakia', 'SI': 'slovenia', 'SE': 'sweden', 'TW': 'taiwan', 'TH': 'thailand', 'TR': 'turkiye', 'AE': 'united-arab-emirates', 'UY': 'uruguay', 'US': 'usa'}


def country_to_region(apps, schema_editor):
    """Q-COUNTRY: a team with no regions whose country belongs to an RCJ region gets that region.

    Teams that already have regions keep them (the region list is the better record). Countries
    with no RCJ region are dropped with the field; they are logged here, once each with the number
    of teams, so nothing disappears unnoticed.
    """
    Team = apps.get_model("core", "Team")
    lost = Counter()
    for team in Team.objects.all().only("id", "country", "regions").iterator():
        code = (str(team.country) if team.country else "").upper()
        if team.regions or not code:
            continue
        slug = REGION_OF_COUNTRY.get(code)
        if slug is None:
            lost[code] += 1
            continue
        Team.objects.filter(pk=team.pk).update(regions=[slug])
    if lost:
        logger.warning(
            "Team.country dropped without a region for %d team(s): %s",
            sum(lost.values()),
            ", ".join(f"{code} x{n}" for code, n in sorted(lost.items())),
        )


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0060_join_links'),
    ]

    operations = [
        migrations.RunPython(country_to_region, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='team',
            name='country',
        ),
    ]
