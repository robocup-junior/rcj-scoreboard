"""A calendar item's free-text place becomes a location: one room per name (case and spaces
ignored) unless a location of that name exists, held by the item. Published snapshots follow."""

from collections import defaultdict

from django.db import migrations, models

from core.migration_audit import summary

SHORT = 20


def _short(taken: set, name: str) -> str:
    short, n = name[:SHORT], 1
    while short in taken:
        n += 1
        suffix = f" {n}"
        short = name[: SHORT - len(suffix)] + suffix
    taken.add(short)
    return short


def places_to_rooms(apps, schema_editor):
    Field = apps.get_model("core", "Field")
    TeamEvent = apps.get_model("core", "TeamEvent")
    cache = {}
    made = defaultdict(list)
    attached = defaultdict(set)

    def locate(tournament_id, text):
        name = " ".join((text or "").split())
        if not name:
            return None
        key = (tournament_id, name.lower())
        if key not in cache:
            found = (
                Field.objects.filter(tournament_id=tournament_id, name__iexact=name)
                .order_by("pk")
                .first()
            )
            if found is None:
                taken = set(
                    Field.objects.filter(tournament_id=tournament_id).values_list(
                        "short_name", flat=True
                    )
                )
                found = Field.objects.create(
                    tournament_id=tournament_id,
                    group="room",
                    name=name,
                    short_name=_short(taken, name),
                )
                made[tournament_id].append(name)
            else:
                attached[tournament_id].add(found.name)
            cache[key] = found
        return cache[key]

    for event in TeamEvent.objects.iterator():
        room = locate(event.tournament_id, event.place)
        if room:
            event.fields.add(room)
        snap = event.published_snapshot
        if snap and "place" in snap:
            held = locate(event.tournament_id, snap.pop("place"))
            if held:
                snap["tables"] = sorted({*snap.get("tables", []), held.pk})
            TeamEvent.objects.filter(pk=event.pk).update(published_snapshot=snap)
    for tournament_id in {*made, *attached}:
        changes = {}
        if made[tournament_id]:
            changes["rooms"] = ["", ", ".join(made[tournament_id])]
        if attached[tournament_id]:
            changes["places held as existing locations"] = [
                "",
                ", ".join(sorted(attached[tournament_id])),
            ]
        summary(
            apps,
            tournament_id=tournament_id,
            changes=changes,
            note="Calendar item places became locations: each new name is a room.",
            migration="core.0077_teamevent_place_rooms",
        )
    # Check the deferred foreign keys of the rows written above now: PostgreSQL refuses the
    # ALTER TABLE that follows (the place column goes) while trigger events are pending.
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def rooms_to_places(apps, schema_editor):
    """The place text comes back from the item's rooms only: a place that matched an existing
    field or other non-room location is not restored (the item keeps holding that location)."""
    TeamEvent = apps.get_model("core", "TeamEvent")
    for event in TeamEvent.objects.filter(fields__group="room").distinct().iterator():
        names = sorted(f.name for f in event.fields.filter(group="room"))
        TeamEvent.objects.filter(pk=event.pk).update(place=", ".join(names)[:120])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0076_field_leagues_in_group"),
        # Rescue fields are locations first, so a place naming one maps to it.
        ("rescue", "0019_rescue_fields_become_locations"),
    ]

    operations = [
        migrations.RunPython(places_to_rooms, rooms_to_places),
        migrations.RemoveField(model_name="teamevent", name="place"),
        migrations.AlterField(
            model_name="teamevent",
            name="fields",
            field=models.ManyToManyField(
                blank=True,
                help_text="Locations the calendar item holds (fields or rooms): each is busy for "
                "the calendar item's time.",
                related_name="team_events",
                to="core.field",
            ),
        ),
    ]
