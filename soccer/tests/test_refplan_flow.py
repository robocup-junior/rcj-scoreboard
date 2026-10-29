"""#382 S4: snapshot, draft, preview and apply against the database."""

import datetime
import zoneinfo
from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.urls import reverse

from core.archive import TournamentArchived
from core.models import EventBlock
from soccer.assignments import assign_referee
from soccer.models import Match, MatchReferee, RefereePlanDraft
from soccer.refplan.apply import MovesNeedConfirmation, apply_draft
from soccer.refplan.snapshot import build_snapshot
from soccer.refplan.solve import PlanBusy, one_solve_at_a_time, run_plan
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    SoccerStageConfigFactory,
)

pytestmark = pytest.mark.django_db

FILL, REPLAN = RefereePlanDraft.Mode.FILL, RefereePlanDraft.Mode.REPLAN


@pytest.fixture
def world(tournament, league, stage):
    SoccerStageConfigFactory(stage=stage)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

    class World:
        pass

    w = World()
    w.tournament, w.league, w.stage, w.day = tournament, league, stage, day
    w.scope = {"kind": "stage", "stage_id": stage.pk}

    def match(index, **extra):
        return MatchFactory(
            stage=stage,
            scheduled_start=day + datetime.timedelta(minutes=30 * index),
            duration=datetime.timedelta(minutes=25),
            **extra,
        )

    def referee(grade=None, available=True, **extra):
        ref = RefereeFactory(
            tournament=tournament,
            experience_level=None if grade is None else Decimal(str(grade)),
            **extra,
        )
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        if not available:  # a window that does not cover the matches (the factory adds none)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day - datetime.timedelta(hours=5),
                ends_at=day - datetime.timedelta(hours=4),
            )
        else:
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day - datetime.timedelta(hours=1),
                ends_at=day + datetime.timedelta(hours=9),
            )
        return ref

    w.match, w.referee = match, referee
    return w


def _rows(match):
    return {r.referee_id: r for r in MatchReferee.objects.filter(match=match)}


def test_the_plan_is_a_draft_and_writes_nothing_until_applied(world):
    match = world.match(0)
    ref = world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert draft.solver_status in ("OPTIMAL", "FEASIBLE")
    entry = draft.result["matches"][str(match.pk)]
    assert [a["referee"] for a in entry["add"]] == [ref.pk]
    assert entry["importance"] > 0 and entry["why"]
    assert not MatchReferee.objects.exists()


def test_apply_creates_the_rows_audited_with_the_actor_and_bumps_the_version(world, host):
    match = world.match(0)
    ref = world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    version = match.version
    outcome = apply_draft(draft, [match.pk], host)
    assert (outcome.created, outcome.deleted, outcome.applied) == (1, 0, [match.code])
    row = MatchReferee.objects.get(match=match, referee=ref)
    assert row.role == "main" and row.pinned is False
    entry = LogEntry.objects.get(
        content_type__model="matchreferee", object_pk=row.pk, action=LogEntry.Action.CREATE
    )
    assert entry.actor == host
    match.refresh_from_db()
    assert match.version == version + 1


def test_fill_never_touches_assigned_referees(world):
    match = world.match(0)
    kept = world.referee(1)
    MatchRefereeFactory(match=match, referee=kept)
    better = world.referee(4.5)
    world.referee(4.0)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    entry = draft.result["matches"][str(match.pk)]
    assert entry["remove"] == []
    assert kept.pk in [p["referee"] for p in entry["proposed"]]
    apply_draft(draft, [match.pk], None)
    assert kept.pk in _rows(match) and better.pk is not None


def test_replan_moves_unpinned_but_keeps_pinned_assignments(world, host):
    unpinned_match, pinned_match = world.match(0), world.match(1)
    gone, pinned_gone = world.referee(3), world.referee(3)
    MatchRefereeFactory(match=unpinned_match, referee=gone)
    MatchRefereeFactory(match=pinned_match, referee=pinned_gone, pinned=True)
    gone.availability.all().delete()  # neither can work any more
    pinned_gone.availability.all().delete()
    spare = world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, REPLAN, workers=1)
    first = draft.result["matches"][str(unpinned_match.pk)]
    second = draft.result["matches"][str(pinned_match.pk)]
    assert first["remove"] == [gone.pk] and [a["referee"] for a in first["add"]] == [spare.pk]
    assert second["remove"] == []
    assert draft.result["moves"] == 1
    with pytest.raises(MovesNeedConfirmation):
        apply_draft(draft, [unpinned_match.pk], host)
    assert gone.pk in _rows(unpinned_match)  # nothing happened
    outcome = apply_draft(draft, [unpinned_match.pk], host, confirm_moves=True)
    assert (outcome.created, outcome.deleted) == (1, 1)
    assert set(_rows(unpinned_match)) == {spare.pk}
    assert pinned_gone.pk in _rows(pinned_match)
    deleted = LogEntry.objects.filter(
        content_type__model="matchreferee", action=LogEntry.Action.DELETE
    )
    assert deleted.count() == 1 and deleted.get().actor == host


