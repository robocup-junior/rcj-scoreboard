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
    UserFactory,
)
from rescue.tests import factories as rescue_factories
from soccer.fixtures import generate_single_elim, generate_swiss_round
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.results import place_overrides
from soccer.results.stage_ranking import stage_ranking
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


def _finals_after(stage):
    finals = StageFactory(
        league=stage.league, name="Finals", order=stage.order + 1, stage_type=STAGE_TYPE_SINGLE_ELIM
    )
    SoccerStageConfigFactory(stage=finals, se_bracket_size=4, seed_source_stage=stage)
    return finals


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


@pytest.mark.sweep
def test_setup_items_dismissal_and_the_held_back_line(soccer):
    """The engine's states for a league that starts empty: next step, due, optional, done, dismissed,
    and the line that counts the to-dos waiting on a stage."""
    tournament = soccer.tournament
    one = LeagueFactory(tournament=tournament, abbrev="S1", league_type="soccer")
    grouped = tournament_todo(tournament, staff=HOST)
    assert next(iter(grouped)) is None and set(grouped) == {None, soccer, one}
    assert grouped[None] and all(i.league is None for i in grouped[None])
    assert all(i.league is not None for i in grouped[soccer] + grouped[one])
    assert [i.step for i in grouped[None]] == ["referees"], "shared items come once, not per league"

    items = _items(soccer)
    first = next_step(items, HOST)
    assert first.step == "referees" and first.required
    # Setup falls due at the tournament's start, in its own zone.
    assert first.due == datetime.datetime.combine(
        tournament.start_date, datetime.time.min, tzinfo=ZoneInfo("Europe/London")
    )
    inspection = _by_step(items, "inspection")
    assert not inspection.required and inspection.need_label == "Optional"
    assert not any(_by_step(items, s).done for s in ("referees", "teams", "plan"))
    now = datetime.datetime.now(UTC)
    groups = group_by_urgency(items, now)
    assert [u for u, _ in groups] == [Urgency.BEFORE_EVENT] and all(rows for _, rows in groups)
    assert not all_done(items)
    done = [i for i in items if i.done]
    assert not all_done(done + [i for i in items if not i.done][:1])
    assert not all_done([])

    # Dismissed: its own state, never the next step; another tournament's dismissal is not ours.
    TodoDismissal.objects.create(tournament=tournament, key=first.key)
    items = _items(soccer)
    dismissed = next(i for i in items if i.key == first.key)
    assert dismissed.state == State.DISMISSED and dismissed.state_label == "Dismissed"
    assert next_step(items, HOST).key != first.key
    parts = split_by_state(items)
    assert dismissed in parts[State.DISMISSED]
    assert dismissed not in parts[State.OPEN] and dismissed not in parts[State.DONE]
    other = TournamentFactory()
    TodoDismissal.objects.create(tournament=other, key=f"league:{soccer.pk}:teams")
    assert _by_step(_items(soccer), "teams").state == State.OPEN

    # No referees needed when a match takes none.
    template = ScheduleTemplateFactory(tournament=tournament)
    template.referees_per_match = 0
    template.save()
    assert _by_step(_items(soccer), "referees").done
    template.referees_per_match = 1
    template.save()

    _setup_done(soccer)
    items = _items(soccer)
    assert _by_step(items, "referees").done and _by_step(items, "teams").done
    step = next_step(items, HOST)
    assert (step.step, step.title) == ("plan", "Plan the stages")
    # A done item stays done even if dismissed.
    TodoDismissal.objects.create(tournament=tournament, key=f"league:{soccer.pk}:teams")
    assert _by_step(_items(soccer), "teams").state == State.DONE

    stage = _last_round(StageFactory(league=soccer, name="Round robin", stage_type="round_robin"))
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    items = _items(soccer)
    assert _by_step(items, "plan").done
    # The Hours of the tables are set on the calendar: no per-league "fields" item (P-C8).
    assert not [i for i in items if i.step == "fields"]
    assert next_step(items, HOST).step == "add_teams"
    assert not _by_step(items, "generate_fixtures", stage).ready
    # Dependent to-dos are held back behind one quiet line (P-S15, MAIL-10 a).
    panel = build_panel(items, staff=HOST, now=now)
    listed = {row.item.step for _, _, rows in panel.groups for row in rows}
    held = {row.item.step for _, rows in panel.held_back for row in rows}
    assert held == {"generate_fixtures", "autoplace", "enter_results", "publish_final_ranking"}
    assert not listed & held and "add_teams" in listed
    assert panel.held_count == 4
    assert panel.held_line.startswith("4 to-dos held back until ")
    assert f"teams are added to {stage.name}" in panel.held_line
    assert f"fixtures are generated for {stage.name}" in panel.held_line
    assert f"{stage.name} is over" in panel.held_line
    waiting = TodoItem(
        key="x", league=soccer, stage=stage, phase=1, title="Check the final ranking", hint="",
        url=None, cap=None, required=True, due=None, done=False, ready=False,
        waits_for="Swiss is over",
    )  # fmt: skip
    panel = build_panel([waiting], staff=HOST, now=now)
    assert panel.groups == [] and panel.held_line == "1 to-do held back until Swiss is over"
    assert panel.open_count == 1  # still open, just not listed
    empty = build_panel([], staff=HOST, now=now)
    assert empty.held_back == [] and empty.held_count == 0

    StageEntryFactory(stage=stage)
    StageEntryFactory(stage=stage)
    assert next_step(_items(soccer), HOST).step == "generate_fixtures"


