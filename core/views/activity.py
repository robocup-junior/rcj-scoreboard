"""Host-only activity log (every audited change in a tournament) and its CSV export."""

import csv
from functools import cached_property
from itertools import batched
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from auditlog.models import LogEntry
from django.http import StreamingHttpResponse
from django.utils import timezone
from django.views.generic import ListView, View

from core.activity import (
    ACTIONS,
    SUMMARY_FIELDS,
    ActivityFilter,
    activity_queryset,
    change_rows,
    filter_choices,
    record_states,
    snapshot_rows,
    who_label,
)
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap

UPDATE = LogEntry.Action.UPDATE
CREATE = LogEntry.Action.CREATE
CSV_COLUMNS = ["when", "who", "action", "kind", "object", "changes", "before", "after"]


def _action(entry) -> tuple[str, str]:
    return ACTIONS.get(entry.action, (entry.get_action_display(), "mute"))


def _csv_safe(value: str) -> str:
    """Stop spreadsheets from running user-typed names that start like formulas."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


class Echo:
    """A file-like object whose ``write`` returns the text, for streaming ``csv.writer`` rows."""

    def write(self, value):
        return value


class _ActivityMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_ACTIVITY_VIEW

    @cached_property
    def activity_filter(self) -> ActivityFilter:
        return ActivityFilter.from_query(self.request.GET, self.tournament)

    def get_queryset(self):
        return activity_queryset(self.tournament, self.activity_filter)


class ActivityListView(_ActivityMixin, ListView):
    template_name = "activity/list.html"
    paginate_by = 50

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        flt = self.activity_filter
        fk_names = {}
        tz = ZoneInfo(self.tournament.timezone)
        # Before the Change column: it prefetches the foreign-key names both columns show.
        states = record_states(ctx["page_obj"], fk_names, tz=tz)
        rows = []
        for entry in ctx["page_obj"]:
            # Updates show a diff, created rows a few of their values, deleted rows nothing.
            changes = change_rows(entry, fk_names, tz=tz) if entry.action == UPDATE else []
            values = snapshot_rows(entry, fk_names, tz=tz) if entry.action == CREATE else []
            rows.append(
                {
                    "entry": entry,
                    "who": who_label(entry),
                    "action": _action(entry),
                    "kind": entry.content_type.name,
                    "changes": changes,
                    "summary": values[:SUMMARY_FIELDS],
                    "more": max(len(values) - SUMMARY_FIELDS, 0),
                    "before": states.get(entry.pk, (None, None))[0],
                    "after": states.get(entry.pk, (None, None))[1],
                }
            )
        ctx["rows"] = rows
        ctx["filter"] = flt
        ctx["choices"] = filter_choices(self.tournament)
        ctx["query"] = urlencode(flt.query_params())
        return ctx


class ActivityCsvView(_ActivityMixin, View):
    def get(self, request, *args, **kwargs):
        tz = ZoneInfo(self.tournament.timezone)

        def lines():
            fk_names = {}
            writer = csv.writer(Echo())
            yield writer.writerow(CSV_COLUMNS)
            for chunk in batched(self.get_queryset().iterator(chunk_size=500), 500, strict=False):
                states = record_states(chunk, fk_names, tz=tz)
                for entry in chunk:
                    yield writer.writerow(_csv_row(entry, states.get(entry.pk), fk_names, tz))

        response = StreamingHttpResponse(lines(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="activity-{self.tournament.slug}.csv"'
        )
        return response


def _csv_row(entry, states, fk_names, tz) -> list[str]:
    if entry.action == UPDATE:
        changes = "; ".join(
            f"{f}: {old} → {new}" for f, old, new in change_rows(entry, fk_names, tz=tz)
        )
    else:
        changes = "; ".join(f"{f}: {value}" for f, value in snapshot_rows(entry, fk_names, tz=tz))
    before, after = states or (None, None)
    return [
        timezone.localtime(entry.timestamp, tz).isoformat(),
        _csv_safe(who_label(entry)),
        _action(entry)[0],
        entry.content_type.name,
        _csv_safe(entry.object_repr),
        changes,
        _csv_safe(before.text()) if before else "",
        _csv_safe(after.text()) if after else "",
    ]
