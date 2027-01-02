"""The stage fixtures page: its step cards, team list, fixture cards and the checks before Continue.

One page per soccer stage (``tournament:entry_list``): step cards (Teams, Fixtures, Placement,
Continue), a Teams list, the fixtures box with Generate, and the calendar component embedded
with this stage's matches in front and everyone else's faded. It reuses the services that
already exist: the proposal and its hand edits (``soccer.fixtures``, ``fixture_preview``), the
generation plan (``soccer.views.fixtures.build_plan``), auto-place (its confirm page) and the
calendar's moves. This module only reads and arranges; it writes nothing.

Publishing (step 8) adds its lines to the Continue checks through ``EXTRA_CHECKS``: matches that
are still internal, and published matches with unpublished changes.
"""

from __future__ import annotations

import zoneinfo
from collections.abc import Callable
from dataclasses import dataclass, field

from django.urls import reverse
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from core.models import Stage, StageEntry
from core.roles import Cap
from core.web.actions import stage_url
from soccer.fixtures.edits import moved_seats
from soccer.models import Match
from soccer.publish.snapshot import CHANGED
from soccer.schedule import problems as schedule_problems
from soccer.stages.sections import sections as _sections


def _internal_matches(stage: Stage, matches: list[Match]) -> list[str]:
    n = sum(1 for m in matches if not m.is_published and m.status != Match.Status.CANCELLED)
    text = ngettext(
        "%(count)s match is still internal (teams cannot see them).",
        "%(count)s matches are still internal (teams cannot see them).",
        n,
    )
    return [text % {"count": n}] if n else []


def _unpublished_changes(stage: Stage, matches: list[Match]) -> list[str]:
    n = sum(1 for m in matches if m.is_published and m.publish_state == CHANGED)
    text = ngettext(
        "%(count)s match has changes not published.",
        "%(count)s matches have changes not published.",
        n,
    )
    return [text % {"count": n}] if n else []


#: ``(stage, matches) -> [text]``: further things Continue should mention.
EXTRA_CHECKS: list[Callable[[Stage, list[Match]], list[str]]] = [
    _internal_matches,
    _unpublished_changes,
]


def next_destination(stage: Stage) -> tuple[str, str]:
    """``(label, url)`` of where Continue leads: the next stage's fixtures page, and after the
    last stage the league page (decided 2026-11-04)."""
    following = (
        Stage.objects.filter(league=stage.league, order__gt=stage.order).order_by("order").first()
    )
    if following is not None:
        return following.name, stage_url(following, "tournament:entry_list")
    league = stage.league
    return league.name, reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def stage_matches(stage: Stage) -> list[Match]:
    """The stage's matches that are played (byes left out), in bracket and round order."""
    return list(
        Match.objects.filter(stage=stage, is_bye=False)
        .select_related("stage_round", "home_team", "away_team", "field")
        .order_by("sequence", "id")
    )


def has_empty_slot(match: Match) -> bool:
    """A side with neither a team nor a placeholder ("Winner SF1") waiting for one."""
    return (match.home_team_id is None and not match.home_placeholder) or (
        match.away_team_id is None and not match.away_placeholder
    )


def continue_checks(stage: Stage, matches: list[Match] | None = None) -> list[str]:
    """Everything that can reasonably be checked before leaving: sentences, empty when all is as
    it should be. The host may still continue; nothing here blocks."""
    matches = stage_matches(stage) if matches is None else matches
    found: list[str] = []
    if not matches:
        found.append(_("No fixtures have been generated for this stage yet."))
    unplaced = sum(1 for m in matches if m.is_unscheduled)
    if unplaced:
        text = ngettext(
            "%(count)s match is not scheduled on the calendar yet.",
            "%(count)s matches are not scheduled on the calendar yet.",
            unplaced,
        )
        found.append(text % {"count": unplaced})
    empty = sum(1 for m in matches if has_empty_slot(m))
    if empty:
        text = ngettext(
            "%(count)s fixture has an empty slot.", "%(count)s fixtures have an empty slot.", empty
        )
        found.append(text % {"count": empty})
    problems = [
        p for p in schedule_problems.detect(stage.league.tournament) if p.match.stage_id == stage.pk
    ]
    errors = sum(1 for p in problems if p.severity == "error")
    warnings = len(problems) - errors
    if errors:
        text = ngettext(
            "%(count)s scheduling clash is still open "
            "(a team, field or referee twice, or a time outside the hours).",
            "%(count)s scheduling clashes are still open "
            "(a team, field or referee twice, or a time outside the hours).",
            errors,
        )
        found.append(text % {"count": errors})
    if warnings:
        text = ngettext(
            "%(count)s scheduling warning is left.",
            "%(count)s scheduling warnings are left.",
            warnings,
        )
        found.append(text % {"count": warnings})
    for check in EXTRA_CHECKS:
        found.extend(check(stage, matches))
    return found