# --- soccer stages -------------------------------------------------------------------------


@pytest.mark.sweep
def test_a_swiss_stage_is_followed_from_its_fixtures_to_advance(soccer):
    """One 3-round Swiss with a Finals stage after it; it needs the real rounds, so it takes seconds."""
    _setup_done(soccer)
    scorer = StaffSnapshot(grants=frozenset({"soccer.inspector"}))
    committee = StaffSnapshot(grants=frozenset({"soccer.committee"}))
    stage = _swiss(soccer)
    items = _items(soccer)
    # H-N122 a: the to-do titles of a stage, none says "(auto)".
    titles = {i.title for i in items if i.stage is not None}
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
    assert _by_step(items, "generate_fixtures", stage).done
    assert next_step(items, HOST).step == "autoplace"
    assert _by_step(items, "publish_final_ranking").ready is False
    # An inspector has nothing to act on; a committee sees every row, muted.
    seen = visible_items(items, scorer)
    assert not seen
    all_seen = visible_items(items, committee)
    assert any(not i.actionable_by(committee) for i in all_seen) or len(all_seen) == len(items)
    assert len(all_seen) > len(seen)

    # Enter results falls due at the oldest unscored start.
    first, second = stage.matches.filter(is_bye=False).order_by("sequence")[:2]
    early = datetime.datetime(2099, 1, 1, 9, 0, tzinfo=UTC)
    with unlogged_writes("test data: match times"):
        Match.objects.filter(pk=first.pk).update(scheduled_start=early)
        Match.objects.filter(pk=second.pk).update(
            scheduled_start=early + datetime.timedelta(hours=1)
        )
    assert _by_step(_items(soccer), "enter_results", stage).due == early
    _schedule(stage)
    # #R45: results are entered while the event runs, not under "Before the event".
    now = datetime.datetime(2025, 1, 1, tzinfo=UTC)  # before the event starts
    items = _items(soccer, now=now)
    assert next_step(items, HOST).step == "enter_results"
    item = _by_step(items, "enter_results", stage)
    assert item.urgency(now) == Urgency.DURING_EVENT
    assert URGENCY_LABELS[Urgency.DURING_EVENT] == "During the tournament"
    assert _by_step(items, "teams").urgency(now) == Urgency.BEFORE_EVENT
    # W-23: the row lands on this league's unscored matches, not on every match.
    assert item.url.endswith(f"?league={stage.league.abbrev}&unscored=1")

    # Round 1 played: round 2 is offered, ready and blocking (due now); not for an inspector.
    _report_all(stage)
    step = next_step(_items(soccer), HOST)
    assert (step.step, step.title) == ("swiss_round", "Generate round 2 of 3")
    now = datetime.datetime(2098, 1, 1, tzinfo=UTC)
    assert _by_step(_items(soccer, now=now), "swiss_round").urgency(now) == Urgency.NOW
    items = _items(soccer, staff=scorer)
    assert not _by_step(items, "swiss_round").actionable_by(scorer)
    assert next_step(items, scorer) is None or next_step(items, scorer).step != "swiss_round"
    # A finals stage after it does not offer Advance yet (#R50): no "Waiting" row.
    finals = _finals_after(stage)
    items = _items(soccer)
    assert next_step(items, HOST).step == "swiss_round"
    assert not any(item.step == "advance" for item in items)

    # Round 2 in progress: waits for results, and Advance is not offered while matches are left.
    generate_swiss_round(stage)
    _schedule(stage)
    items = _items(soccer)
    assert not _by_step(items, "swiss_round").ready
    assert next_step(items, HOST).step == "enter_results"
    assert not any(item.step == "advance" for item in items)

    _report_all(stage)
    generate_swiss_round(stage)
    _schedule(stage)
    _report_all(stage)
    items = _items(soccer)
    step = next_step(items, HOST)
    assert (step.step, step.title) == ("advance", "Advance to Finals")
    assert _by_step(items, "swiss_round").done
    grouped = tournament_todo(soccer.tournament, staff=HOST, now=now)
    advance = [i for items in grouped.values() for i in items if i.step == "advance"]
    assert advance and all(i.ready and i.due == now for i in advance)
    # Fewer qualifiers than places never blocks Advance (the Advance page's own rule):
    # the item is offered, with a hint about the replacements.
    finals.soccer_config.se_bracket_size = 8
    finals.soccer_config.save()
    step = _by_step(_items(soccer), "advance")
    assert step.ready and step.hint.startswith("Fewer qualifiers")
    # Advance is done once the target has fixtures.
    finals.soccer_config.se_bracket_size = 4
    finals.soccer_config.save()
    for entry in stage.entries.all():
        StageEntryFactory(stage=finals, team=entry.team)
    generate_single_elim(finals)
    assert _by_step(_items(soccer), "advance").done