def test_a_match_changed_since_the_plan_is_refused_and_the_rest_applies(world, host):
    changed, untouched = world.match(0), world.match(1)
    world.referee(3.5)
    world.referee(3.4)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    other = world.referee(2)
    assign_referee(changed, other, actor=host)
    outcome = apply_draft(draft, [changed.pk, untouched.pk], host)
    assert outcome.applied == [untouched.code]
    assert [code for code, _ in outcome.refused] == [changed.code]
    assert set(_rows(changed)) == {other.pk}


def test_applying_the_same_draft_twice_makes_the_second_stale(world, host):
    match = world.match(0)
    world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert apply_draft(draft, [match.pk], host).applied == [match.code]
    second = apply_draft(draft, [match.pk], host)
    assert second.applied == [] and second.refused and MatchReferee.objects.count() == 1


def test_a_referee_who_became_unavailable_is_rechecked_and_refused(world, host):
    match = world.match(0)
    ref = world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    ref.availability.all().delete()
    outcome = apply_draft(draft, [match.pk], host)
    assert outcome.applied == [] and outcome.refused
    assert not MatchReferee.objects.exists()


def test_an_archived_tournament_refuses_the_apply_and_writes_nothing(world, host):
    match = world.match(0)
    world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    world.tournament.is_archived = True
    world.tournament.save()
    with pytest.raises(TournamentArchived):
        apply_draft(draft, [match.pk], host)
    assert not MatchReferee.objects.exists()


def test_conflicted_referees_are_never_proposed(world):
    match = world.match(0)
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()
    conflicted = world.referee(5, organizations=["ada  school"])
    free = world.referee(1)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert [a["referee"] for a in draft.result["matches"][str(match.pk)]["add"]] == [free.pk]
    assert conflicted.pk not in {
        a["referee"] for a in draft.result["matches"][str(match.pk)]["add"]
    }


def test_the_conflict_switch_is_respected(world):
    match = world.match(0)
    team = match.home_team
    team.organizations = ["Ada School"]
    team.save()
    world.referee(5, organizations=["Ada School"])
    template = world.tournament.schedule_template
    template.conflict_rule_organization = False
    template.save()
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert draft.result["matches"][str(match.pk)]["add"]


def test_an_understaffed_match_is_planned_short_with_a_warning(world):
    template = world.tournament.schedule_template
    template.referees_per_match = 2
    template.save()
    match = world.match(0)
    world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert draft.result["understaffed"] == [
        {"match": match.pk, "code": match.code, "have": 1, "need": 2}
    ]
    assert draft.result["matches"][str(match.pk)]["short"] == [1, 2]


def test_unrated_referees_are_called_out(world):
    world.match(0)
    world.referee(None)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert any("no experience level" in w for w in draft.result["warnings"])


def test_the_snapshot_reads_lunch_windows_and_the_staffing_limits(world):
    world.match(0)
    world.referee(3)
    EventBlock.objects.create(
        tournament=world.tournament,
        name="Lunch",
        date=world.day.date(),
        starts_at=datetime.time(12),
        ends_at=datetime.time(13),
        kind=EventBlock.Kind.LUNCH,
    )
    snapshot = build_snapshot(world.tournament, world.scope, FILL)
    assert len(snapshot.input.lunch) == 1
    [m] = snapshot.input.matches
    assert (m.min_refs, m.max_refs) == (1, 2)


def test_only_the_last_five_drafts_are_kept(world):
    world.match(0)
    world.referee(3)
    for _ in range(7):
        run_plan(world.tournament, world.scope, FILL, workers=1)
    assert RefereePlanDraft.objects.filter(tournament=world.tournament).count() == 5


