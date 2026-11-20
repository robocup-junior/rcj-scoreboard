"""An offer to referee becomes a Referee wish (``Person.offers_to_referee``); ``0085`` drops
``Person.wants_referee``.

A person who offered keeps their Referee wishes, plus one without a league when they named
none. A person who did not offer loses their Referee wishes: from now on such a wish is the
offer."""

from django.db import migrations

REFEREE_WISH = "Referee"


def forwards(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    for person in Person.objects.only("pk", "preferred_roles", "wants_referee").iterator():
        wishes = list(person.preferred_roles or [])
        refereeing = [wish for wish in wishes if wish["role_name"] == REFEREE_WISH]
        if person.wants_referee and not refereeing:
            rank = max((wish["rank"] for wish in wishes), default=0) + 1
            wishes.append({"rank": rank, "role_name": REFEREE_WISH, "league": None})
        elif not person.wants_referee and refereeing:
            wishes = [wish for wish in wishes if wish["role_name"] != REFEREE_WISH]
        else:
            continue
        person.preferred_roles = wishes
        person.save(update_fields=["preferred_roles"])


def backwards(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    for person in Person.objects.only("pk", "preferred_roles").iterator():
        offers = any(wish["role_name"] == REFEREE_WISH for wish in person.preferred_roles or [])
        if offers:
            person.wants_referee = True
            person.save(update_fields=["wants_referee"])


class Migration(migrations.Migration):
    dependencies = [("core", "0083_drop_staff_grant")]

    operations = [migrations.RunPython(forwards, backwards)]