@pytest.mark.sweep
def test_a_one_round_swiss_reports_untimed_withdrawn_and_misplaced_matches(soccer, host_client):
    """Slow: generates a Swiss round and reports its matches."""

    stage = _swiss(soccer, rounds=1)
    _setup_done(soccer)
    assert _by_step(_items(soccer), "publish_final_ranking").ready is False
    played, withdrawn_match = stage.matches.filter(is_bye=False).order_by("sequence")[:2]

    # A played match without a time is an optional to-do a host can dismiss.
    report_match(played, 1, 0)  # never given a time
    item = _by_step(_items(soccer), "played_untimed")
    assert played.code in item.title and item.state == State.OPEN
    # Low priority: optional, no date (the last bucket), never the next step.
    assert not item.required and item.urgency(datetime.datetime.now(UTC)) == Urgency.NO_DATE
    assert next_step([item], HOST) is None
    response = host_client.post(
        reverse("tournament:todo_dismiss", kwargs={"slug": soccer.tournament.slug}),
        {"key": item.key},
    )
    assert response.status_code == 302
    assert _by_step(_items(soccer), "played_untimed").state == State.DISMISSED

    # A withdrawn team with open matches is an urgent item until none is open.
    assert not [i for i in _items(soccer) if i.step == "withdrawn_matches"]
    entry = stage.entries.get(team=withdrawn_match.home_team)
    entry.status = entry.Status.WITHDRAWN
    entry.save(update_fields=["status"])
    item = _by_step(_items(soccer), "withdrawn_matches")
    assert item.title == f"{entry.team.name} withdrew: 1 open match need a decision"
    assert item.required and item.state == State.OPEN
    assert item.urgency(datetime.datetime.now(UTC)) == Urgency.OVERDUE
    report_match(
        withdrawn_match, 0, 3
    )  # forfeited, cancelled or replaced all close it the same way
    assert not [i for i in _items(soccer) if i.step == "withdrawn_matches"]

    # Giving the matches a time clears the untimed item; a swiss last stage is then ready to publish.
    _schedule(stage)
    items = _items(soccer)
    assert not [i for i in items if i.step in ("played_untimed", "outside_dates")]
    assert _by_step(items, "publish_final_ranking").ready
    # A match outside the tournament dates is a to-do until it is moved in.
    after = soccer.tournament.end_date + datetime.timedelta(days=1)
    tz = ZoneInfo(soccer.tournament.timezone)
    with unlogged_writes("test data: a match placed after the last day"):
        Match.objects.filter(pk=played.pk).update(
            scheduled_start=datetime.datetime.combine(after, datetime.time(10), tzinfo=tz)
        )
    item = _by_step(_items(soccer), "outside_dates")
    assert played.code in item.title and item.required and item.state == State.OPEN
    _schedule(stage)
    assert not [i for i in _items(soccer) if i.step == "outside_dates"]


