"""Host-only activity log (every audited change in a tournament) and its CSV export."""

import csv
from functools import cached_property
from itertools import batched
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from auditlog.models import LogEntry
from django.http import StreamingHttpResponse
from django.utils import timezone, translation
from django.utils.http import content_disposition_header
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import ListView, View

from core.activity.kinds import kind_name
from core.activity.page import (
    ACTIONS,
    CATEGORY_LABELS,
    DIGEST_LABEL,
    MULTI_FIELDS,
    SOURCE_LABELS,
    SUMMARY_FIELDS,
    ActivityFilter,
    activity_queryset,
    change_rows,
    event_label,
    filter_choices,
    is_digest_entry,
    removed_with_label,
    snapshot_rows,
    unindexed_entries_exist,
    who_label,
)
from core.activity.record_states import record_states
from core.csv_safe import csv_safe
from core.mixins import CapabilityRequiredMixin
from core.models import League, Team
from core.roles import Cap
from core.web.picklists import league_options, team_groups
from core.web.saved_filters import FilterSpec, filter_chips, resolve_filters

UPDATE = LogEntry.Action.UPDATE
CREATE = LogEntry.Action.CREATE
CSV_COLUMNS = [
    "when",
    "who",
    "action",
    "kind",
    "object",
    "changes",
    "before",
    "after",
    "league",
    "teams",
    "source",
    "event",
]


def _action(entry) -> tuple[str, str]:
    return ACTIONS.get(entry.action, (entry.get_action_display(), "mute"))


def _deleted(name: str, pk) -> str:
    """How a filter names something that is gone: ``name`` is the filter's GET name."""
    return {
        "league": _("Deleted league (%(id)s)"),
        "team": _("Deleted team (%(id)s)"),
        "referee": _("Deleted referee (%(id)s)"),
        "field": _("Deleted field (%(id)s)"),
    }[name] % {"id": pk}


class Echo:
    """A file-like object whose ``write`` returns the text, for streaming ``csv.writer`` rows."""

    def write(self, value):
        return value


class _ActivityMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_ACTIVITY_VIEW

    @cached_property
    def activity_filter(self) -> ActivityFilter:
        # The CSV link carries the filters the page showed, so the export reads the query
        # only: it never restores (or saves) a user's remembered filter.
        return ActivityFilter.from_query(self.request.GET, self.tournament)

    def get_queryset(self):
        return activity_queryset(self.tournament, self.activity_filter)


