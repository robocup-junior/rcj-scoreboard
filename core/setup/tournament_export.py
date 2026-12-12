"""Private handoff for a tournament. Project competition fields explicitly, even for hosts."""

import csv
import json
import re
from io import TextIOWrapper
from zipfile import ZIP_DEFLATED, ZipFile

from django.apps import apps
from django.core.serializers.json import DjangoJSONEncoder
from django.template.loader import render_to_string
from django.utils import timezone

from core.activity.audit import scoped_models
from core.activity.page import tournament_entries
from core.csv_safe import csv_safe
from core.models import Team, tournament_tz

# The same scope paths that keep a tournament's Activity page separate. A model or field
# added later (e.g. a token, contact address or free-text note) stays out by default.
_FIELDS = {
    "core.Tournament": "name slug region timezone start_date end_date is_public is_archived archived_at",
    "core.League": "tournament name abbrev order league_type points_win points_draw points_loss goal_diff_cap tiebreak_order",
    "core.Stage": "league name order league_app stage_type status",
    "core.StageEntry": "stage team group seed status",
    "core.StageRound": "stage index paired_at",
    "core.Team": "league name seed start_number",
    "core.Field": "tournament group name short_name table_type",
    "core.FieldType": "tournament group code name",
    "core.PlaceOverride": "stage team place",
    "core.QualifyOverride": "stage team qualifies",
    "core.TeamEvent": "tournament name kind starts_at ends_at status public published_at",
    "documents.RankingSettings": "league documents_mode normalize_to_best overall",
    "inspection.Robot": "team number",
    "inspection.Inspection": "robot inspection_date result occasion cleared_at",
}

_providers = {}


def register(sport, provider):
    """Called from each sport's AppConfig.ready with its tournament_export module."""
    _providers[sport] = provider


def _records(tournament):
    scopes = scoped_models()
    fields_by_model = _FIELDS.copy()
    for provider in _providers.values():
        fields_by_model.update(provider.FIELDS)
        scopes.update(getattr(provider, "EXTRA_SCOPES", {}))
    for label, fields in fields_by_model.items():
        model = apps.get_model(label)
        path = scopes[model]
        filters = {"pk": tournament.pk} if path == "self" else {path: tournament}
        rows = model.objects.filter(**filters).order_by("pk").values("id", *fields.split())
        for row in rows.iterator():
            yield {"model": label, "pk": row.pop("id"), "fields": row}


def _audit_rows(tournament, tz):
    # Contact data can be removed after the fact. Include the action and object identity,
    # never the stored values, object descriptions or login addresses.
    entries = (
        tournament_entries(tournament).select_related("content_type").order_by("timestamp", "pk")
    )
    for entry in entries.iterator():
        data = entry.additional_data
        yield (
            entry.timestamp.astimezone(tz).isoformat(),
            entry.actor_id,
            entry.get_action_display(),
            f"{entry.content_type.app_label}.{entry.content_type.model}",
            entry.object_pk,
            data.get("source"),
            data.get("event"),
            ", ".join(sorted(entry.changes_dict)),
        )


def _csv(archive, name, headers, rows):
    with (
        archive.open(name, "w") as member,
        TextIOWrapper(member, encoding="utf-8", newline="") as stream,
    ):
        writer = csv.writer(stream)
        writer.writerow(headers.split())
        writer.writerows(map(csv_safe, row) for row in rows)


def _standings(archive, tournament, generated):
    for league in tournament.leagues.order_by("order", "pk"):
        provider = _providers.get(league.league_type)
        if provider is None:
            continue
        # Imports can bypass the abbreviation validator. Keep every page directly in standings/.
        prefix = (
            league.abbrev
            if re.fullmatch(r"[A-Z0-9]{1,10}", league.abbrev)
            else f"league-{league.pk}"
        )
        for stage, sections in provider.tables(league):
            suffix = f"stage-{stage.pk}" if stage else "overall"
            page = render_to_string(
                "tournament/export_standings.html",
                {"league": league, "stage": stage, "sections": sections, "generated": generated},
            )
            archive.writestr(f"standings/{prefix}-{suffix}.html", page)


def write_export(file, tournament):
    tz = tournament_tz(tournament)
    generated = timezone.now().astimezone(tz).isoformat(timespec="seconds")
    archived = tournament.archived_at
    teams = Team.objects.filter(league__tournament=tournament).order_by("league__order", "name")
    with ZipFile(file, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            "README.md",
            render_to_string(
                "tournament/export_readme.txt",
                {
                    "tournament": tournament,
                    "generated": generated,
                    "archived": archived.astimezone(tz).isoformat() if archived else None,
                },
            ),
        )
        _csv(
            archive,
            "teams.csv",
            "id league name start_number seed",
            teams.values_list("pk", "league__abbrev", "name", "start_number", "seed").iterator(),
        )
        _csv(
            archive,
            "audit.csv",
            "when actor_id action model object_id source operation changed_fields",
            _audit_rows(tournament, tz),
        )
        for provider in _providers.values():
            for name, headers, rows in provider.csv_files(tournament, tz):
                _csv(archive, name, headers, rows)
        with (
            archive.open("tournament.json", "w") as member,
            TextIOWrapper(member, encoding="utf-8") as stream,
        ):
            stream.write("[")
            for index, record in enumerate(_records(tournament)):
                if index:
                    stream.write(",")
                stream.write("\n")
                json.dump(record, stream, cls=DjangoJSONEncoder, ensure_ascii=False)
            stream.write("\n]\n")
        _standings(archive, tournament, generated)
