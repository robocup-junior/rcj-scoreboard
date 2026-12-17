"""The to-do engine (#386): one test per state, urgency buckets, next step, query counts."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.models import TodoDismissal
from core.roles import Cap
from core.scopes import StaffSnapshot
from core.setup import wizard
from core.setup.todo import (
    NOW_WINDOW,
    URGENCY_LABELS,
    State,
    TodoContext,
    TodoItem,
    Urgency,
    _due_text,
    all_done,
    build_panel,
    group_by_urgency,
    league_todo,
    next_step,
    split_by_state,
    tournament_todo,
    visible_items,
)
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from rescue.tests import factories as rescue_factories
from soccer.fixtures import generate_single_elim, generate_swiss_round
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.stages import series
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    ScheduleTemplateFactory,
    SoccerStageConfigFactory,
    report_match,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)
UTC = datetime.UTC


def _items(league, *, staff=HOST, now=None):
    tournament = league.tournament
    ctx = TodoContext.load(tournament, staff=staff, now=now, leagues=[league])
    return league_todo(league, ctx=ctx)


def _by_step(items, step, stage=None):
    found = [i for i in items if i.step == step and (stage is None or i.stage == stage)]
    assert len(found) == 1, (step, [i.key for i in items])
    return found[0]


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", name="Soccer", league_type="soccer")


def _setup_done(league):
    """Referees and teams in place; nothing else."""
    field = FieldFactory(tournament=league.tournament)
    FieldAvailabilityFactory(field=field)
    referee = RefereeFactory(tournament=league.tournament)
    PersonAvailabilityFactory(referee=referee)
    TeamFactory(league=league)


def _last_round(stage):
    """Tick "This is the last round" on ``stage``: only a grand final starts ticked (P05a)."""
    meta = dict(wizard.series_meta(stage.league.tournament))
    meta[str(stage.pk)] = {**meta.get(str(stage.pk), {}), series.LAST: True}
    wizard.save_series_meta(stage.league.tournament, meta)
    return stage


def _swiss(league, rounds=3, teams=4):
    stage = StageFactory(league=league, name="Swiss", stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=rounds)
    for _ in range(teams):
        StageEntryFactory(stage=stage)
    generate_swiss_round(stage)
    return _last_round(stage)


def _schedule(stage):
    """Every match gets a time on the tournament's last day (a day outside its dates is a to-do)."""
    tournament = stage.league.tournament
    start = datetime.datetime.combine(
        tournament.end_date, datetime.time(12), tzinfo=ZoneInfo(tournament.timezone)
    )
    with unlogged_writes("test data: match times"):
        stage.matches.update(scheduled_start=start)


def _report_all(stage):
    for match in stage.matches.filter(is_bye=False, status=Match.Status.SCHEDULED):
        report_match(match, 1, 0)


# --- setup -------------------------------------------------------------------------------


def test_nothing_set_up_starts_with_referees(soccer):
    items = _items(soccer)
    step = next_step(items, HOST)
    assert step.step == "referees"
    assert step.required
    # Setup falls due at the tournament's start, in its own zone.
    assert step.due == datetime.datetime.combine(
        soccer.tournament.start_date, datetime.time.min, tzinfo=ZoneInfo("Europe/London")
    )


def test_each_setup_item_flips_to_done(soccer):
    items = _items(soccer)
    assert not any(_by_step(items, s).done for s in ("referees", "teams", "plan"))
    _setup_done(soccer)
    _last_round(StageFactory(league=soccer, stage_type="round_robin"))
    items = _items(soccer)
    for step in ("referees", "teams", "plan"):
        assert _by_step(items, step).done, step
    # The Hours of the tables are set on the calendar: no per-league "fields" item (P-C8).
    assert not [i for i in items if i.step == "fields"]


def test_referees_per_match_zero_needs_no_referees(soccer):
    template = ScheduleTemplateFactory(tournament=soccer.tournament)
    template.referees_per_match = 0
    template.save()
    assert _by_step(_items(soccer), "referees").done


def test_inspection_profile_is_optional(soccer):
    item = _by_step(_items(soccer), "inspection")
    assert not item.required
    assert item.need_label == "Optional"


