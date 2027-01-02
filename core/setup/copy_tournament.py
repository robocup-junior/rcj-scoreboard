"""Copy a tournament's setup into a new tournament (#310 W7).

What is copied is the *setup*, never the people or the results: leagues (with their catalog key,
scoring and daily hours), the schedule template and each league's overrides, soccer stages with
their configs and seed links, tables with their leagues and availability windows, event blocks,
the inspection profile and checklist amendments, the saved mail texts (the document
reminder), the tournament's own privacy notice text (its latest, saved as the new tournament's
own; volunteers confirm the copy, nobody is mailed), the check-in points (their day mapped; the
On site switches are not copied), and the Rescue rounds, fields and run-counting settings, and the rule sets of the Rescue run stages (a copy of each, linked to the new stage), the
interview templates and each league's interview (settings and rubric), the role
list (names, descriptions, sports, leagues, permission sets, the referee mark, which roles are
defaults, whether the international side confirms beds first), the accommodation blocks
(nesting and the default block kept) with the roles that use them (not the switch or the
total), the qualifications with what each role asks for (never anyone's values), the badge
kinds with their artwork, and the standings template. Artwork files are copied as new files in
the target's own folders (``core.artwork_files``); one missing on the server is reported.
Dates map by day index (the source's day 1 is the target's day 1); a window or block on
a day the target does not have is dropped and reported. A check-in point on such a day is not
dropped: it becomes a point on any day, and nothing is reported.

NEVER copied (a test pins this): teams and their contacts, referees, volunteers and their
requests, who holds which role, memberships, matches, runs, maps, submissions, sent mail,
documents' uploaded content, interview assignments, scores and comments, and anything else
personal or recorded during the event. Rescue maps stay behind: they belong to a year's field
layout (a separate "Save maps as" exists for them). Documents are not copied either, nor the
deadline a league fills in for new ones: the host sets it again for the new year. A league's scoring graph is not copied: its parts
(stages, documents, interviews) are new rows, so a copied league starts from the library graph of
its kind (``documents.graphs.library``) when the league is created.

Every row is saved one at a time, so each reaches the audit log; the caller holds the target's
lock (``core.archive.lock_tournament``) inside its transaction.
"""

import datetime
import zoneinfo
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from django.core.files.base import File
from django.utils.translation import gettext as _
from django.utils.translation import ngettext_lazy

from core import audience, audience_readers
from core.badges import kinds as badge_kinds
from core.mail.models import MailTemplate
from core.models import (
    BadgeKind,
    Field,
    FieldType,
    League,
    Qualification,
    Role,
    RoleRequirement,
    Stage,
    StandingsTemplate,
    TeamEvent,
)
from core.people.accommodation_models import AccommodationBlock
from core.people.consent import own_notice, save_notice
from core.people.form_text_models import FormText
from core.people.onsite_models import CheckinPoint
from core.people.qualification_service import ensure_builtin_qualifications
from core.team_events.models import VENUE_KINDS
from inspection.checklists import copy_checklist
from inspection.models import (
    ChecklistTemplate,
    InspectionPoint,
    LeagueInspection,
)
from interviews.models import Interview, InterviewTemplate
from interviews.templates_lib import rubric_payload, sync_interview_rubric
from rescue.league_provisioning import ADDABLE_STAGES, provision_rescue_league
from rescue.models import (
    RescueLeagueConfig,
    RescuePublishing,
    RescueRankingConfig,
    RescueRound,
)
from rescue.rules.service import copy_rescue_stage_rules
from soccer.models import (
    FieldAvailability,
    FieldHoursDay,
    LeagueScheduleOverrides,
    SoccerStageConfig,
)

#: Never copied from a row: its identity, owner and bookkeeping.
_SKIP = {"id", "pk", "created_at", "updated_at"}


