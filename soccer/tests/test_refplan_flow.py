"""#382 S4: snapshot, draft, preview and apply against the database."""

import datetime
import re
import zoneinfo
from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.urls import reverse

from core.archive import TournamentArchived
from core.models import TeamEvent
from core.tests.factories import make_event_block
from core.tests.test_archive_under_lock_pg import race
from soccer.models import Match, MatchReferee, RefereePlanDraft
from soccer.referees.assignments import assign_referee
from soccer.refplan import solve
from soccer.refplan.apply import MovesNeedConfirmation, apply_draft
from soccer.refplan.snapshot import build_snapshot, default_plan_day
from soccer.refplan.solve import PlanBusy, PlanTooBig, one_solve_at_a_time, run_plan
from soccer.schedule.autoplace import autoplace_stage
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


@pytest.mark.parametrize("reverse_order", [False, True])
def test_refused_replacement_keeps_its_referee_busy_for_other_moves(world, host, reverse_order):
    from types import SimpleNamespace

    from soccer.refplan.snapshot import match_fingerprint

    first, overlapping, independent = world.match(0), world.match(0), world.match(2)
    retained, unavailable, spare = (world.referee(3) for _ in range(3))
    MatchRefereeFactory(match=first, referee=retained)
    proposed = [
        (first, [retained.pk], unavailable),
        (overlapping, [], retained),
        (independent, [], spare),
    ]
    draft = SimpleNamespace(
        tournament_id=world.tournament.pk,
        result={
            "matches": {
                str(match.pk): {
                    "code": match.code,
                    "fingerprint": match_fingerprint(match, list(_rows(match).values())),
                    "remove": removed,
                    "add": [{"referee": added.pk, "role": "main"}],
                }
                for match, removed, added in proposed
            }
        },
    )
    unavailable.availability.all().delete()
    selected = [match.pk for match, _, _ in proposed]
    if reverse_order:
        selected.reverse()

    outcome = apply_draft(draft, selected, host, confirm_moves=True)

    assert set(_rows(first)) == {retained.pk}
    assert not _rows(overlapping)
    assert set(_rows(independent)) == {spare.pk}
    assert outcome.applied == [independent.code]
    assert {code for code, _ in outcome.refused} == {first.code, overlapping.code}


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
    make_event_block(
        tournament=world.tournament,
        name="Lunch",
        date=world.day.date(),
        starts_at=datetime.time(12),
        ends_at=datetime.time(13),
        kind=TeamEvent.Kind.LUNCH,
    )
    snapshot = build_snapshot(world.tournament, world.scope, FILL)
    assert len(snapshot.input.lunch) == 1
    [m] = snapshot.input.matches
    assert (m.min_refs, m.max_refs) == (1, 2)


def test_v3_11_an_info_only_lunch_is_not_a_lunch_window_for_the_planner(world):
    world.match(0)
    world.referee(3)
    lunch = make_event_block(
        tournament=world.tournament,
        name="Lunch",
        date=world.day.date(),
        starts_at=datetime.time(12),
        ends_at=datetime.time(13),
        kind=TeamEvent.Kind.LUNCH,
    )
    lunch.scheduling = "info"
    lunch.save(update_fields=["scheduling"])
    assert build_snapshot(world.tournament, world.scope, FILL).input.lunch == []


def test_only_the_last_five_drafts_are_kept(world):
    world.match(0)
    world.referee(3)
    for _ in range(7):
        run_plan(world.tournament, world.scope, FILL, workers=1)
    assert RefereePlanDraft.objects.filter(tournament=world.tournament).count() == 5


PG_ONLY = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="advisory locks are PostgreSQL's"
)


@PG_ONLY
def test_a_second_concurrent_solve_is_refused():
    other = connection.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(382, 99)")
        try:
            with pytest.raises(PlanBusy), one_solve_at_a_time(99):
                pass
        finally:
            with other.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(382, 99)")
    finally:
        other.close()  # an open copy would be reported as a leak in whichever test runs next


@PG_ONLY
def test_the_solve_lock_is_released_after_a_normal_run_and_after_an_error():
    with one_solve_at_a_time(98):
        pass
    with one_solve_at_a_time(98):  # free again
        pass
    with pytest.raises(RuntimeError), one_solve_at_a_time(98):
        raise RuntimeError("the solver crashed")
    with one_solve_at_a_time(98):  # released by the error too
        pass


# --- apply against the other writers, on PostgreSQL ---------------------------------------
#
# The main thread plays the other writer: it holds the tournament lock (as assign_referee or
# auto-place does) and writes inside it. Apply, in a second thread, waits on the lock and must
# then see the committed state. The other direction runs apply in the main thread and the
# writer in the second one.


def _two_overlapping_matches_planned(world):
    first, second = world.match(0), world.match(0)  # the same slot
    world.referee(4)
    world.referee(3)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    planned = draft.result["matches"][str(first.pk)]["add"][0]["referee"]
    return first, second, draft, planned