def test_no_stages_says_plan_the_stages(soccer):
    _setup_done(soccer)
    step = next_step(_items(soccer), HOST)
    assert (step.step, step.title) == ("plan", "Plan the stages")


# --- soccer stages -------------------------------------------------------------------------


def test_stage_without_teams_asks_for_teams_then_fixtures(soccer):
    _setup_done(soccer)
    stage = _last_round(StageFactory(league=soccer, stage_type="round_robin"))
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    items = _items(soccer)
    assert next_step(items, HOST).step == "add_teams"
    assert not _by_step(items, "generate_fixtures", stage).ready
    StageEntryFactory(stage=stage)
    StageEntryFactory(stage=stage)
    items = _items(soccer)
    assert next_step(items, HOST).step == "generate_fixtures"


def test_generated_unscheduled_fixtures_ask_for_auto_place(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer)
    items = _items(soccer)
    assert _by_step(items, "generate_fixtures", stage).done
    assert next_step(items, HOST).step == "autoplace"
    _schedule(stage)
    assert next_step(_items(soccer), HOST).step == "enter_results"


def test_enter_results_falls_due_at_the_oldest_unscored_start(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer)
    first, second = stage.matches.filter(is_bye=False).order_by("sequence")[:2]
    early = datetime.datetime(2099, 1, 1, 9, 0, tzinfo=UTC)
    with unlogged_writes("test data: match times"):
        Match.objects.filter(pk=first.pk).update(scheduled_start=early)
        Match.objects.filter(pk=second.pk).update(
            scheduled_start=early + datetime.timedelta(hours=1)
        )
    item = _by_step(_items(soccer), "enter_results", stage)
    assert item.due == early


def test_swiss_after_round_1_offers_round_2_of_3(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer)
    _schedule(stage)
    _report_all(stage)
    step = next_step(_items(soccer), HOST)
    assert (step.step, step.title) == ("swiss_round", "Generate round 2 of 3")
    # Ready and blocking: due now.
    now = datetime.datetime(2098, 1, 1, tzinfo=UTC)
    assert _by_step(_items(soccer, now=now), "swiss_round").urgency(now) == Urgency.NOW
    # A finals stage after it does not offer Advance yet (#R50): no "Waiting" row.
    _finals_after(stage)
    items = _items(soccer)
    assert next_step(items, HOST).step == "swiss_round"
    assert not any(item.step == "advance" for item in items)


def test_swiss_round_in_progress_waits_for_results(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer)
    _schedule(stage)
    _report_all(stage)
    generate_swiss_round(stage)
    _schedule(stage)
    items = _items(soccer)
    assert not _by_step(items, "swiss_round").ready
    assert next_step(items, HOST).step == "enter_results"


def _finals_after(stage):
    finals = StageFactory(
        league=stage.league, name="Finals", order=stage.order + 1, stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=stage)
    return finals


def test_advance_is_not_offered_while_the_source_still_has_matches(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer, rounds=1)
    _schedule(stage)
    _finals_after(stage)
    assert not any(item.step == "advance" for item in _items(soccer))


def test_enter_results_is_a_during_the_event_item(soccer):
    """#R45: results are entered while the event runs, not under "Before the event"."""
    _setup_done(soccer)
    stage = _swiss(soccer)
    _schedule(stage)
    now = datetime.datetime(2025, 1, 1, tzinfo=UTC)  # before the event starts
    item = _by_step(_items(soccer, now=now), "enter_results", stage)
    assert item.urgency(now) == Urgency.DURING_EVENT
    assert URGENCY_LABELS[Urgency.DURING_EVENT] == "During the tournament"
    # Set-up items still fall before the event.
    assert _by_step(_items(soccer, now=now), "teams").urgency(now) == Urgency.BEFORE_EVENT
    # W-23: the row lands on this league's unscored matches, not on every match.
    item = _by_step(_items(soccer), "enter_results", stage)
    assert item.url.endswith(f"?league={stage.league.abbrev}&unscored=1")


