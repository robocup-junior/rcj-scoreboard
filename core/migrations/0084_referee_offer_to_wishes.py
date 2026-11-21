"""An offer to referee becomes a Referee wish (``Person.offers_to_referee``); ``0085`` drops
``Person.wants_referee``.

A person who offered keeps their Referee wishes, plus one without a league when they named
none. A person who did not offer keeps their league picks as Volunteer wishes (rank and league
unchanged): from now on a Referee wish is the offer. Each tournament with a changed person gets
one summary audit entry (historical models bypass the audit layer)."""

from collections import Counter

from django.db import migrations

from core.migration_audit import summary

REFEREE_WISH = "Referee"
VOLUNTEER_WISH = "Volunteer"


def forwards(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    offers, relabelled = Counter(), Counter()
    people = Person.objects.only("pk", "tournament_id", "preferred_roles", "wants_referee")
    for person in people.iterator():
        wishes = list(person.preferred_roles or [])
        refereeing = [wish for wish in wishes if wish["role_name"] == REFEREE_WISH]
        if person.wants_referee and not refereeing:
            rank = max((wish["rank"] for wish in wishes), default=0) + 1
            wishes.append({"rank": rank, "role_name": REFEREE_WISH, "league": None})
            offers[person.tournament_id] += 1
        elif not person.wants_referee and refereeing:
            wishes = [
                {**wish, "role_name": VOLUNTEER_WISH} if wish["role_name"] == REFEREE_WISH else wish
                for wish in wishes
            ]
            relabelled[person.tournament_id] += 1
        else:
            continue
        person.preferred_roles = wishes
        person.save(update_fields=["preferred_roles"])
    for tournament_id in sorted(offers.keys() | relabelled.keys()):
        added, moved = offers[tournament_id], relabelled[tournament_id]
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "referee offers without a Referee wish": [str(added), "0"],
                "Referee wishes without an offer": [str(moved), "0"],
            },
            note=(
                f"{added} person(s) who offered to referee got a Referee wish; "
                f"{moved} person(s) who did not offer had their Referee picks kept as "
                "Volunteer wishes."
            ),
            migration="core.0084_referee_offer_to_wishes",
        )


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
