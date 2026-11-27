"""A calendar item's free-text place becomes a location: one room per name (case and spaces
ignored) unless a location of that name exists, held by the item. Published snapshots follow.

The reverse writes the place text back from the item's rooms, takes the rooms out of the items
and published snapshots, and deletes every room, made here or later: before this migration there
are no rooms, and a room left behind would be a field any league may use. A room still in use by
a match or rescue run is kept (as a field) and named in the audit. A place that matched an
existing location is not written back: the item keeps holding that location, except a rescue
location without leagues, which the reverse of rescue 0020 deletes, so that item loses the place."""

from collections import defaultdict

from django.db import migrations, models

from core.activity.migration_audit import summary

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
    _flush_constraints(schema_editor)


def _flush_constraints(schema_editor):
    """Check the deferred foreign keys of the rows written above now: PostgreSQL refuses an
    ALTER TABLE in the same transaction while trigger events are pending."""
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def _in_use(location) -> bool:
    """Whether a row that deleting would change or refuse (a match, a rescue run) points at it;
    links that cascade (availability, calendar holds) do not count."""
    for rel in location._meta.related_objects:
        if not rel.one_to_many or rel.on_delete is models.CASCADE:
            continue
        if rel.related_model._base_manager.filter(**{rel.field.name: location}).exists():
            return True
    return False


def _places(rooms: dict, pks) -> str:
    return ", ".join(sorted(rooms[pk] for pk in pks if pk in rooms))[:120]


def rooms_to_places(apps, schema_editor):
    Field = apps.get_model("core", "Field")
    TeamEvent = apps.get_model("core", "TeamEvent")
    rooms = dict(Field.objects.filter(group="room").values_list("pk", "name"))
    for event in TeamEvent.objects.iterator():
        update = {}
        held = set(event.fields.values_list("pk", flat=True)) & rooms.keys()
        if held:
            update["place"] = _places(rooms, held)
            event.fields.remove(*held)
        snap = event.published_snapshot
        if snap:
            tables = snap.get("tables", [])
            snap["place"] = _places(rooms, tables)
            snap["tables"] = [pk for pk in tables if pk not in rooms]
            update["published_snapshot"] = snap
        if update:
            TeamEvent.objects.filter(pk=event.pk).update(**update)
    deleted, kept = defaultdict(list), defaultdict(list)
    for room in Field.objects.filter(group="room").order_by("pk"):
        if _in_use(room):
            kept[room.tournament_id].append(room.name)
        else:
            deleted[room.tournament_id].append(room.name)
            room.delete()
    for tournament_id in {*deleted, *kept}:
        changes = {}
        if deleted[tournament_id]:
            changes["rooms"] = [", ".join(deleted[tournament_id]), ""]
        if kept[tournament_id]:
            changes["rooms kept as fields (still used by matches or runs)"] = [
                "",
                ", ".join(kept[tournament_id]),
            ]
        summary(
            apps,
            tournament_id=tournament_id,
            changes=changes,
            note="Rooms went back to the place text of their calendar items.",
            migration="core.0077_teamevent_place_rooms",
        )
    _flush_constraints(schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0076_field_leagues_in_group"),
        # Rescue fields are locations first, so a place naming one maps to it.
        ("rescue", "0020_rescue_fields_become_locations"),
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