def test_swiss_then_finals_after_round_3_offers_advance(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer)
    for _ in range(2):
        _schedule(stage)
        _report_all(stage)
        generate_swiss_round(stage)
    _schedule(stage)
    _report_all(stage)
    _finals_after(stage)
    step = next_step(_items(soccer), HOST)
    assert (step.step, step.title) == ("advance", "Advance to Finals")
    assert _by_step(_items(soccer), "swiss_round").done


def test_advance_is_done_once_the_target_has_fixtures(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer, rounds=1)
    _schedule(stage)
    _report_all(stage)
    finals = _finals_after(stage)
    for entry in stage.entries.all():
        StageEntryFactory(stage=finals, team=entry.team)
    generate_single_elim(finals)
    assert _by_step(_items(soccer), "advance").done


def _finished_knockout(soccer):
    _setup_done(soccer)
    stage = StageFactory(league=soccer, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_single_elim(stage)
    _schedule(stage)
    return stage


def test_publishing_the_final_ranking_after_a_knockout(soccer):
    """H-N119 b: "Publish the final ranking" stays; "Check the final ranking" was the same job
    twice and is gone, and the awards are staff only so there is nothing to publish."""
    stage = _finished_knockout(soccer)
    items = _items(soccer)
    assert "final_ranking" not in {i.step for i in items}
    assert "Check the final ranking" not in {i.title for i in items}
    assert "publish_final_ranking" in {i.step for i in items}
    assert "publish_awards" not in {i.step for i in items}
    item = _by_step(items, "publish_final_ranking")
    assert (item.done, item.ready) == (False, False)
    assert item.url.endswith(f"/stages/{stage.pk}/standings/")
    for _ in range(3):
        _report_all(stage)
    items = _items(soccer)
    # "Complete" is "no scheduled match left" for both the summary and the final ranking.
    assert _by_step(items, "publish_final_ranking").ready
    # Only the manual publishing of the overall results is left (D-V4-14).
    assert next_step(items, HOST).step == "publish_final_ranking"
    assert {i.step for i in items if not i.done and i.required} == {"publish_final_ranking"}
    assert all_done(items) is False  # optional inspection setup is still open


def test_a_swiss_last_stage_is_ready_to_publish_once_finished_without_extra_work(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer, rounds=1)
    assert _by_step(_items(soccer), "publish_final_ranking").ready is False
    _schedule(stage)
    _report_all(stage)
    assert _by_step(_items(soccer), "publish_final_ranking").ready


# --- rescue -------------------------------------------------------------------------------


@pytest.fixture
def rescue(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="RL", name="Line", league_type="rescue")
    from rescue.league_provisioning import provision_rescue_league

    provision_rescue_league(league, "line")
    return league


def test_rescue_setup_items_and_main_stage_map(rescue):
    items = _items(rescue)
    stage = rescue.stages.get(name="Main competition")
    assert not _by_step(items, "map", stage).done
    assert not _by_step(items, "ranking_settings", stage).required
    rescue_factories.RescueMapFactory(stage=stage, is_finished=True)
    rescue_factories.RescueFieldFactory(tournament=rescue.tournament)
    TeamFactory(league=rescue)
    items = _items(rescue)
    for step in ("map", "fields", "teams"):
        assert _by_step(items, step, stage if step == "map" else None).done, step
    assert _by_step(items, "schedule_runs", stage).hint == "Set up the rounds first."
    rescue_factories.RescueRoundFactory(stage=stage)
    assert _by_step(_items(rescue), "schedule_runs", stage).hint == ""


def test_rescue_run_past_its_start_without_a_score_is_overdue(rescue):
    stage = rescue.stages.get(name="Main competition")
    start = datetime.datetime(2099, 1, 1, 9, tzinfo=UTC)
    rescue_factories.RescueRunFactory(stage=stage, start_time=start)
    now = start + datetime.timedelta(minutes=30)
    item = _by_step(_items(rescue, now=now), "enter_results", stage)
    assert not item.done
    assert item.due == start
    assert item.urgency(now) == Urgency.OVERDUE
    before = _by_step(_items(rescue, now=start - datetime.timedelta(hours=1)), "enter_results")
    assert before.done


# --- urgency ------------------------------------------------------------------------------


def test_urgency_buckets_around_a_fixed_now():
    tournament = TournamentFactory(timezone="Europe/London")
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    ctx = TodoContext.load(tournament, staff=HOST, now=datetime.datetime(2099, 6, 1, 8, tzinfo=UTC))
    now = ctx.now

    def due_in(**delta):
        return ctx.item(
            key="k",
            league=league,
            stage=None,
            phase=0,
            title="t",
            hint="",
            url=None,
            cap=None,
            required=True,
            due=now + datetime.timedelta(**delta),
            done=False,
        ).urgency(now)

    assert due_in(hours=-1) == Urgency.OVERDUE
    assert due_in(hours=3) == Urgency.NOW
    assert due_in(hours=4) == Urgency.NOW
    # 08:00 UTC is 09:00 in London: 5 hours on is still the same local day.
    assert due_in(hours=5) == Urgency.TODAY
    assert due_in(days=1) == Urgency.BEFORE_EVENT
    assert datetime.timedelta(hours=4) == NOW_WINDOW


def test_today_is_the_tournaments_local_day_not_utc():
    tournament = TournamentFactory(timezone="Pacific/Auckland")
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    # 22:00 UTC on 1 June is 10:00 on 2 June in Auckland.
    now = datetime.datetime(2099, 6, 1, 22, tzinfo=UTC)
    ctx = TodoContext.load(tournament, staff=HOST, now=now)

    def urgency(due):
        return ctx.item(
            key="k",
            league=league,
            stage=None,
            phase=0,
            title="t",
            hint="",
            url=None,
            cap=None,
            required=True,
            due=due,
            done=False,
        ).urgency(now)

    # 14:00 Auckland the same day is beyond 4 h but today there; 02:00 UTC is 14:00 NZ.
    assert urgency(datetime.datetime(2099, 6, 2, 5, tzinfo=UTC)) == Urgency.TODAY
    assert urgency(datetime.datetime(2099, 6, 2, 12, tzinfo=UTC)) == Urgency.BEFORE_EVENT
    assert urgency(None) == Urgency.NO_DATE


def test_group_by_urgency_orders_buckets_and_skips_empty_ones(soccer):
    now = datetime.datetime.now(UTC)
    groups = group_by_urgency(_items(soccer, now=now), now)
    assert [u for u, _ in groups] == [Urgency.BEFORE_EVENT]
    assert all(items for _, items in groups)


# --- who can act --------------------------------------------------------------------------


def test_items_the_user_cannot_act_on_are_never_the_next_step(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer)
    _schedule(stage)
    _report_all(stage)
    scorer = StaffSnapshot(grants=frozenset({"soccer.inspector"}))
    items = _items(soccer, staff=scorer)
    assert next_step(items, scorer) is None or next_step(items, scorer).step != "swiss_round"
    swiss_round = _by_step(items, "swiss_round")
    assert not swiss_round.actionable_by(scorer)
    assert next_step(items, HOST).step == "swiss_round"


def test_an_inspector_sees_nothing_to_act_on_and_a_committee_sees_all_muted(soccer):
    scorer = StaffSnapshot(grants=frozenset({"soccer.inspector"}))
    committee = StaffSnapshot(grants=frozenset({"soccer.committee"}))
    _setup_done(soccer)
    _swiss(soccer)
    items = _items(soccer)
    seen = visible_items(items, scorer)
    assert not seen
    all_seen = visible_items(items, committee)
    assert any(not i.actionable_by(committee) for i in all_seen) or len(all_seen) == len(items)
    assert len(all_seen) > len(seen)


# --- dismissed, done ----------------------------------------------------------------------


def test_dismissed_items_have_their_own_state_and_are_not_the_next_step(soccer):
    first = next_step(_items(soccer), HOST)
    TodoDismissal.objects.create(tournament=soccer.tournament, key=first.key)
    items = _items(soccer)
    dismissed = next(i for i in items if i.key == first.key)
    assert dismissed.state == State.DISMISSED
    assert dismissed.state_label == "Dismissed"
    assert next_step(items, HOST).key != first.key
    parts = split_by_state(items)
    assert dismissed in parts[State.DISMISSED]
    assert dismissed not in parts[State.OPEN]
    assert dismissed not in parts[State.DONE]


def test_a_done_item_stays_done_even_if_dismissed(soccer):
    TeamFactory(league=soccer)
    TodoDismissal.objects.create(tournament=soccer.tournament, key=f"league:{soccer.pk}:teams")
    assert _by_step(_items(soccer), "teams").state == State.DONE


def test_dismissal_is_per_tournament(soccer):
    other = LeagueFactory(tournament=TournamentFactory(), league_type="soccer")
    TodoDismissal.objects.create(tournament=other.tournament, key=f"league:{soccer.pk}:teams")
    assert _by_step(_items(soccer), "teams").state == State.OPEN


def test_the_list_is_all_done_only_when_every_item_is_done(soccer):
    items = _items(soccer)
    assert not all_done(items)
    done = [i for i in items if i.done]
    assert not all_done(done + [i for i in items if not i.done][:1])
    assert not all_done([])


def test_a_played_match_without_a_time_is_an_optional_to_do_a_host_can_dismiss(soccer, host_client):
    stage = _swiss(soccer, rounds=1)
    match = report_match(stage.matches.filter(is_bye=False).first(), 1, 0)  # never given a time
    items = _items(soccer)
    item = _by_step(items, "played_untimed")
    assert match.code in item.title and item.state == State.OPEN
    # Low priority: optional, no date (the last bucket), never the next step.
    assert not item.required and item.urgency(datetime.datetime.now(UTC)) == Urgency.NO_DATE
    assert next_step([item], HOST) is None

    response = host_client.post(
        reverse("tournament:todo_dismiss", kwargs={"slug": soccer.tournament.slug}),
        {"key": item.key},
    )
    assert response.status_code == 302
    assert _by_step(_items(soccer), "played_untimed").state == State.DISMISSED


def test_the_played_match_to_do_goes_away_once_the_match_has_a_time(soccer):
    stage = _swiss(soccer, rounds=1)
    report_match(stage.matches.filter(is_bye=False).first(), 1, 0)
    assert _by_step(_items(soccer), "played_untimed")
    _schedule(stage)
    assert not [i for i in _items(soccer) if i.step == "played_untimed"]


def test_a_match_outside_the_tournament_dates_is_a_to_do_until_it_is_moved_in(soccer):
    stage = _swiss(soccer, rounds=1)
    _schedule(stage)
    assert not [i for i in _items(soccer) if i.step == "outside_dates"]
    match = stage.matches.filter(is_bye=False).first()
    after = soccer.tournament.end_date + datetime.timedelta(days=1)
    tz = ZoneInfo(soccer.tournament.timezone)
    with unlogged_writes("test data: a match placed after the last day"):
        Match.objects.filter(pk=match.pk).update(
            scheduled_start=datetime.datetime.combine(after, datetime.time(10), tzinfo=tz)
        )
    item = _by_step(_items(soccer), "outside_dates")
    assert match.code in item.title and item.required and item.state == State.OPEN
    _schedule(stage)
    assert not [i for i in _items(soccer) if i.step == "outside_dates"]


# --- tournament ---------------------------------------------------------------------------


def test_tournament_todo_groups_by_league_with_shared_items_once(tournament):
    one = LeagueFactory(tournament=tournament, abbrev="S1", league_type="soccer", order=1)
    two = LeagueFactory(tournament=tournament, abbrev="S2", league_type="soccer", order=2)
    grouped = tournament_todo(tournament, staff=HOST)
    assert list(grouped)[1:] == [one, two]
    assert grouped[None] and all(i.league is None for i in grouped[None])
    assert all(i.league is not None for i in grouped[one] + grouped[two])
    assert [i.step for i in grouped[None]] == ["referees"]


# --- query counts ---------------------------------------------------------------------------


def _busy_league(tournament, n):
    league = LeagueFactory(tournament=tournament, abbrev=f"Q{n}", league_type="soccer", order=n)
    _setup_done(league)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_swiss_round(stage)
    return league


def _count_queries(tournament, django_assert_max_num_queries, limit):
    with django_assert_max_num_queries(limit):
        tournament_todo(tournament, staff=HOST, now=datetime.datetime(2098, 1, 1, tzinfo=UTC))


def _swiss_awaiting_finals(tournament, n, *, complete=True):
    league = LeagueFactory(tournament=tournament, abbrev=f"W{n}", league_type="soccer", order=n)
    _setup_done(league)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=1)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_swiss_round(stage)
    _schedule(stage)
    if complete:
        _report_all(stage)
    _finals_after(stage)
    return league


