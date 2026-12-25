"""One reader of the activity log for the soccer tests."""

from auditlog.models import LogEntry


def log_entries(row, action=None, *, pk=None, **filters):
    """The audit entries of ``row`` (a saved row, or a model for all of its rows), oldest first.
    ``pk``: the row of a model that is gone, or known by its key only."""
    model = row if isinstance(row, type) else type(row)
    if row is not model or pk is not None:
        filters["object_pk"] = str(row.pk if pk is None else pk)
    if action is not None:
        filters["action"] = action
    return LogEntry.objects.get_for_model(model).filter(**filters).order_by("pk")