@PG_ONLY
@pytest.mark.django_db(transaction=True)
def test_apply_refuses_a_referee_assigned_elsewhere_while_it_waited(world):
    first, second, draft, planned = _two_overlapping_matches_planned(world)
    busy_now = world.tournament.referees.get(pk=planned)
    outcome = race(
        world.tournament,
        lambda: apply_draft(draft, [first.pk], None),
        archive=False,
        while_blocked=lambda: assign_referee(second, busy_now),
    )
    assert outcome.applied == [] and outcome.refused
    assert not MatchReferee.objects.filter(match=first).exists()
    assert MatchReferee.objects.filter(match=second, referee=busy_now).count() == 1


@PG_ONLY
@pytest.mark.django_db(transaction=True)
def test_assign_referee_waits_for_a_running_apply_and_nothing_is_lost(world):
    first, second, draft, planned = _two_overlapping_matches_planned(world)
    other = world.tournament.referees.exclude(pk=planned).get()
    applied = []
    race(
        world.tournament,
        lambda: assign_referee(second, other),
        archive=False,
        while_blocked=lambda: applied.append(apply_draft(draft, [first.pk], None)),
    )
    assert applied[0].applied == [first.code]
    assert set(_rows(first)) == {planned}
    assert set(_rows(second)) == {other.pk}


@PG_ONLY
@pytest.mark.django_db(transaction=True)
def test_apply_refuses_a_match_that_auto_place_reset_while_it_waited(world):
    first, second, draft, _ = _two_overlapping_matches_planned(world)
    outcome = race(
        world.tournament,
        lambda: apply_draft(draft, [first.pk, second.pk], None),
        archive=False,
        while_blocked=lambda: autoplace_stage(world.stage, n_referees_per_match=0, mode="reset"),
    )
    assert outcome.applied == [] and len(outcome.refused) == 2
    assert not MatchReferee.objects.exists()
    assert Match.objects.get(pk=first.pk).scheduled_start is None


@PG_ONLY
@pytest.mark.django_db(transaction=True)
def test_auto_place_waits_for_a_running_apply_and_then_runs_on_the_result(world):
    first, second, draft, _ = _two_overlapping_matches_planned(world)
    applied = []
    race(
        world.tournament,
        lambda: autoplace_stage(world.stage, n_referees_per_match=0, mode="reset"),
        archive=False,
        while_blocked=lambda: applied.append(apply_draft(draft, [first.pk, second.pk], None)),
    )
    assert len(applied[0].applied) == 2  # apply ran first, whole
    assert not MatchReferee.objects.exists()  # then the reset cleared the stage
    assert Match.objects.get(pk=first.pk).scheduled_start is None


@PG_ONLY
@pytest.mark.django_db(transaction=True)
def test_apply_waits_for_an_archive_and_writes_nothing(world):
    first, _, draft, _ = _two_overlapping_matches_planned(world)

    def write():
        try:
            apply_draft(draft, [first.pk], None)
        except TournamentArchived:
            return "archived"
        return "applied"

    assert race(world.tournament, write) == "archived"
    assert not MatchReferee.objects.exists()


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


def test_the_plan_preview_shows_match_times_in_the_tournament_timezone(host_client, world):
    """U009: a 10:00 Berlin match shows 10:00, not the UTC time from the stored ISO string."""
    tournament = world.tournament
    tournament.timezone = "Europe/Berlin"
    tournament.save(update_fields=["timezone"])
    berlin = zoneinfo.ZoneInfo("Europe/Berlin")
    start = datetime.datetime.combine(tournament.start_date, datetime.time(10, 0), tzinfo=berlin)
    match = MatchFactory(
        stage=world.stage, scheduled_start=start, duration=datetime.timedelta(minutes=25)
    )
    world.referee(3.5)
    response = host_client.post(
        _url("referee_plan", tournament),
        {"scope": "stage", "stage": world.stage.pk, "mode": "fill"},
    )
    preview = host_client.get(response["Location"]).content.decode()
    assert match.code in preview
    assert f"{tournament.start_date:%Y-%m-%d} 10:00" in preview
    assert f"{tournament.start_date:%Y-%m-%d} 09:00" not in preview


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