class ActivityListView(_ActivityMixin, ListView):
    template_name = "activity/list.html"
    paginate_by = 50

    @cached_property
    def filter_spec(self) -> FilterSpec:
        return FilterSpec(
            key="activity",
            fields=ActivityFilter.cleaners(self.tournament),
            multi=MULTI_FIELDS,
        )

    @cached_property
    def filter_state(self):
        """The filters of this request, or the user's remembered ones for a bare request
        (``core.web.saved_filters``, like the other lists, #263)."""
        return resolve_filters(self.request, self.tournament, self.filter_spec)

    @cached_property
    def activity_filter(self) -> ActivityFilter:
        return ActivityFilter.from_clean(self.filter_state.values)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        flt = self.activity_filter
        fk_names = {}
        tz = ZoneInfo(self.tournament.timezone)
        # Before the Change column: it prefetches the foreign-key names both columns show.
        states = record_states(ctx["page_obj"], fk_names, tz=tz)
        rows = []
        for entry in ctx["page_obj"]:
            # Updates show a diff, created rows a few of their values, deleted rows nothing; a
            # digest entry its label.
            digest = is_digest_entry(entry)
            changes = (
                change_rows(entry, fk_names, tz=tz) if entry.action == UPDATE and not digest else []
            )
            values = snapshot_rows(entry, fk_names, tz=tz) if entry.action == CREATE else []
            rows.append(
                {
                    "entry": entry,
                    "who": who_label(entry),
                    "action": _action(entry),
                    "kind": kind_name(entry.content_type),
                    "removed_with": removed_with_label(entry),
                    "changes": changes,
                    "summary": values[:SUMMARY_FIELDS],
                    "more": max(len(values) - SUMMARY_FIELDS, 0),
                    "before": states.get(entry.pk, (None, None))[0],
                    "after": states.get(entry.pk, (None, None))[1],
                    "digests": [entry] if digest else [],
                }
            )
        choices = filter_choices(self.tournament)
        pick = {
            "leagues": league_options(choices["leagues"]),
            "teams": team_groups(choices["teams"]),
            "referees": [(r.pk, str(r)) for r in choices["referees"]],
            "fields": [(f.pk, f.name) for f in choices["fields"]],
            "event": [
                ("", _("Any event")),
                (_("Action"), choices["actions"]),
                *([(_("Named events"), choices["events"])] if choices["events"] else []),
            ],
            "source": [("", _("Any source")), *choices["sources"]],
            "who": [("", _("Anyone")), *((a.pk, a.email) for a in choices["actors"])],
            "what": [
                ("", _("Everything")),
                *((pk, capfirst(name)) for pk, name in choices["kinds"]),
            ],
        }
        live = {
            "leagues": {x.pk for x in choices["leagues"]},
            "teams": {t.pk for _league, teams in choices["teams"] for t in teams},
            "referees": {x.pk for x in choices["referees"]},
            "fields": {x.pk for x in choices["fields"]},
        }
        for name, selected in (
            ("leagues", flt.leagues),
            ("teams", flt.teams),
            ("referees", flt.referees),
            ("fields", flt.fields),
        ):
            deleted = [(pk, _deleted(name[:-1], pk)) for pk in selected if pk not in live[name]]
            if deleted:
                if name == "teams":
                    pick[name].append((_("Deleted teams"), deleted))
                else:
                    pick[name].extend(deleted)
        ctx.update(
            pick=pick,
            rows=_fold_digests(rows),
            digest_label=DIGEST_LABEL,
            filter=flt,
            choices=choices,
            query=urlencode(flt.query_params()),
            state=self.filter_state,
            chips=filter_chips(self.filter_spec, self._active_chips(flt, choices)),
            count_label=self._count_label(ctx["paginator"].count, flt),
            unindexed=unindexed_entries_exist(self.tournament),
            gameplay_only=flt.categories == ("gameplay",),
            # Artwork file names link to their download for those who may download them.
            artwork_tournament=(
                self.tournament if Cap.TOURNAMENT_SETTINGS in self.staff.caps() else None
            ),
        )
        return ctx

    def _count_label(self, shown: int, flt: ActivityFilter) -> str:
        """ "311 entries", or "9 of 311 entries" when filtered (one more query then)."""
        if not flt.query_params():
            return ngettext("%(count)s entry", "%(count)s entries", shown) % {"count": shown}
        total = activity_queryset(self.tournament, ActivityFilter()).count()
        text = ngettext("%(shown)s of %(total)s entry", "%(shown)s of %(total)s entries", total)
        return text % {"shown": shown, "total": total}

    def _active_chips(self, flt: ActivityFilter, choices: dict) -> dict:
        """field -> (label, text, raw) for ``filter_chips``; texts come from the choices."""
        raw = flt.query_params()
        names = {
            "who": (_("Who"), {a.pk: a.email for a in choices["actors"]}, flt.actor_id),
            "what": (_("What"), {pk: capfirst(name) for pk, name in choices["kinds"]}, flt.kind),
        }
        multi = {
            "league": (_("League"), {x.pk: x.abbrev for x in choices["leagues"]}, flt.leagues),
            "team": (
                _("Team"),
                {t.pk: t.name for _league, teams in choices["teams"] for t in teams},
                flt.teams,
            ),
            "referee": (_("Referee"), {r.pk: str(r) for r in choices["referees"]}, flt.referees),
            "field": (_("Field"), {f.pk: f.name for f in choices["fields"]}, flt.fields),
        }
        active = {}
        for name, (label, texts, value) in names.items():
            if value is not None:
                active[name] = (label, texts.get(value, str(value)), raw[name])
        for name, (label, texts, values) in multi.items():
            if values:
                active[name] = (
                    label,
                    [(str(v), texts.get(v) or _deleted(name, v)) for v in values],
                    raw[name],
                )
        if flt.date_from:
            active["from"] = (_("From"), str(flt.date_from), raw["from"])
        if flt.date_to:
            active["to"] = (_("To"), str(flt.date_to), raw["to"])
        if flt.match:
            active["match"] = (_("Match"), flt.match, flt.match)
        if flt.source:
            active["source"] = (_("Source"), SOURCE_LABELS[flt.source], flt.source)
        if flt.event:
            active["event"] = (_("Event"), event_label(flt.event), flt.event)
        if flt.categories:
            active["cat"] = (
                _("Category"),
                [(c, CATEGORY_LABELS[c]) for c in flt.categories],
                raw["cat"],
            )
        return active