#: What ``CopyReport`` counts, in words, by the key it is added under.
_COPIED = {
    "field types": ngettext_lazy("%(count)s field type", "%(count)s field types", "count"),
    "leagues": ngettext_lazy("%(count)s league", "%(count)s leagues", "count"),
    "stages": ngettext_lazy("%(count)s stage", "%(count)s stages", "count"),
    "rescue rounds": ngettext_lazy("%(count)s rescue round", "%(count)s rescue rounds", "count"),
    "rescue fields": ngettext_lazy("%(count)s rescue field", "%(count)s rescue fields", "count"),
    "rooms": ngettext_lazy("%(count)s room", "%(count)s rooms", "count"),
    "fields": ngettext_lazy("%(count)s field", "%(count)s fields", "count"),
    "field hours": ngettext_lazy("%(count)s field hours", "%(count)s field hours", "count"),
    "avoid items": ngettext_lazy(
        "%(count)s Avoid calendar item", "%(count)s Avoid calendar items", "count"
    ),
    "inspection profiles": ngettext_lazy(
        "%(count)s inspection profile", "%(count)s inspection profiles", "count"
    ),
    "checklists": ngettext_lazy("%(count)s checklist", "%(count)s checklists", "count"),
    "inspection points": ngettext_lazy(
        "%(count)s inspection point", "%(count)s inspection points", "count"
    ),
    "interview templates": ngettext_lazy(
        "%(count)s interview template", "%(count)s interview templates", "count"
    ),
    "interviews": ngettext_lazy("%(count)s interview", "%(count)s interviews", "count"),
    "message text": ngettext_lazy("%(count)s message text", "%(count)s message texts", "count"),
    "privacy notice": ngettext_lazy(
        "%(count)s privacy notice", "%(count)s privacy notices", "count"
    ),
    "volunteer form text": (  # not translated: a key
        ngettext_lazy("%(count)s volunteer form text", "%(count)s volunteer form texts", "count")
    ),
    "check-in points": ngettext_lazy(
        "%(count)s check-in point", "%(count)s check-in points", "count"
    ),
    "badge kinds": ngettext_lazy("%(count)s badge kind", "%(count)s badge kinds", "count"),
    "standings template": ngettext_lazy(
        "%(count)s standings template", "%(count)s standings templates", "count"
    ),
    "roles": ngettext_lazy("%(count)s role", "%(count)s roles", "count"),
    "accommodation blocks": ngettext_lazy(
        "%(count)s accommodation block", "%(count)s accommodation blocks", "count"
    ),
    "qualifications": ngettext_lazy("%(count)s qualification", "%(count)s qualifications", "count"),
    "role requirements": ngettext_lazy(
        "%(count)s role requirement", "%(count)s role requirements", "count"
    ),
}


@dataclass
class CopyReport:
    #: By a key of ``_COPIED``.
    counts: dict[str, int] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)

    def add(self, what: str, n: int = 1) -> None:
        self.counts[what] = self.counts.get(what, 0) + n

    def summary(self) -> str:
        made = ", ".join(_COPIED[what] % {"count": n} for what, n in self.counts.items() if n)
        text = _("Copied %(what)s.") % {"what": made} if made else _("Copied nothing.")
        if self.dropped:
            text += " " + _("Not copied: %(what)s.") % {"what": "; ".join(self.dropped)}
        return text


def _values(obj, *, skip=(), **overrides) -> dict:
    """The column values of ``obj`` to put on a copy (foreign keys by id, minus bookkeeping)."""
    values = {
        f.attname: getattr(obj, f.attname)
        for f in obj._meta.concrete_fields
        if f.name not in _SKIP and f.name not in skip
    }
    values.update(overrides)
    return values


def _shift(source, target):
    """``date -> date`` by day index, or ``None`` beyond the target's last day."""
    days = (target.end_date - target.start_date).days
    offset = target.start_date - source.start_date

    def shift(date: datetime.date):
        index = (date - source.start_date).days
        return date + offset if 0 <= index <= days else None

    return shift


def copy_setup(source, target) -> CopyReport:
    """Copy ``source``'s setup onto the new, empty ``target`` (see the module docstring)."""
    report = CopyReport()
    shift = _shift(source, target)

    # The tournament's own settings.
    target.day_starts_at, target.day_ends_at = source.day_starts_at, source.day_ends_at
    # The copied texts are written in the source's main language, whatever the form chose.
    target.other_languages = [
        code
        for code in dict.fromkeys([*source.other_languages, *target.other_languages])
        if code != source.main_language
    ]
    target.main_language = source.main_language
    target.setup_template = f"copy:{source.slug}"
    target.save(
        update_fields=[
            "day_starts_at",
            "day_ends_at",
            "main_language",
            "other_languages",
            "setup_template",
            "updated_at",
        ]
    )
    old, new = source.schedule_template, target.schedule_template
    for name in (
        "default_match_duration",
        "default_period_duration",
        "default_half_time_duration",
        "grid_anchor",
        "referees_per_match",
        "autoplace_enabled",
    ):
        setattr(new, name, getattr(old, name))
    new.save()

    _copy_field_types(source, target, report)
    leagues = _copy_leagues(source, target, report)
    stages = _copy_stages(leagues, report)
    _copy_series_meta(source, target, stages)
    _copy_rescue(source, target, leagues, report)
    tables = _copy_tables(source, target, leagues, shift, report)
    _copy_blocks(source, target, leagues, tables, shift, report)
    _copy_inspection(source, target, leagues, report)
    _copy_interviews(source, target, leagues, report)
    _copy_mail_texts(source, target, report)
    _copy_privacy_notice(source, target, report)
    _copy_form_texts(source, target, report)
    _copy_checkin_points(source, target, shift, report)
    roles = _copy_roles(source, target, leagues, report)
    _copy_accommodation(source, target, roles, report)
    _copy_qualifications(source, target, roles, report)
    _copy_badge_kinds(source, target, report)
    _copy_standings_template(source, target, report)
    return report