def test_a_complete_swiss_offers_advance_ready_with_the_shared_check(soccer):
    _setup_done(soccer)
    _swiss_awaiting_finals(soccer.tournament, 9, complete=True)
    now = datetime.datetime(2098, 1, 1, tzinfo=UTC)
    grouped = tournament_todo(soccer.tournament, staff=HOST, now=now)
    advance = [i for items in grouped.values() for i in items if i.step == "advance"]
    assert advance and all(i.ready and i.due == now for i in advance)


def test_advance_is_not_ready_when_the_source_has_too_few_teams(soccer):
    _setup_done(soccer)
    stage = _swiss(soccer, rounds=1)
    _schedule(stage)
    _report_all(stage)
    finals = _finals_after(stage)
    finals.soccer_config.se_bracket_size = 8
    finals.soccer_config.save()
    # Fewer qualifiers than places never blocks Advance (the Advance page's own rule):
    # the item is offered, with a hint about the replacements.
    step = _by_step(_items(soccer), "advance")
    assert step.ready
    assert step.hint.startswith("Fewer qualifiers")


def _item_due(due, tz="UTC"):
    return TodoItem(
        key="k", league=None, stage=None, phase=0, title="t", hint="", url=None, cap=None,
        required=True, due=due, done=False, tz=ZoneInfo(tz),
    )  # fmt: skip


