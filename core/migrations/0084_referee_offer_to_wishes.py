"""An offer to referee becomes a Referee wish (``Person.offers_to_referee``); ``0085`` drops
``Person.wants_referee``.

A person who offered keeps their Referee wishes, plus one without a league when they named
none. A person who did not offer keeps their league picks as Volunteer wishes (rank and league
unchanged): from now on a Referee wish is the offer."""

from django.db import migrations

REFEREE_WISH = "Referee"
VOLUNTEER_WISH = "Volunteer"


def forwards(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    for person in Person.objects.only("pk", "preferred_roles", "wants_referee").iterator():
        wishes = list(person.preferred_roles or [])
        refereeing = [wish for wish in wishes if wish["role_name"] == REFEREE_WISH]
        if person.wants_referee and not refereeing:
            rank = max((wish["rank"] for wish in wishes), default=0) + 1
            wishes.append({"rank": rank, "role_name": REFEREE_WISH, "league": None})
        elif not person.wants_referee and refereeing:
            wishes = [
                {**wish, "role_name": VOLUNTEER_WISH}
                if wish["role_name"] == REFEREE_WISH
                else wish
                for wish in wishes
            ]
        else:
            continue
        person.preferred_roles = wishes
        person.save(update_fields=["preferred_roles"])


def backwards(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    for person in Person.objects.only("pk", "preferred_roles").iterator():
        wishes = list(person.preferred_roles or [])
        person.wants_referee = any(wish["role_name"] == REFEREE_WISH for wish in wishes)
        person.preferred_roles = [
            {**wish, "role_name": REFEREE_WISH} if wish["role_name"] == VOLUNTEER_WISH else wish
            for wish in wishes
        ]
        person.save(update_fields=["wants_referee", "preferred_roles"])


class Migration(migrations.Migration):
    dependencies = [("core", "0083_drop_staff_grant")]

    operations = [migrations.RunPython(forwards, backwards)]