def _copy_field_types(source, target, report) -> None:
    """Replace the new tournament's automatic catalog with the source's edited catalog."""
    rows = list(source.field_types.all())
    target.field_types.exclude(code__in=[row.code for row in rows]).delete()
    for row in rows:
        FieldType.objects.update_or_create(
            tournament=target,
            code=row.code,
            defaults={"name": row.name, "group": row.group, "order": row.order},
        )
        report.add("field types")


def _copy_leagues(source, target, report) -> dict:
    leagues = {}
    for league in source.leagues.order_by("order", "id"):
        # The published final ranking is a result of the source: its places name the source's teams.
        # The deadline for new documents is a date of the source's year.
        values = _values(
            league,
            skip={
                "tournament",
                "final_ranking_published_at",
                "final_ranking_published_places",
                "document_deadline",
                "document_deadline_zone",
            },
        )
        copy = League.objects.create(tournament=target, **values)
        leagues[league.pk] = copy
        report.add("leagues")
        override = LeagueScheduleOverrides.objects.filter(league=league).first()
        if override is not None:
            LeagueScheduleOverrides.objects.create(
                league=copy,
                match_duration=override.match_duration,
                grid_anchor=override.grid_anchor,
            )
    return leagues


def _copy_series_meta(source, target, stages) -> None:
    """The wizard's per-stage memory (a group phase's group count, how a stage takes its
    teams), moved onto the copied stages' ids, so a copied group phase is still one."""
    from core.setup import wizard

    meta = wizard.series_meta(source)
    mapped = {
        str(stages[int(old)].pk): dict(info)
        for old, info in meta.items()
        if old.isdigit() and int(old) in stages and isinstance(info, dict)
    }
    if mapped:
        wizard.save_series_meta(target, mapped)


def _copy_stages(leagues, report) -> dict:
    """Soccer stages, in order, with their configs; seed links are remapped to the copies."""
    stages = {}
    sources = Stage.objects.filter(league__in=list(leagues), league_app="soccer").order_by(
        "league_id", "order"
    )
    for stage in sources:
        stages[stage.pk] = Stage.objects.create(
            league=leagues[stage.league_id],
            name=stage.name,
            order=stage.order,
            league_app=stage.league_app,
            stage_type=stage.stage_type,
        )
        report.add("stages")
    for config in SoccerStageConfig.objects.filter(stage__in=list(stages)):
        values = _values(config, skip={"stage", "seed_source_stage", "auto_seeded_at"})
        values.pop("stage_id", None)
        values.pop("seed_source_stage_id", None)
        SoccerStageConfig.objects.create(
            stage=stages[config.stage_id],
            seed_source_stage=stages.get(config.seed_source_stage_id),
            **values,
        )
    return stages