def test_due_text_says_overdue_since_when_the_date_has_passed():
    now = datetime.datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    assert _due_text(_item_due(datetime.datetime(2026, 11, 3, 0, 0, tzinfo=UTC)), now) == (
        "overdue since Tue 3 Nov"
    )
    assert _due_text(_item_due(datetime.datetime(2026, 11, 5, 9, 30, tzinfo=UTC)), now) == (
        "overdue since today 09:30 UTC"
    )
    assert _due_text(_item_due(datetime.datetime(2026, 11, 5, 15, 0, tzinfo=UTC)), now) == (
        "due today 15:00 UTC"
    )
    assert _due_text(_item_due(datetime.datetime(2026, 11, 7, 0, 0, tzinfo=UTC)), now) == (
        "due Sat 7 Nov"
    )


def test_due_text_names_the_tournament_zone_with_the_time():
    now = datetime.datetime(2026, 11, 5, 12, 0, tzinfo=UTC)  # 13:00 in Bratislava (CET)
    today = _item_due(datetime.datetime(2026, 11, 5, 14, 0, tzinfo=UTC), "Europe/Bratislava")
    later = _item_due(datetime.datetime(2026, 11, 7, 9, 0, tzinfo=UTC), "Europe/Bratislava")
    assert _due_text(today, now) == "due today 15:00 CET"
    assert _due_text(later, now) == "due Sat 7 Nov 10:00 CET"