def test_a_schedule_viewer_cannot_plan_or_apply(schedule_viewer_for, world):
    viewer = schedule_viewer_for(world.tournament)
    match = world.match(0)
    world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert viewer.get(_url("referee_plan", world.tournament)).status_code == 403
    response = viewer.post(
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


def test_the_plan_preview_shows_each_matchs_importance_and_why(host_client, world):
    """Standings and the hand-set value reach the plan; it is soccer.importance's value."""
    from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
    from soccer.importance import DECISIVE_SCORE
    from soccer.tests.factories import report_match

    receiving_stage = StageFactory(league=world.league, order=2, stage_type="single_elim")
    SoccerStageConfigFactory(stage=receiving_stage, seed_source_stage=world.stage, takes_to_place=2)
    teams = [TeamFactory(league=world.league) for _ in range(4)]
    for team in teams:
        StageEntryFactory(stage=world.stage, team=team)
    for a, b in [(0, 1), (0, 2), (1, 3), (2, 3)]:  # A 6, B 3, C 3, D 0
        report_match(MatchFactory(stage=world.stage, home_team=teams[a], away_team=teams[b]), 1, 0)
    cut = world.match(0, home_team=teams[0], away_team=teams[3])
    set_by_hand = world.match(1, home_team=teams[1], away_team=teams[2], importance_override=0.1)
    world.referee(3.5)
    response = host_client.post(
        _url("referee_plan", world.tournament),
        {"scope": "stage", "stage": world.stage.pk, "mode": "fill"},
    )
    html = host_client.get(response["Location"]).content.decode()

    def importance(match):
        row = html[html.index(f">{match.code}<div") :]
        cell = re.search(r'<td>([^<]*) <span class="small text-muted">([^<]*)</span></td>', row)
        return cell.group(1), cell.group(2)

    assert importance(cut)[0] == str(round(DECISIVE_SCORE, 3))
    assert importance(set_by_hand) == ("0.1", "set by hand")


# --- planning per day or per stage ---------------------------------------------------------


def test_the_page_offers_a_day_or_a_stage_not_the_whole_event(host_client, world):
    page = host_client.get(_url("referee_plan", world.tournament)).content.decode()
    assert "One day" in page and "One stage" in page
    assert "All upcoming" not in page and "background worker" in page
    response = host_client.post(
        _url("referee_plan", world.tournament), {"scope": "all", "mode": "fill"}
    )
    assert response.status_code == 400
    assert not RefereePlanDraft.objects.exists()


def test_the_day_defaults_to_the_first_day_with_matches_from_today(world, monkeypatch):
    world.match(0)

    def pretend_today(days):
        monkeypatch.setattr(
            "soccer.refplan.snapshot.timezone.now",
            lambda: world.day + datetime.timedelta(days=days),
        )

    pretend_today(-3)  # before the event: the first match day
    assert default_plan_day(world.tournament) == world.day.date()
    pretend_today(0)  # on the day itself
    assert default_plan_day(world.tournament) == world.day.date()
    pretend_today(2)  # after it: nothing left to plan
    assert default_plan_day(world.tournament) is None


def test_matches_outside_the_chosen_scope_keep_their_referees_busy(world):
    from core.tests.factories import StageFactory

    elsewhere = StageFactory(league=world.league)
    busy, free = world.referee(5), world.referee(1)
    MatchRefereeFactory(
        match=MatchFactory(
            stage=elsewhere, scheduled_start=world.day, duration=datetime.timedelta(minutes=25)
        ),
        referee=busy,
    )
    planned = world.match(0)  # the same slot, in the stage being planned
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    added = [a["referee"] for a in draft.result["matches"][str(planned.pk)]["add"]]
    assert added == [free.pk]


def test_a_scope_with_too_many_matches_is_refused_with_advice(world, monkeypatch, host_client):
    world.match(0)
    world.match(1)
    monkeypatch.setattr(solve, "MAX_SCOPE_MATCHES", 1)
    with pytest.raises(PlanTooBig, match="single day or a smaller stage"):
        run_plan(world.tournament, world.scope, FILL, workers=1)
    assert not RefereePlanDraft.objects.exists()
    response = host_client.post(
        _url("referee_plan", world.tournament),
        {"scope": "stage", "stage": world.stage.pk, "mode": "fill"},
    )
    assert response.status_code == 400 and not RefereePlanDraft.objects.exists()


def test_the_plan_page_links_to_the_planning_settings(host_client, world):
    from django.urls import reverse

    page = host_client.get(_url("referee_plan", world.tournament)).content.decode()
    assert (
        reverse("tournament:referee_plan_settings", kwargs={"slug": world.tournament.slug}) in page
    )


def _only_can(referee):
    for row in referee.league_eligibilities.all():
        row.wants = False
        row.save()


def test_the_planner_prefers_a_referee_who_wants_the_league_to_one_who_only_can(world):
    match = world.match(0)
    only_can = world.referee(3)
    wants = world.referee(3)
    _only_can(only_can)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert [a["referee"] for a in draft.result["matches"][str(match.pk)]["add"]] == [wants.pk]


def test_a_can_only_referee_fills_in_when_nobody_wants_the_league(world):
    match = world.match(0)
    only_can = world.referee(3)
    _only_can(only_can)
    draft = run_plan(world.tournament, world.scope, FILL, workers=1)
    assert [a["referee"] for a in draft.result["matches"][str(match.pk)]["add"]] == [only_can.pk]


def test_v1_11_a_plan_with_moves_offers_only_the_anyway_buttons(host_client, world):
    match = world.match(0)
    gone = world.referee(3)
    MatchRefereeFactory(match=match, referee=gone)
    gone.availability.all().delete()
    world.referee(3.5)
    draft = run_plan(world.tournament, world.scope, REPLAN, workers=1)

    page = host_client.get(_url("referee_plan_preview", world.tournament, draft_pk=draft.pk))

    html = page.content.decode()
    assert 'name="confirm_moves"' in html and 'name="confirm_all"' in html
    assert ">Apply selected</button>" not in html and ">Apply all</button>" not in html