@pytest.mark.skipif(connection.vendor != "postgresql", reason="advisory locks are PostgreSQL's")
def test_a_second_concurrent_solve_is_refused():
    other = connection.copy()
    with other.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(382, 99)")
    try:
        with pytest.raises(PlanBusy), one_solve_at_a_time(99):
            pass
    finally:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(382, 99)")


# --- the pages ---------------------------------------------------------------------------


def _url(name, tournament, **kwargs):
    return reverse(f"soccer:{name}", kwargs={"slug": tournament.slug, **kwargs})


def test_a_host_runs_previews_and_applies_a_plan(host_client, world):
    match = world.match(0)
    world.referee(3.5)
    page = host_client.get(_url("referee_plan", world.tournament))
    assert page.status_code == 200
    response = host_client.post(
        _url("referee_plan", world.tournament),
        {"scope": "stage", "stage": world.stage.pk, "mode": "fill"},
    )
    assert response.status_code == 302
    draft = RefereePlanDraft.objects.get()
    preview = host_client.get(response["Location"])
    assert match.code in preview.content.decode()
    assert not MatchReferee.objects.exists()
    applied = host_client.post(
        _url("referee_plan_apply", world.tournament, draft_pk=draft.pk), {"match": match.pk}
    )
    assert applied.status_code == 302
    assert MatchReferee.objects.filter(match=match).count() == 1


def test_the_replan_page_asks_before_moving_referees(host_client, world):
    match = world.match(0)
    gone = world.referee(3)
    MatchRefereeFactory(match=match, referee=gone)
    gone.availability.all().delete()
    world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, REPLAN, workers=1)
    url = _url("referee_plan_apply", world.tournament, draft_pk=draft.pk)
    host_client.post(url, {"match": match.pk})
    assert gone.pk in _rows(match)
    host_client.post(url, {"match": match.pk, "confirm_moves": "on"})
    assert gone.pk not in _rows(match)


def test_a_form_without_a_chosen_day_is_refused(host_client, world):
    response = host_client.post(
        _url("referee_plan", world.tournament), {"scope": "day", "mode": "fill"}
    )
    assert response.status_code == 400
    assert not RefereePlanDraft.objects.exists()


def test_a_scorer_cannot_plan_or_apply(scorer_client, world):
    match = world.match(0)
    world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert scorer_client.get(_url("referee_plan", world.tournament)).status_code == 403
    response = scorer_client.post(
        _url("referee_plan_apply", world.tournament, draft_pk=draft.pk), {"match": match.pk}
    )
    assert response.status_code == 403
    assert not MatchReferee.objects.exists()


def test_the_page_says_so_when_the_solver_is_switched_off(host_client, world, settings):
    settings.REFEREE_SOLVER_ENABLED = False
    page = host_client.get(_url("referee_plan", world.tournament))
    assert "switched off" in page.content.decode()
    response = host_client.post(
        _url("referee_plan", world.tournament),
        {"scope": "stage", "stage": world.stage.pk, "mode": "fill"},
    )
    assert response.status_code == 503
    assert Match.objects.filter(pk=world.match(0).pk).exists()


def test_the_solver_reads_the_one_importance_value(world):
    """Standings and the hand-set value reach the model; it is soccer.importance's value."""
    from core.tests.factories import StageEntryFactory, TeamFactory
    from soccer.importance import DECISIVE_SCORE
    from soccer.models import SoccerStageConfig
    from soccer.tests.factories import report_match

    config = SoccerStageConfig.objects.get(stage=world.stage)
    config.num_qualifiers = 2
    config.save()
    teams = [TeamFactory(league=world.league) for _ in range(4)]
    for team in teams:
        StageEntryFactory(stage=world.stage, team=team)
    for i, (a, b) in enumerate([(0, 1), (0, 2), (1, 3), (2, 3)]):  # A 6, B 3, C 3, D 0
        report_match(MatchFactory(stage=world.stage, home_team=teams[a], away_team=teams[b]), 1, 0)
    cut = world.match(0, home_team=teams[0], away_team=teams[3])
    set_by_hand = world.match(1, home_team=teams[1], away_team=teams[2], importance_override=0.1)
    infos = build_snapshot(world.tournament, world.scope, FILL).infos
    assert infos[cut.pk].importance == DECISIVE_SCORE
    assert infos[set_by_hand.pk].importance == 0.1
    assert infos[set_by_hand.pk].why == "set by hand"