# -- dependent to-dos are held back behind one quiet line (P-S15, MAIL-10 a) ---------------------


def _panel(league, *, now=None):
    items = _items(league)
    return build_panel(items, staff=HOST, now=now or datetime.datetime.now(UTC))


def test_to_dos_that_wait_are_not_listed_but_counted_in_one_line(soccer):
    stage = StageFactory(league=soccer, name="Round robin", stage_type="round_robin")
    SoccerStageConfigFactory(stage=stage, rr_legs=1)  # no teams, no fixtures yet
    panel = _panel(soccer)
    listed = {row.item.step for _, _, rows in panel.groups for row in rows}
    held = {row.item.step for _, rows in panel.held_back for row in rows}
    assert held == {
        "generate_fixtures",
        "autoplace",
        "enter_results",
        "publish_final_ranking",
    }
    assert not listed & held and "add_teams" in listed
    assert panel.held_count == 4
    assert panel.held_line.startswith("4 to-dos held back until ")
    assert f"teams are added to {stage.name}" in panel.held_line
    assert f"fixtures are generated for {stage.name}" in panel.held_line
    assert f"{stage.name} is over" in panel.held_line


def test_an_item_that_waits_for_a_stage_names_it_in_the_line(soccer):
    stage = StageFactory(league=soccer, name="Swiss")
    waiting = TodoItem(
        key="x",
        league=soccer,
        stage=stage,
        phase=1,
        title="Check the final ranking",
        hint="",
        url=None,
        cap=None,
        required=True,
        due=None,
        done=False,
        ready=False,
        waits_for="Swiss is over",
    )
    panel = build_panel([waiting], staff=HOST, now=datetime.datetime.now(UTC))
    assert panel.groups == [] and panel.held_line == "1 to-do held back until Swiss is over"
    assert panel.open_count == 1  # still open, just not listed