class ActivityCsvView(_ActivityMixin, View):
    def get(self, request, *args, **kwargs):
        tz = ZoneInfo(self.tournament.timezone)

        def lines():
            fk_names = {}
            writer = csv.writer(Echo())
            yield writer.writerow(CSV_COLUMNS)
            for chunk in batched(self.get_queryset().iterator(chunk_size=500), 500, strict=False):
                states = record_states(chunk, fk_names, tz=tz)
                names = _involved_names(chunk)
                for entry in chunk:
                    yield writer.writerow(
                        _csv_row(entry, states.get(entry.pk), fk_names, tz, names)
                    )

        def in_english():
            # The file is the same for every reader, and it is written after the view returned.
            rows = lines()
            while True:
                with translation.override("en"):
                    row = next(rows, None)
                if row is None:
                    return
                yield row

        response = StreamingHttpResponse(in_english(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"activity-{self.tournament.slug}.csv"
        )
        return response


def _fold_digests(rows: list[dict]) -> list[dict]:
    """``rows`` with each run of daily approval digest entries folded into its newest row, whose
    ``digests`` then lists the whole run, newest first: one digest a day would bury the rest."""
    folded = []
    for row in rows:
        if row["digests"] and folded and folded[-1]["digests"]:
            folded[-1]["digests"].append(row["entry"])
        else:
            folded.append(row)
    return folded


def _involved_names(entries) -> dict[str, dict[int, str]]:
    """League abbreviations and team names for the ids the chunk's entries involve (two
    queries, however many entries)."""
    ids = {"league_ids": set(), "team_ids": set()}
    for entry in entries:
        involves = (entry.additional_data or {}).get("involves") or {}
        for key, found in ids.items():
            found.update(involves.get(key, []))
    leagues = dict(League.objects.filter(pk__in=ids["league_ids"]).values_list("pk", "abbrev"))
    teams = dict(Team.objects.filter(pk__in=ids["team_ids"]).values_list("pk", "name"))
    return {"league_ids": leagues, "team_ids": teams}


def _csv_row(entry, states, fk_names, tz, names) -> list[str]:
    if is_digest_entry(entry):
        changes = DIGEST_LABEL
    elif entry.action == UPDATE:
        changes = "; ".join(
            f"{f}: {old} → {new}" for f, old, new in change_rows(entry, fk_names, tz=tz)
        )
    else:
        changes = "; ".join(f"{f}: {value}" for f, value in snapshot_rows(entry, fk_names, tz=tz))
    before, after = states or (None, None)
    data = entry.additional_data or {}
    involves = data.get("involves") or {}
    leagues = [names["league_ids"].get(i, str(i)) for i in involves.get("league_ids", [])]
    teams = [names["team_ids"].get(i, f"#{i}") for i in involves.get("team_ids", [])]
    return [
        timezone.localtime(entry.timestamp, tz).isoformat(),
        csv_safe(who_label(entry)),
        _action(entry)[0],
        entry.content_type.name,
        csv_safe(entry.object_repr),
        csv_safe(changes),
        csv_safe(before.text()) if before else "",
        csv_safe(after.text()) if after else "",
        csv_safe("; ".join(leagues)),
        csv_safe("; ".join(teams)),
        data.get("source", ""),
        data.get("event", ""),
    ]