def _copy_rescue(source, target, leagues, report) -> None:
    rule_pairs = []
    for config in RescueLeagueConfig.objects.filter(league__in=list(leagues)):
        copy = leagues[config.league_id]
        provision_rescue_league(copy, config.subleague)
        # The stages added from the league page (the Technical Challenge) come along too.
        for stage in config.league.stages.filter(stage_type__in=[t for t, _name in ADDABLE_STAGES]):
            if not copy.stages.filter(name=stage.name).exists():
                Stage.objects.create(
                    league=copy,
                    name=stage.name,
                    league_app=stage.league_app,
                    stage_type=stage.stage_type,
                    order=copy.stages.count() + 1,  # after the provisioned Main competition
                )
        twins = {s.name: s for s in copy.stages.all()}
        rule_pairs.append((config.league, copy))
        for ranking in RescueRankingConfig.objects.filter(stage__league=config.league):
            twin = twins.get(ranking.stage.name)
            if twin is not None and not hasattr(twin, "rescue_ranking_config"):
                RescueRankingConfig.objects.create(
                    stage=twin,
                    count_mode=ranking.count_mode,
                    best_n=ranking.best_n,
                )
        for row in RescueRound.objects.filter(stage__league=config.league).select_related("stage"):
            twin = twins.get(row.stage.name)
            if twin is not None:
                RescueRound.objects.get_or_create(
                    stage=twin, name=row.name, defaults={"slot_minutes": row.slot_minutes}
                )
                report.add("rescue rounds")
        publishing = RescuePublishing.objects.filter(league=config.league).first()
        if publishing is not None:
            RescuePublishing.objects.create(
                league=copy,
                score_display=publishing.score_display,
                rerun_rule=publishing.rerun_rule,
            )
    copy_rescue_stage_rules(rule_pairs)


def _copy_tables(source, target, leagues, shift, report) -> dict:
    tables = {}
    dropped = 0
    for table in source.fields.prefetch_related("leagues", "availability", "hours_days"):
        values = _values(table, skip={"tournament"})
        values.pop("tournament_id", None)
        copy = Field.objects.create(tournament=target, **values)
        tables[table.pk] = copy
        copy.leagues.set([leagues[lg.pk] for lg in table.leagues.all() if lg.pk in leagues])
        report.add(
            {Field.Group.RESCUE: "rescue fields", Field.Group.ROOM: "rooms"}.get(
                table.group, "fields"
            )
        )
        for window in table.availability.all():
            date = shift(window.date)
            if date is None:
                dropped += 1
                continue
            FieldAvailability.objects.create(
                field=copy, date=date, starts_at=window.starts_at, ends_at=window.ends_at
            )
            report.add("field hours")
        # The days whose hours were decided (a decided day without windows is a closed day).
        for mark in table.hours_days.all():
            date = shift(mark.date)
            if date is not None:
                FieldHoursDay.objects.get_or_create(field=copy, date=date)
    if dropped:
        report.dropped.append(
            _("%(count)s field window(s) on days the new tournament does not have")
            % {"count": dropped}
        )
    return tables


def _copy_blocks(source, target, leagues, tables, shift, report) -> None:
    """Copy the venue-level events (breaks, ceremonies, lunch, blocked periods) onto the new days.

    An event keeps its time of day and its scope; one limited to leagues that are not copied is
    left out, because it would turn into a whole-competition event. Events of single teams are
    never copied (the teams are not).
    """
    dropped = 0
    dropped_leagues = 0
    dropped_people = 0
    directory = audience.Directory(target)
    src_tz = zoneinfo.ZoneInfo(source.timezone)
    dst_tz = zoneinfo.ZoneInfo(target.timezone)
    kinds = VENUE_KINDS | {TeamEvent.Kind.CEREMONY, TeamEvent.Kind.AWARD, TeamEvent.Kind.BRIEFING}
    for event in source.team_events.filter(kind__in=kinds).prefetch_related(
        "leagues", "teams", "fields", "staff_referees", "staff_users"
    ):
        rule = deepcopy(audience_readers.effective(event))
        if event.teams.exists() or any(sec.get("teams") for sec in rule.get("sections", ())):
            continue
        start = event.starts_at.astimezone(src_tz)
        end = event.ends_at.astimezone(src_tz)
        date = shift(start.date())
        if date is None:
            dropped += 1
            continue
        old_leagues = {pk for sec in rule.get("sections", ()) for pk in sec.get("leagues", ())}
        sections = []
        for section in rule.get("sections", ()):
            section["leagues"] = [
                leagues[pk].pk for pk in section.get("leagues", ()) if pk in leagues
            ]
            section.pop("people", None)
            if section.get("all") or section["leagues"]:
                sections.append(section)
        rule["sections"], rule["people"] = sections, []
        if not (rule.get("everyone") or rule.get("disciplines") or sections):
            # Removing the only scope must not turn it into an everyone event.
            if old_leagues:
                dropped_leagues += 1
            else:
                dropped_people += 1
            continue
        columns = audience_readers.scope_columns(rule, directory)
        values = _values(
            event,
            skip={
                "tournament",
                "starts_at",
                "ends_at",
                "custom_start",
                "field",
                "external_ref",
                "series",
                "published_at",
                "published_snapshot",
            },
            audience=rule,
            disciplines=",".join(columns["disciplines"]),
        )
        values.pop("tournament_id", None)
        values.pop("field_id", None)
        shift_days = date - start.date()
        copy = TeamEvent.objects.create(
            tournament=target,
            starts_at=datetime.datetime.combine(date, start.time(), tzinfo=dst_tz),
            ends_at=datetime.datetime.combine(end.date() + shift_days, end.time(), tzinfo=dst_tz),
            custom_start=(
                datetime.datetime.combine(
                    event.custom_start.astimezone(src_tz).date() + shift_days,
                    event.custom_start.astimezone(src_tz).time(),
                    tzinfo=dst_tz,
                )
                if event.custom_start
                else None
            ),
            **values,
        )
        copy.leagues.set(columns["league_ids"])
        copy.fields.set([tables[pk] for pk in event.field_ids if pk in tables])
        report.add("avoid items")
    if dropped:
        report.dropped.append(
            _("%(count)s calendar item block(s) on days the new tournament does not have")
            % {"count": dropped}
        )
    if dropped_leagues:
        report.dropped.append(
            _("%(count)s calendar item block(s) of leagues that are not copied")
            % {"count": dropped_leagues}
        )
    if dropped_people:
        report.dropped.append(
            _("%(count)s calendar item block(s) with only named people") % {"count": dropped_people}
        )