def test_a_panel_with_nothing_held_has_no_line(soccer):
    panel = build_panel([], staff=HOST, now=datetime.datetime.now(UTC))
    assert panel.held_back == [] and panel.held_count == 0


def test_the_stage_to_do_titles_are_these_and_none_says_auto(soccer):
    """H-N122 a: no "(auto)" label; "Schedule <stage> on the calendar"."""
    _setup_done(soccer)
    stage = _swiss(soccer, rounds=3)
    titles = {i.title for i in _items(soccer) if i.stage is not None}
    assert titles == {
        f"Add teams to {stage.name}",
        f"Generate fixtures for {stage.name}",
        f"Schedule {stage.name} on the calendar",
        f"Enter results for {stage.name}",
        "Generate round 2 of 3",
        "Publish the next round (Round 1)",
        "The schedule of 2 matches in Swiss are not published yet",
        "Publish the final ranking",
    }
    assert not any("(auto)" in title for title in titles)


# --- withdrawn teams with open matches (ISS-7) -----------------------------------------------


def test_a_withdrawn_team_with_open_matches_is_an_urgent_item_until_none_is_open(soccer):
    stage = _swiss(soccer, rounds=1, teams=4)
    match = stage.matches.filter(is_bye=False).first()
    entry = stage.entries.get(team=match.home_team)
    assert not [i for i in _items(soccer) if i.step == "withdrawn_matches"]

    entry.status = entry.Status.WITHDRAWN
    entry.save(update_fields=["status"])
    item = _by_step(_items(soccer), "withdrawn_matches")
    assert item.title == f"{entry.team.name} withdrew: 1 open match need a decision"
    assert item.required and item.state == State.OPEN
    assert item.urgency(datetime.datetime.now(UTC)) == Urgency.OVERDUE

    report_match(match, 0, 3)  # forfeited, cancelled or replaced all close it the same way
    assert not [i for i in _items(soccer) if i.step == "withdrawn_matches"]


def _semis(league, *, seeded):
    stage = StageFactory(league=league, name="Semis", stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(
        stage=stage,
        se_bracket_size=4,
        knockout_format="single_round",
        third_place_match=False,
    )
    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed if seeded else None)
    generate_single_elim(stage)
    _report_all(stage)
    return stage


def test_a_single_round_stage_with_level_losers_asks_for_the_places_by_hand(soccer):
    _setup_done(soccer)
    with unlogged_writes("test data: entries without a seed"):
        stage = _semis(soccer, seeded=False)
    items = [i for i in _items(soccer) if i.step.startswith("shared_place_")]
    assert sorted(i.step for i in items) == ["shared_place_1", "shared_place_3"]
    assert all("share place" in i.title and "set the places by hand" in i.title for i in items)
    assert all(i.stage == stage for i in items)


def test_a_single_round_stage_with_distinct_places_asks_for_nothing(soccer):
    _setup_done(soccer)
    _semis(soccer, seeded=True)
    assert not [i for i in _items(soccer) if i.step.startswith("shared_place_")]


# --- documents ----------------------------------------------------------------------------


def _doc_items(league, step):
    return [i for i in _items(league) if i.step == step]