def _finished_knockout(soccer):
    _setup_done(soccer)
    stage = StageFactory(league=soccer, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_single_elim(stage)
    _schedule(stage)
    return stage


@pytest.mark.sweep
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


def test_a_single_round_stage_asks_for_the_places_by_hand_only_with_level_losers(soccer):
    """Slow: generates and plays two four-team knockout stages."""

    with unlogged_writes("test data: entries without a seed"):
        stage = _semis(soccer, seeded=False)
    items = [i for i in _items(soccer) if i.step.startswith("shared_place_")]
    assert sorted(i.step for i in items) == ["shared_place_1", "shared_place_3"]
    assert all("share place" in i.title and "set the places by hand" in i.title for i in items)
    assert all(i.stage == stage for i in items)
    # Setting the places by hand closes them; one place of two is not enough.
    rows = stage_ranking(stage)
    for row, place, left in zip(rows, (1, 2, 3, 4), (["1", "3"], ["3"], ["3"], []), strict=True):
        place_overrides.set_override(stage, row.team, place, "Drawn lots", UserFactory())
        steps = [i.step for i in _items(soccer) if i.step.startswith("shared_place_")]
        assert steps == [f"shared_place_{number}" for number in left]
    place_overrides.reset_override(stage, rows[1].team)
    assert [i.step for i in _items(soccer) if i.step == "shared_place_1"]
    seeded = LeagueFactory(tournament=soccer.tournament, abbrev="SD", league_type="soccer")
    _semis(seeded, seeded=True)
    assert not [i for i in _items(seeded) if i.step.startswith("shared_place_")]


# --- rescue and documents -------------------------------------------------------------------


@pytest.fixture
def rescue(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="RL", name="Line", league_type="rescue")
    from rescue.league_provisioning import provision_rescue_league

    provision_rescue_league(league, "line")
    return league


def _doc_items(league, step):
    return [i for i in _items(league) if i.step == step]


def test_rescue_setup_overdue_runs_and_document_to_dos(rescue):
    """Slow: provisions a Rescue league and builds its map, rounds, run and documents."""

    from documents.tests.factories import DocumentFactory, ReviewBlockFactory, ReviewerFactory

    items = _items(rescue)
    stage = rescue.stages.get(name="Main competition")
    assert not _by_step(items, "map", stage).done
    ranking_settings = _by_step(items, "ranking_settings", stage)
    assert not ranking_settings.required
    runs_tab = reverse("rescue:ranking_runs", kwargs={"slug": rescue.tournament.slug})
    assert ranking_settings.url.startswith(runs_tab)  # where the settings are
    rescue_factories.RescueMapFactory(stage=stage, is_finished=True)
    rescue_factories.RescueFieldFactory(tournament=rescue.tournament)
    TeamFactory(league=rescue)
    items = _items(rescue)
    for step in ("map", "fields", "teams"):
        assert _by_step(items, step, stage if step == "map" else None).done, step
    assert _by_step(items, "schedule_runs", stage).hint == "Set up the rounds first."
    rescue_factories.RescueRoundFactory(stage=stage)
    assert _by_step(_items(rescue), "schedule_runs", stage).hint == ""

    # A run past its start without a score is overdue.
    start = datetime.datetime(2099, 1, 1, 9, tzinfo=UTC)
    rescue_factories.RescueRunFactory(stage=stage, start_time=start)
    now = start + datetime.timedelta(minutes=30)
    item = _by_step(_items(rescue, now=now), "enter_results", stage)
    assert not item.done
    assert item.due == start
    assert item.urgency(now) == Urgency.OVERDUE
    before = _by_step(_items(rescue, now=start - datetime.timedelta(hours=1)), "enter_results")
    assert before.done

    # Documents without a deadline: one to-do per league; "off" ones are not counted.
    assert _doc_items(rescue, "item_deadline") == []
    poster = DocumentFactory(league=rescue, name="Poster", requirement="required")
    late = DocumentFactory(league=rescue, name="Safety", requirement="optional")
    DocumentFactory(league=rescue, name="Hidden", requirement="off")
    [item] = _doc_items(rescue, "item_deadline")
    assert item.title == "2 documents in RL have no deadline"
    assert item.url == reverse("documents:hub", kwargs={"slug": rescue.tournament.slug})
    assert not item.required and not item.done
    late.default_deadline = datetime.datetime(2099, 3, 1, tzinfo=UTC)
    late.save()
    assert _doc_items(rescue, "item_deadline")[0].title == "1 document in RL has no deadline"

    # A document that counts toward the ranking needs a rubric (not an unscored one).
    assert _doc_items(rescue, "item_rubric") == []
    DocumentFactory(
        league=rescue,
        name="Vote",
        requirement="required",
        counts_toward_ranking=True,
        scoring={"unscored": True},
    )
    poster.counts_toward_ranking = True
    poster.save()
    [item] = _doc_items(rescue, "item_rubric")
    assert item.title == "Poster (RL) has no rubric yet"
    assert item.required and not item.done
    assert item.url == reverse(
        "documents:settings",
        kwargs={"slug": rescue.tournament.slug, "abbrev": "RL", "pk": poster.pk},
    )
    # With a rubric it needs reviewers.
    assert _doc_items(rescue, "item_reviewers") == []  # no rubric: nothing to review yet
    ReviewBlockFactory(document=poster)
    assert _doc_items(rescue, "item_rubric") == []
    [item] = _doc_items(rescue, "item_reviewers")
    assert item.required and item.url == reverse(
        "documents:reviewers", kwargs={"slug": rescue.tournament.slug}
    )
    ReviewerFactory(league=rescue)
    assert _doc_items(rescue, "item_reviewers") == []


# --- urgency ------------------------------------------------------------------------------


def _urgency_of(ctx, league, due):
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
    ).urgency(ctx.now)