def _copy_inspection(source, target, leagues, report) -> None:
    """Robots per team, inspection points and the checklists the points use (each checklist
    once, with its items; versions are not copied: the new tournament has recorded nothing)."""
    copies: dict[int, ChecklistTemplate] = {}
    for profile in LeagueInspection.objects.filter(league__in=list(leagues)):
        LeagueInspection.objects.create(
            league=leagues[profile.league_id],
            robots_per_team=profile.robots_per_team,
            on_missing=profile.on_missing,
        )
        report.add("inspection profiles")
    for point in InspectionPoint.objects.filter(league__in=list(leagues), active=True).order_by(
        "league_id", "order", "pk"
    ):
        if point.checklist_id not in copies:
            original = point.checklist
            copy = copy_checklist(
                original,
                target,
                original.name,
                link=original.source,
                archived=original.archived,
            )
            copies[point.checklist_id] = copy
            report.add("checklists")
        InspectionPoint.objects.create(
            **_values(
                point,
                skip={"league", "checklist"},
                league_id=leagues[point.league_id].pk,
                checklist_id=copies[point.checklist_id].pk,
            )
        )
        report.add("inspection points")


def _copy_interviews(source, target, leagues, report) -> None:
    """The tournament's interview templates and each league's interview with its settings and
    rubric. Never assignments, scores or comments."""
    templates: dict[int, InterviewTemplate] = {}
    for template in InterviewTemplate.objects.filter(tournament=source).order_by("pk"):
        templates[template.pk] = InterviewTemplate.objects.create(
            **_values(template, tournament_id=target.pk)
        )
        report.add("interview templates")
    for interview in Interview.objects.filter(league__in=list(leagues)).order_by("pk"):
        copy = Interview.objects.create(
            **_values(
                interview,
                skip={"league", "template"},
                league_id=leagues[interview.league_id].pk,
                template=templates.get(interview.template_id),
            )
        )
        sync_interview_rubric(copy, rubric_payload(interview))
        report.add("interviews")


def _copy_mail_texts(source, target, report) -> None:
    """The tournament's saved mail texts (one per purpose, glossary "Outgoing mails"), so the next
    event opens the same document reminder text. Sent mail is never copied."""
    for text in MailTemplate.objects.filter(tournament=source).exclude(purpose="").order_by("pk"):
        MailTemplate.objects.create(**_values(text, tournament_id=target.pk))
        report.add("message text")


def _copy_privacy_notice(source, target, report) -> None:
    """The source's own privacy notice text (its latest), saved as the target's own text, which
    its organizers can change. None while the source shows the site's notice: then so does the
    target. Earlier texts and who confirmed them stay with the source."""
    own = own_notice(source)
    if own.body and save_notice(target, own.body, by=None, translations=own.translations):
        report.add("privacy notice")


