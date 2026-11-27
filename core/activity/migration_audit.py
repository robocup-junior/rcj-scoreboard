"""One audit entry per tournament for a data migration that changes what a host sees.

A ``RunPython`` step that rewrites rows through ``update()`` or historical models bypasses
the audit layer, so it records what it did with ``summary``. The entry is a ``Tournament``
UPDATE carrying the markers ``core.activity.audit`` stamps on a live tournament entry (``tournament_id``,
``involves``, ``category``, ``source``, ``tag_v``), so Activity's tournament filter finds it and
the tag backfill leaves it alone.

Uses only the historical models of the migration's ``apps`` and imports no live model. The marker
values are frozen here on purpose: a migration must not change meaning when the rules move on.
"""

#: ``LogEntry.Action.UPDATE`` (auditlog's integer, frozen).
UPDATE = 1
#: ``core.activity.tags.TAG_VERSION`` and the category of a tournament entry, as of writing.
TAG_VERSION = 2
CATEGORY = "setup"


def summary(apps, *, tournament_id: int, changes: dict, note: str, migration: str):
    """Write the entry; return it, or ``None`` when the content type is not there yet
    (a database that never had a tournament has nothing to record).

    ``changes`` is ``{label: [before, after]}``, as auditlog stores a diff; ``migration`` is
    ``"<app>.<name>"``.
    """
    LogEntry = apps.get_model("auditlog", "LogEntry")
    ContentType = apps.get_model("contenttypes", "ContentType")
    content_type = ContentType.objects.filter(app_label="core", model="tournament").first()
    if content_type is None:
        return None
    # Activity names the object by ``object_repr``: the tournament's name, as a live entry has.
    Tournament = apps.get_model("core", "Tournament")
    name = Tournament.objects.filter(pk=tournament_id).values_list("name", flat=True).first()
    return LogEntry.objects.create(
        content_type=content_type,
        object_pk=str(tournament_id),
        object_id=tournament_id,
        object_repr=name or str(tournament_id),
        action=UPDATE,
        changes=changes,
        additional_data={
            "tournament_id": tournament_id,
            "note": note,
            "source": "system",
            "migration": migration,
            "involves": {},
            "category": CATEGORY,
            "tag_v": TAG_VERSION,
        },
    )