@dataclass
class TeamRow:
    team: object
    checked: bool
    state: str  # "seated" | "benched" | "outside" | "withdrawn" | "locked"
    note: str = ""  # "in M3", "waiting", "withdrawn"...
    base: bool = False  # on the stage's roster (an entry), not brought in
    withdraw_url: str = ""


@dataclass
class FixturesPage:
    """What ``stage_entry/_fixtures_page.html`` renders."""

    steps: list[dict] = field(default_factory=list)
    teams: list[TeamRow] = field(default_factory=list)
    editable: bool = False  # a proposal exists and the caller may schedule
    can_try_generate: bool = False  # the Generate button is shown (disabled if it cannot run)
    can_generate: bool = False
    generated: bool = False
    plan: object = None
    preview: object = None
    sections: list = field(default_factory=list)  # proposal rows, or the generated matches
    edits: dict = field(default_factory=dict)
    next_label: str = ""
    next_url: str = ""
    checks: list[str] = field(default_factory=list)
    unplaced: int = 0
    placed: int = 0
    total: int = 0
    empty_slots: int = 0
    calendar: dict = field(default_factory=dict)
    calendar_html: str = ""  # the rendered calendar component (set by the view)


def _first_codes(rows) -> dict[int, str]:
    """Team id -> the first match code it plays in the proposal."""
    out: dict[int, str] = {}
    for row in rows:
        for key in ("home_id", "away_id"):
            if row[key] and row[key] not in out:
                out[row[key]] = row["code"]
    return out


def _plays_in(code: str | None) -> str:
    """A team's note: the first match it plays in."""
    return _("in %(match)s") % {"match": code} if code else _("in a fixture")


def _team_rows(stage, preview, entries, matches, *, withdraw_link: bool) -> list[TeamRow]:
    # Only an active entry of this stage can be withdrawn (tournament:entry_withdraw).
    active = {e.team_id: e.pk for e in entries if e.status == StageEntry.Status.ACTIVE}

    def withdraw_url(team):
        if not withdraw_link or team.pk not in active:
            return ""
        return reverse(
            "tournament:entry_withdraw",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
                "eid": active[team.pk],
            },
        )

    rows: list[TeamRow] = []
    if preview is not None:
        benched = {t.pk for t in preview.review.benched}
        brought = {t.pk for t in preview.review.brought}
        codes = _first_codes(preview.rows())
        for team, _benched in preview.bench_rows:
            if team.pk in benched:
                note = pgettext("team in a stage", "left out")
                rows.append(TeamRow(team, False, "benched", note, True, withdraw_url(team)))
            else:
                note = _plays_in(codes.get(team.pk))
                rows.append(TeamRow(team, True, "seated", note, True, withdraw_url(team)))
        for team in preview.review.brought:
            note = _plays_in(codes.get(team.pk))
            rows.append(TeamRow(team, True, "seated", note, False, withdraw_url(team)))
        withdrawn = {e.team_id for e in entries if e.status == StageEntry.Status.WITHDRAWN}
        for team in preview.bring_candidates:
            if team.pk not in brought:
                note = (
                    pgettext("team in a stage", "withdrawn")
                    if team.pk in withdrawn
                    else _("not in this stage")
                )
                rows.append(TeamRow(team, False, "outside", note, False, withdraw_url(team)))
        return rows
    played: dict[int, str] = {}
    for m in matches:
        for team_id in (m.home_team_id, m.away_team_id):
            if team_id and team_id not in played:
                played[team_id] = m.code
    for entry in entries:
        if entry.status == StageEntry.Status.WITHDRAWN:
            note = pgettext("team in a stage", "withdrawn")
            rows.append(TeamRow(entry.team, False, "withdrawn", note, True))
            continue
        if entry.status == StageEntry.Status.ADVANCED:
            note = pgettext("team in a stage", "advanced")
        elif entry.status == StageEntry.Status.ELIMINATED:
            note = pgettext("team in a stage", "eliminated")
        elif entry.team_id in played:
            note = _plays_in(played[entry.team_id])
        else:
            note = pgettext("team in a stage", "waiting")
        rows.append(TeamRow(entry.team, True, "locked", note, True, withdraw_url(entry.team)))
    return rows


def _placement_label(match: Match, tz) -> str:
    if match.scheduled_start is None:
        return ""
    local = match.scheduled_start.astimezone(tz)
    when = date_format(local, "D H:i T")
    return f"{when} {match.field.name if match.field_id else ''}".strip()


def _match_sections(stage, matches, tz, *, can_move: bool) -> list[tuple[str, list[dict]]]:
    return [
        (
            title,
            [
                {
                    "id": m.pk,
                    "key": f"match:{m.pk}",
                    "code": m.code,
                    "home": m.home_label,
                    "away": m.away_label,
                    "home_empty": m.home_team_id is None and not m.home_placeholder,
                    "away_empty": m.away_team_id is None and not m.away_placeholder,
                    "status": m.status_label,
                    "placed": m.scheduled_start is not None,
                    "where": _placement_label(m, tz),
                    "movable": can_move and m.is_reschedulable,
                }
                for m in ms
            ],
        )
        for title, ms in _sections(stage, matches)
    ]