def _copy_form_texts(source, target, report) -> None:
    """The texts of the volunteer form that the source's organizers changed."""
    for text in source.form_texts.all():
        FormText.objects.create(**_values(text, tournament_id=target.pk))
        report.add("volunteer form text")  # not translated: a key


def _copy_checkin_points(source, target, shift, report) -> None:
    """The source's check-in points, never who was checked in. A point on a day the target does
    not have is on any day."""
    for point in source.checkin_points.all():
        CheckinPoint.objects.create(
            **_values(point, tournament_id=target.pk, day=shift(point.day) if point.day else None)
        )
        report.add("check-in points")


def _copy_artwork_file(source_file, target_file, stem: str) -> bool:
    """``source_file``'s content as a new file of ``target_file`` (named by ``stem``, ``artwork``
    or ``original``, as the upload paths expect); False when the source file is missing."""
    if not source_file:
        return True
    try:
        with source_file.storage.open(source_file.name, "rb") as handle:
            suffix = PurePosixPath(source_file.name).suffix
            target_file.save(f"{stem}{suffix}", File(handle), save=False)
    except FileNotFoundError:
        return False
    return True


def _copy_badge_kinds(source, target, report) -> None:
    """The badge kinds: names, colours, order and artwork. A built-in kind, which the target
    has already, is matched by key and takes the source's look; the others are added. Names are
    unique per tournament (case-insensitive), so a kind is saved once no other kind of the
    target holds its name (``_save_kinds``)."""
    badge_kinds.ensure(target)
    existing = {kind.key: kind for kind in BadgeKind.objects.filter(tournament=target)}
    holders = {kind.name.lower(): key for key, kind in existing.items()}
    kinds = BadgeKind.objects.filter(tournament=source).order_by("-built_in", "order", "pk")
    copies = []
    for kind in kinds:
        copy = existing.get(kind.key) or BadgeKind(
            tournament=target, key=kind.key, built_in=kind.built_in
        )
        copy.name, copy.colour, copy.order = kind.name, kind.colour, kind.order
        copy.artwork_name = kind.artwork_name
        if not (
            _copy_artwork_file(kind.artwork, copy.artwork, "artwork")
            and _copy_artwork_file(kind.artwork_original, copy.artwork_original, "original")
        ):
            if copy.artwork:
                copy.artwork.delete(save=False)
            copy.artwork = copy.artwork_original = copy.artwork_name = ""
            report.dropped.append(
                _("the artwork of the badge kind %(name)s (file missing)") % {"name": kind.name}
            )
        copies.append(copy)
    _save_kinds(copies, holders, report)


def _save_kinds(copies, holders, report) -> None:
    """Save ``copies`` in an order that never gives two kinds of the target one name. Kinds
    whose names the source swapped wait on each other: one of them is parked under its key
    first. A name held by a target kind the source does not have is dropped and reported.
    ``holders`` maps each lower-cased name in the target to the key of the kind holding it."""
    pending = {copy.key: copy for copy in copies}

    def save(copy, name):
        holders.pop(next((n for n, key in holders.items() if key == copy.key), None), None)
        copy.name, holders[name.lower()] = name, copy.key
        copy.save()

    while pending:
        blocked = {key: holders.get(copy.name.lower(), key) for key, copy in pending.items()}
        ready = [key for key, holder in blocked.items() if holder == key]
        for key in ready:
            copy = pending.pop(key)
            save(copy, copy.name)
            report.add("badge kinds")
        if ready:
            continue
        key, holder = next(iter(blocked.items()))
        if holder in pending:
            name, park = pending[holder].name, f"~{holder}"
            while park.lower() in holders:
                park = f"~{park}"
            save(pending[holder], park)
            pending[holder].name = name
        else:
            report.dropped.append(
                _("the badge kind %(name)s (name taken)") % {"name": pending.pop(key).name}
            )


def _copy_standings_template(source, target, report) -> None:
    """The standings template: its artwork, original PDF and table area."""
    saved = StandingsTemplate.objects.filter(tournament=source).first()
    if saved is None:
        return
    copy = StandingsTemplate(
        tournament=target, filename=saved.filename, digest=saved.digest, box=deepcopy(saved.box)
    )
    if not (
        _copy_artwork_file(saved.background, copy.background, "artwork")
        and _copy_artwork_file(saved.original, copy.original, "original")
    ):
        if copy.background:
            copy.background.delete(save=False)
        report.dropped.append(_("the standings template (file missing)"))
        return
    copy.save()
    report.add("standings template")