@pytest.mark.sweep
def test_urgency_buckets_follow_the_tournament_zone():
    tournament = TournamentFactory(timezone="Europe/London")
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    ctx = TodoContext.load(tournament, staff=HOST, now=datetime.datetime(2099, 6, 1, 8, tzinfo=UTC))
    now = ctx.now

    def due_in(**delta):
        return _urgency_of(ctx, league, now + datetime.timedelta(**delta))

    assert due_in(hours=-1) == Urgency.OVERDUE
    assert due_in(hours=3) == Urgency.NOW
    assert due_in(hours=4) == Urgency.NOW
    # 08:00 UTC is 09:00 in London: 5 hours on is still the same local day.
    assert due_in(hours=5) == Urgency.TODAY
    assert due_in(days=1) == Urgency.BEFORE_EVENT
    assert datetime.timedelta(hours=4) == NOW_WINDOW

    # Today is the tournament's local day, not UTC's: 22:00 UTC on 1 June is 10:00 on 2 June in
    # Auckland, so 02:00 UTC is 14:00 there, beyond 4 h but today.
    tournament = TournamentFactory(timezone="Pacific/Auckland")
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    ctx = TodoContext.load(
        tournament, staff=HOST, now=datetime.datetime(2099, 6, 1, 22, tzinfo=UTC)
    )
    assert _urgency_of(ctx, league, datetime.datetime(2099, 6, 2, 5, tzinfo=UTC)) == Urgency.TODAY
    assert (
        _urgency_of(ctx, league, datetime.datetime(2099, 6, 2, 12, tzinfo=UTC))
        == Urgency.BEFORE_EVENT
    )
    assert _urgency_of(ctx, league, None) == Urgency.NO_DATE


def _item_due(due, tz="UTC"):
    return TodoItem(
        key="k", league=None, stage=None, phase=0, title="t", hint="", url=None, cap=None,
        required=True, due=due, done=False, tz=ZoneInfo(tz),
    )  # fmt: skip


@pytest.mark.sweep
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


@pytest.mark.sweep
def test_due_text_names_the_tournament_zone_with_the_time():
    now = datetime.datetime(2026, 11, 5, 12, 0, tzinfo=UTC)  # 13:00 in Bratislava (CET)
    today = _item_due(datetime.datetime(2026, 11, 5, 14, 0, tzinfo=UTC), "Europe/Bratislava")
    later = _item_due(datetime.datetime(2026, 11, 7, 9, 0, tzinfo=UTC), "Europe/Bratislava")
    assert _due_text(today, now) == "due today 15:00 CET"
    assert _due_text(later, now) == "due Sat 7 Nov 10:00 CET"


# -- needed first, and the count a folded dashboard card shows ------------------------------------


def _row(key, *, required, cap=None, done=False, dismissed=False):
    return TodoItem(
        key=key, league=None, stage=None, phase=0, title=key, hint="", url=None, cap=cap,
        required=required, due=None, done=done, dismissed=dismissed,
    )  # fmt: skip


@pytest.mark.sweep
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