def _proposal_sections(preview) -> list[tuple[str, list[dict]]]:
    sections: dict[str, list[dict]] = {}
    for row in preview.rows():
        sections.setdefault(row["section"], []).append(row)
    return list(sections.items())


def _steps(page: FixturesPage) -> list[dict]:
    preview = page.preview
    playing = sum(1 for t in page.teams if t.checked)
    left_out = sum(1 for t in page.teams if t.state == "benched")
    if page.generated:
        fixtures = ngettext("%(count)s fixture", "%(count)s fixtures", page.total) % {
            "count": page.total
        }
        if page.empty_slots:
            empty = ngettext("%(count)s empty slot", "%(count)s empty slots", page.empty_slots)
            fixtures += ", " + empty % {"count": page.empty_slots}
        fixtures_state = "warn" if page.empty_slots else "done"
    elif preview is not None:
        n = preview.proposal.match_count
        text = ngettext("%(count)s fixture proposed", "%(count)s fixtures proposed", n)
        fixtures = text % {"count": n}
        fixtures_state = "todo"
    else:
        fixtures, fixtures_state = _("Not generated"), "todo"
    # A played match without a time is not one still to schedule (``Match.is_unscheduled``).
    scheduling = page.placed + page.unplaced
    if not page.total:
        placement, placement_state = _("Nothing to schedule yet"), "todo"
    elif not scheduling:
        placement, placement_state = _("Nothing to schedule"), "done"
    else:
        placement = _("%(placed)s of %(total)s scheduled") % {
            "placed": page.placed,
            "total": scheduling,
        }
        placement_state = "warn" if page.unplaced else "done"
    teams = ngettext("%(count)s team in", "%(count)s teams in", playing) % {"count": playing}
    if left_out:
        teams += ", " + _("%(count)s left out") % {"count": left_out}
    if page.checks:
        text = ngettext(
            "to %(name)s: %(count)s thing to check",
            "to %(name)s: %(count)s things to check",
            len(page.checks),
        )
        onward = text % {"name": page.next_label, "count": len(page.checks)}
    else:
        onward = _("to %(name)s") % {"name": page.next_label}
    return [
        {
            "key": "teams",
            "title": _("Teams"),
            "state": "done" if playing >= 2 else "todo",
            "text": teams,
            "href": "#fx-teams",
        },
        {
            "key": "fixtures",
            "title": _("Fixtures"),
            "state": fixtures_state,
            "text": fixtures,
            "href": "#fx-fixtures",
        },
        {
            "key": "placement",
            "title": _("Scheduling"),
            "state": placement_state,
            "text": placement,
            "href": "#fx-calendar",
        },
        {
            "key": "continue",
            "title": pgettext("button", "Continue"),
            "state": "warn" if page.checks else "done",
            "text": onward,
            "href": "#fx-continue",
        },
    ]


def build_page(view, plan, calendar_context) -> FixturesPage:
    """The page for ``view`` (a StageEntryListView); ``plan`` is ``fixtures.build_plan``'s."""
    stage = view.stage
    caps = view.staff.caps(view.league)
    tz = zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    matches = stage_matches(stage)
    entries = list(stage.entries.select_related("team").order_by("group", "seed", "id"))
    preview = plan.preview
    can_schedule = Cap.SCHEDULE_EDIT in caps
    page = FixturesPage(plan=plan, preview=preview, calendar=calendar_context)
    page.generated = bool(matches) and preview is None
    frozen = any(e.frozen_at for e in entries)
    page.editable = preview is not None and can_schedule and not frozen
    page.can_try_generate = can_schedule and not frozen and not page.generated
    page.can_generate = page.editable and plan.can_run
    page.teams = _team_rows(
        stage,
        preview if page.editable else None,
        entries,
        matches,
        withdraw_link=Cap.LEAGUE_CONFIGURE in caps,
    )
    if preview is not None:
        page.sections = _proposal_sections(preview)
        review = preview.review
        page.edits = {
            "bench": sorted(t.pk for t in review.benched),
            "bring": sorted(t.pk for t in review.brought),
            "seats": {seat.key: team.pk for seat, team in moved_seats(preview.proposal)},
        }
    else:
        page.sections = _match_sections(stage, matches, tz, can_move=can_schedule)
    page.total = len(matches)
    page.unplaced = sum(1 for m in matches if m.is_unscheduled)
    page.placed = sum(1 for m in matches if m.scheduled_start is not None)
    page.empty_slots = sum(1 for m in matches if has_empty_slot(m))
    page.next_label, page.next_url = next_destination(stage)
    page.checks = continue_checks(stage, matches)
    page.steps = _steps(page)
    return page