def _copy_roles(source, target, leagues, report) -> dict[int, Role]:
    """The role list, never who holds a role. A role the target has already (a built-in role,
    made with the tournament) keeps the target's default choice, made on the create form. A
    built-in role is the target's role carrying the same permission set, or its general
    referee role, whatever either is named; it takes the source role's description and its
    beds_loc_only and whether the volunteer form offers it. Returns each source role's pk -> the target's role."""
    defaults = set(source.default_roles.values_list("pk", flat=True))
    roles = {}
    for role in source.roles.order_by("pk"):
        builtin = None
        if role.permission:
            builtin = target.roles.filter(permission=role.permission).first()
        elif role.is_referee and role.league_id is None:
            builtin = target.roles.filter(is_referee=True, league=None).first()
        if builtin is not None:
            if role.description:
                builtin.description = role.description
            # The name stays the target's, so a translation of another name does not fit it.
            builtin.translations = {
                language: {
                    field: deepcopy(entry)
                    for field, entry in texts.items()
                    if field != "name" or builtin.name == role.name
                }
                for language, texts in role.translations.items()
            }
            builtin.beds_loc_only = role.beds_loc_only
            builtin.on_volunteer_form = role.on_volunteer_form
            builtin.save(
                update_fields=["description", "translations", "beds_loc_only", "on_volunteer_form"]
            )
            roles[role.pk] = builtin
            continue
        copy, created = Role.objects.get_or_create(
            tournament=target,
            league=leagues.get(role.league_id),
            name=role.name,
            defaults={
                "sport": role.sport,
                "position": role.position,
                "permission": role.permission,
                "is_referee": role.is_referee,
                "description": role.description,
                "translations": deepcopy(role.translations),
                "beds_loc_only": role.beds_loc_only,
                "on_volunteer_form": role.on_volunteer_form,
            },
        )
        roles[role.pk] = copy
        if created:
            report.add("roles")
            if role.pk in defaults:
                target.default_roles.add(copy)
    return roles


def _copy_accommodation(source, target, roles, report) -> None:
    """The accommodation blocks (name, beds, the default, which is inside which) and which copied
    role uses which; never a request."""
    blocks = {}
    source_blocks = list(AccommodationBlock.objects.filter(tournament=source).order_by("pk"))
    for block in source_blocks:
        blocks[block.pk] = AccommodationBlock.objects.create(
            tournament=target,
            name=block.name,
            translations=deepcopy(block.translations),
            beds=block.beds,
            is_default=block.is_default,
        )
    if not blocks:
        return
    for block in source_blocks:
        if block.parent_id is not None:
            copy = blocks[block.pk]
            copy.parent = blocks[block.parent_id]
            copy.save(update_fields=["parent"])
    report.add("accommodation blocks", len(blocks))
    for role in source.roles.filter(accommodation_block__isnull=False).order_by("pk"):
        copy = roles.get(role.pk)
        if copy is not None and copy.accommodation_block_id is None:
            copy.accommodation_block = blocks[role.accommodation_block_id]
            copy.save(update_fields=["accommodation_block"])


def _copy_qualifications(source, target, roles, report) -> None:
    """The qualifications and what each role asks for, never anyone's values. A built-in
    (Age, English) is the target's own; a custom one with the same name already there is kept as
    it is. A new tournament gets its built-ins on save, but one loaded from a fixture skips that
    hook (a raw save), so they are made here if missing."""
    ensure_builtin_qualifications(target)
    qualifications = {}
    for qualification in source.qualifications.order_by("pk"):
        if qualification.person_field:
            qualifications[qualification.pk] = target.qualifications.get(
                person_field=qualification.person_field
            )
            continue
        copy, created = Qualification.objects.get_or_create(
            tournament=target,
            name=qualification.name,
            defaults={
                "translations": deepcopy(qualification.translations),
                "kind": qualification.kind,
                "levels": list(qualification.levels),
                "position": qualification.position,
            },
        )
        qualifications[qualification.pk] = copy
        if created:
            report.add("qualifications")
    requirements = RoleRequirement.objects.filter(role__tournament=source).order_by("pk")
    for requirement in requirements:
        _row, created = RoleRequirement.objects.get_or_create(
            role=roles[requirement.role_id],
            qualification=qualifications[requirement.qualification_id],
            defaults={"minimum": requirement.minimum},
        )
        if created:
            report.add("role requirements")