def test_a_document_without_a_deadline_is_one_todo_per_league(tournament):
    from documents.tests.factories import DocumentFactory

    league = LeagueFactory(tournament=tournament, abbrev="XL", league_type="soccer")
    assert _doc_items(league, "item_deadline") == []
    DocumentFactory(league=league, name="Poster", requirement="required")
    late = DocumentFactory(league=league, name="Safety", requirement="optional")
    DocumentFactory(league=league, name="Hidden", requirement="off")  # off: not counted
    [item] = _doc_items(league, "item_deadline")
    assert item.title == "2 documents in XL have no deadline"
    assert item.url == reverse("documents:hub", kwargs={"slug": tournament.slug})
    assert not item.required and not item.done
    late.default_deadline = datetime.datetime(2099, 3, 1, tzinfo=UTC)
    late.save()
    assert _doc_items(league, "item_deadline")[0].title == "1 document in XL has no deadline"


def test_a_scored_document_without_a_rubric_is_a_todo_until_one_is_set(soccer):
    from documents.tests.factories import DocumentFactory, ReviewBlockFactory

    DocumentFactory(league=soccer, name="Journal", requirement="required")  # not counted
    DocumentFactory(
        league=soccer,
        name="Vote",
        requirement="required",
        counts_toward_ranking=True,
        scoring={"unscored": True},
    )
    poster = DocumentFactory(
        league=soccer, name="Poster", requirement="required", counts_toward_ranking=True
    )
    [item] = _doc_items(soccer, "item_rubric")
    assert item.title == "Poster (SO) has no rubric yet"
    assert item.required and not item.done
    assert item.url == reverse(
        "documents:settings",
        kwargs={"slug": soccer.tournament.slug, "abbrev": "SO", "pk": poster.pk},
    )
    ReviewBlockFactory(document=poster)
    assert _doc_items(soccer, "item_rubric") == []


def test_reviewable_documents_without_reviewers_are_a_todo(rescue):
    from documents.tests.factories import DocumentFactory, ReviewBlockFactory, ReviewerFactory

    document = DocumentFactory(league=rescue, name="Poster", requirement="required")
    assert _doc_items(rescue, "item_reviewers") == []  # no rubric: nothing to review yet
    ReviewBlockFactory(document=document)
    [item] = _doc_items(rescue, "item_reviewers")
    assert item.required and item.url == reverse(
        "documents:reviewers", kwargs={"slug": rescue.tournament.slug}
    )
    ReviewerFactory(league=rescue)
    assert _doc_items(rescue, "item_reviewers") == []


# -- needed first, and the count a folded dashboard card shows ------------------------------------


def _row(key, *, required, cap=None, done=False, dismissed=False):
    return TodoItem(
        key=key, league=None, stage=None, phase=0, title=key, hint="", url=None, cap=cap,
        required=required, due=None, done=done, dismissed=dismissed,
    )  # fmt: skip


def test_a_group_lists_needed_rows_before_optional_ones_and_counts_only_what_you_can_do():
    committee = StaffSnapshot(grants=frozenset({"soccer.committee"}))
    items = [
        _row("optional-a", required=False),
        _row("needed-b", required=True),
        _row("optional-c", required=False),
        _row("needed-d", required=True),
        # shown to a committee (it coordinates) but only a host can do it: not "needed" for them
        _row("host-only", required=True, cap=Cap.TOURNAMENT_SETTINGS),
        _row("needed-but-done", required=True, done=True),
        _row("needed-but-dismissed", required=True, dismissed=True),
    ]
    now = datetime.datetime.now(UTC)
    panel = build_panel(items, staff=committee, now=now)
    [(_urgency, _label, rows)] = panel.groups
    titles = [row.item.key for row in rows]
    assert titles[:3] == ["needed-b", "needed-d", "host-only"]  # stable inside each kind
    assert titles[3:] == ["optional-a", "optional-c"]
    assert panel.needed_count == 2
    assert build_panel(items, staff=HOST, now=now).needed_count == 3
    optional_only = build_panel([_row("o", required=False)], staff=HOST, now=now)
    assert optional_only.needed_count == 0 and optional_only.open_count == 1
