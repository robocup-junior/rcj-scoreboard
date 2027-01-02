"""The to-dos that ask to fix a match, a referee or a team list, or to say that it is fine: they
name the problem, go away once it is solved, and come back after a dismissal only with a new one."""

import datetime as dt

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.management.commands.generate_regular_notifications import run_timed_work
from core.models import PersonAvailability, ReminderRule, StageEntry, TeamEvent, TodoDismissal
from core.scopes import staff_snapshot
from core.setup.todo import TodoContext, Urgency, build_panel, lapse_solved
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from soccer import todo
from soccer.api import views as api_views
from soccer.models import ControllerUpdate, Match
from soccer.publish.matches import publish_quietly, set_visibility
from soccer.referees.assignments import assign_referee
from soccer.schedule import problems
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChange, change_schedule
from soccer.services import kept_results, live_events
from soccer.services.auto_seed import auto_seed_from_source
from soccer.services.stage_source import changed_qualifiers
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    SoccerStageConfigFactory,
    report_match,
)
from soccer.tests.live_controller import mint
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, scheduled_match
from soccer.tests.simulated_phone import SimulatedPhone

pytestmark = pytest.mark.django_db
MINUTE = dt.timedelta(minutes=1)


def _change(row, **values):
    for name, value in values.items():
        setattr(row, name, value)
    row.save()


@pytest.fixture
def found(tournament, league):
    """The league's to-dos of one step at a time of the first day (default: 08:00)."""

    def find(step, now=None):
        ctx = TodoContext.load(tournament, staff=None, now=now or at(tournament, 8))
        return [item for item in todo.items(league, ctx) if item.step == step]

    return find


@pytest.fixture
def dismiss(tournament, host):
    def _dismiss(item):
        for key in item.covers or (item.key,):
            TodoDismissal.objects.get_or_create(
                tournament=tournament, key=key, defaults={"dismissed_by": host}
            )

    return _dismiss


def test_matches_that_start_next_with_too_few_referees(tournament, stage, league, found, dismiss):
    template = tournament.schedule_template
    template.referees_per_match = 2
    template.save()
    first = scheduled_match(stage, start=at(tournament, 9))
    scheduled_match(stage, start=at(tournament, 9) + dt.timedelta(days=1))
    scheduled_match(stage, start=at(tournament, 7))  # it started: nothing to plan any more
    referee = eligible_referee(league)
    MatchRefereeFactory(match=first, referee=referee)

    (item,) = found("few_referees")
    assert item.title == f"{first.code} has 1 of 2 referees"
    assert item.urgency(at(tournament, 8)) == Urgency.NOW
    assert found("few_referees", at(tournament, 2, 59)) == []  # four hours before the first
    rule = ReminderRule.objects.create(
        tournament=tournament, category="todo.few_referees", reminders=[{"before": 480}]
    )
    assert len(found("few_referees", at(tournament, 2, 59))) == 1
    rule.delete()
    assert found("few_referees", at(tournament, 9, 1)) == []

    dismiss(item)
    assert found("few_referees")[0].dismissed
    # One more drops out: that is worse than what was dismissed. With them back it is not.
    first.match_referees.all().delete()
    (worse,) = found("few_referees")
    assert not worse.dismissed and worse.title == f"{first.code} has no referee"
    MatchRefereeFactory(match=first, referee=referee)
    assert found("few_referees")[0].dismissed

    # The dismissal lapses once a match has enough referees: then the same gap is news again.
    second = MatchRefereeFactory(match=first, referee=eligible_referee(league))
    assert run_timed_work(tournament.pk, at(tournament, 8))
    second.delete()
    assert not found("few_referees")[0].dismissed

    # Several matches of a day are one line.
    scheduled_match(stage, start=at(tournament, 15))
    (item,) = found("few_referees")
    assert not item.dismissed and item.title == "2 matches today have too few referees"
    SoccerStageConfigFactory(stage=stage, referees_per_match=0)
    assert found("few_referees") == []


def test_only_solved_problems_lapse(tournament, stage, found, dismiss, host):
    """An unsolved one stays dismissed, and so does any other to-do."""
    semi = MatchFactory(stage=stage, status=Match.Status.CANCELLED)
    final = MatchFactory(stage=stage, home_team=None, home_placeholder=f"Winner of {semi.code}")
    dismiss(found("unfilled_match")[0])
    other = f"league:{stage.league_id}:plan"
    TodoDismissal.objects.create(tournament=tournament, key=other, dismissed_by=host)
    with CaptureQueriesContext(connection) as queries:
        assert lapse_solved(tournament, timezone.now()) == 0
    # Live scores wait for the tournament's lock.
    assert not [query for query in queries if "FOR UPDATE" in query["sql"]]
    _change(final, home_team=TeamFactory(league=stage.league))
    assert lapse_solved(tournament, timezone.now()) == 1
    assert [row.key for row in TodoDismissal.objects.all()] == [other]


def _keep(match, home, away, key="k", token=None):
    """What the API does with a refused result of a new link, or of ``token``."""
    token = token or mint_scorer_token(match)[0]
    sent = api_views._Submission(home, away, 0, key, "", False, False, False, {})
    assert kept_results.keep(token, sent, "changed")
    return token


def test_a_result_that_the_site_refused(tournament, stage, found, dismiss, host):
    first, second = MatchFactory(stage=stage), MatchFactory(stage=stage)
    step = "kept_result"
    link = _keep(first, 3, 1)
    (item,) = found(step)
    assert item.title == f"A result the referee sent for match {first.code} was not saved"
    assert "sent 3:1. The match has no result yet" in item.hint
    assert item.url.endswith("#kept-results")
    row = build_panel([item], staff=staff_snapshot(host, tournament), now=at(tournament, 8)).groups[
        0
    ]
    assert row[0] == Urgency.NOW and row[2][0].due_text == ""  # it names no time
    dismiss(item)
    assert found(step)[0].dismissed
    # Another saved result, or a newer sent one, is another question.
    report_match(first, 2, 1)
    (item,) = found(step)
    assert not item.dismissed and "The saved result is 2:1" in item.hint
    dismiss(item)
    _keep(first, 4, 1, "k2", link)
    (item,) = found(step)
    assert not item.dismissed and "sent 4:1." in item.hint

    _keep(second, 1, 0)
    (item,) = found(step)
    assert item.title.startswith("2 results that referees of ")
    assert f"{first.code} (sent 4:1, saved 2:1)" in item.hint
    _correct(first, 4, 1)
    _correct(report_match(second, 1, 0), 1, 0)
    assert found(step) == []


def test_a_refused_result_and_live_events_ask_once(tournament, stage, found, dismiss, host):
    match = report_match(MatchFactory(stage=stage), 2, 1)
    phone = SimulatedPhone(match.code)
    sent = [phone.start(), *(phone.goal() for _ in range(3))]
    batch, _ = live_events.parse_batch(phone.batch(*sent))
    live_events.store_events(match, batch, live_events.check_events(batch, match), timezone.now())
    live_events.apply_clock(match, batch, timezone.now())
    assert len(found("live_mismatch")) == 1  # 3:0
    link = _keep(match, 3, 0)
    assert found("live_mismatch") == []
    dismiss(found("kept_result")[0])
    assert found("live_mismatch") == []  # the same score: the same question
    _keep(match, 4, 0, "k2", link)
    assert found("live_mismatch") == []  # one question at a time
    dismiss(found("kept_result")[0])
    assert len(found("live_mismatch")) == 1  # a third score
    row = match.kept_results.get(state="waiting")
    kept_results.decide(match, row.pk, use=False, version=match.version, actor=host)
    assert found("kept_result") == []


def test_a_referee_in_two_matches_at_once(tournament, stage, league, found, dismiss):
    first = scheduled_match(stage, start=at(tournament, 9))
    second = scheduled_match(stage, start=at(tournament, 10))
    referee = eligible_referee(league)
    MatchRefereeFactory(match=first, referee=referee)
    MatchRefereeFactory(match=second, referee=referee)
    step = "referee_overlap"
    assert found(step) == []
    _change(second, scheduled_start=at(tournament, 9, 10))
    (item,) = found(step)
    assert item.title == f"{referee} is assigned to {first.code} and {second.code} at the same time"
    assert item.url == reverse("soccer:match_edit", args=[tournament.slug, second.number])

    dismiss(item)
    assert found(step)[0].dismissed
    third = scheduled_match(stage, start=at(tournament, 9, 20))
    MatchRefereeFactory(match=third, referee=referee)
    (item,) = found(step)
    assert not item.dismissed and item.title.startswith("3 overlapping matches share")
    # Over, or a result is in: nobody can change it any more.
    assert found(step, at(tournament, 12)) == []
    report_match(first, 1, 0)
    report_match(third, 1, 0)
    assert found(step) == []


def test_a_referee_whose_hours_no_longer_cover_a_match(tournament, stage, league, found, dismiss):
    field = open_field(tournament, end=dt.time(18))
    match = scheduled_match(stage, start=at(tournament, 9), field=field)
    referee = eligible_referee(league)  # 08:00 to 14:00
    assign_referee(match, referee)
    # Assigned outside their hours, or without any: that warned then and is no to-do.
    late = eligible_referee(league, starts_at=at(tournament, 15), ends_at=at(tournament, 16))
    assign_referee(match, late)
    assign_referee(match, RefereeFactory(tournament=tournament))
    step = "referee_hours"
    assert found(step) == []

    def move(hour, minute=0):
        match.refresh_from_db()
        change = ScheduleChange(match, match.version, at(tournament, hour, minute), field)
        change_schedule([change], confirmed_kinds=registry.CONFIRMABLE_KINDS)

    move(13, 50)  # confirmed: whoever moved it saw the warning
    assert found(step) == []
    move(9)

    row = PersonAvailability.objects.get(person=referee.person)
    _change(row, ends_at=at(tournament, 9, 10))
    (item,) = found(step)
    assert item.title == f"{referee} is assigned to {match.code} outside their hours"
    assert item.url == reverse("soccer:match_edit", args=[tournament.slug, match.number])
    dismiss(item)
    assert found(step)[0].dismissed
    _change(row, ends_at=at(tournament, 14))
    assert found(step) == []
    assert lapse_solved(tournament, at(tournament, 8))

    # Two windows that touch cover the match; hours cut short, or taken away, do not.
    _change(row, ends_at=at(tournament, 9, 10))
    rest = PersonAvailability.objects.create(
        person=referee.person, starts_at=at(tournament, 9, 10), ends_at=at(tournament, 9, 50)
    )
    assert found(step) == []
    second = scheduled_match(stage, start=at(tournament, 9, 25), field=open_field(tournament))
    assign_referee(second, referee)
    rest.delete()
    (item,) = found(step)
    assert not item.dismissed and item.title.startswith("2 matches have a referee outside")
    assert item.url.endswith("#schedule-problems")
    listed = [p for p in problems.detect(tournament) if p.kind == step]
    assert {p.match.pk for p in listed} == {match.pk, second.pk}
    assert registry.sentence(step, referee=late) in listed[0].detail
    row.delete()
    assert len(found(step)) == 1


def test_a_calendar_item_in_the_way_of_a_match(tournament, stage, found, dismiss):
    field = open_field(tournament)
    match = scheduled_match(stage, start=at(tournament, 9), field=field)
    interview = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 9),
        ends_at=at(tournament, 9, 15),
    )
    interview.teams.set([match.home_team])
    item_of = {"tournament": tournament, "kind": "other", "ends_at": at(tournament, 10)}
    tidy = TeamEvent.objects.create(name="Tidy", starts_at=at(tournament, 9), **item_of)
    _change(tidy, scheduling="try")
    (item,) = found("calendar_overlap")
    assert item.title == f"{match.code} overlaps Interview"
    dismiss(item)
    assert found("calendar_overlap")[0].dismissed
    lunch = TeamEvent.objects.create(name="Lunch", starts_at=at(tournament, 9, 10), **item_of)
    _change(lunch, scheduling="avoid")
    (item,) = found("calendar_overlap")
    assert not item.dismissed and item.title == f"{match.code} overlaps Interview and Lunch"
    second = scheduled_match(stage, start=at(tournament, 9, 30))
    assert found("calendar_overlap")[0].title.startswith("2 matches of ")
    for moved in (match, second):
        _change(moved, scheduled_start=at(tournament, 11))
    assert found("calendar_overlap") == []


def test_two_matches_on_one_field_at_once(tournament, stage, found, dismiss):
    field = open_field(tournament, name="Field 7")
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    second = scheduled_match(stage, start=at(tournament, 9, 10), field=field)
    scheduled_match(stage, start=at(tournament, 9, 10), field=open_field(tournament))
    (item,) = found("field_overlap")
    assert item.title == f"{first.code} and {second.code} are on Field 7 at the same time"
    dismiss(item)
    third = scheduled_match(stage, start=at(tournament, 9, 20), field=field)
    (item,) = found("field_overlap")
    assert not item.dismissed and item.title.startswith("3 overlapping matches share a field")
    for moved in (second, third):
        _change(moved, field=None)
    assert found("field_overlap") == []


def test_a_match_before_its_feeder_is_not_published_without_clearance(
    tournament, stage, league, found, host, client_for
):
    semi = scheduled_match(stage, start=at(tournament, 9))
    final = scheduled_match(
        stage,
        start=at(tournament, 9, 10),
        home_team=None,
        home_placeholder=f"Winner of {semi.code}",
        visibility="internal",
    )

    def publish():
        result = set_visibility(tournament, [final.pk], "publish", actor=host)
        final.refresh_from_db()
        return result.skipped

    (item,) = found("early_start")
    assert item.title == f"{final.code} starts before {semi.code} has ended"
    (skipped,) = publish()
    assert "nobody cleared that" in skipped and not final.is_published

    dismissal = reverse("tournament:todo_dismiss", args=[tournament.slug])
    page = reverse("tournament:dashboard", args=[tournament.slug])
    assert client_for("referee").post(dismissal, {"key": item.key}).status_code == 403
    committee = client_for("soccer.committee")
    # The page's own clock: the first day has not begun.
    seen = {"key": item.key, "covers": item.covers_digest}
    assert f'value="{item.covers_digest}"' in committee.get(page).content.decode()
    assert committee.post(dismissal, seen).status_code == 302
    assert "Cleared by " in committee.get(page).content.decode()
    assert publish() == [] and final.is_published

    # The clearance was for these times: another one asks again, and holds the change back.
    _change(final, scheduled_start=at(tournament, 9, 15))
    assert not found("early_start")[0].dismissed
    assert publish() and final.publish_state == "changed"
    # The earlier match has its result: nothing holds it back any more.
    report_match(semi, 1, 0)
    assert found("early_start") == [] and publish() == []


def test_the_public_never_sees_a_match_before_its_feeder_uncleared(
    tournament, stage, found, dismiss, host
):
    """The earlier match moves, on a day that runs late: its planned end is over, no result yet."""
    semi = scheduled_match(stage, start=at(tournament, 9))
    final = scheduled_match(
        stage, start=at(tournament, 10), home_team=None, home_placeholder=f"Winner of {semi.code}"
    )
    set_visibility(tournament, [semi.pk, final.pk], "publish", actor=host)
    semi.refresh_from_db()
    _change(semi, scheduled_start=at(tournament, 9, 50))

    def publish():
        return set_visibility(tournament, [semi.pk], "publish", actor=host).skipped

    assert f"{final.code.partition(':')[2] or final.code} starts before" in publish()[0]
    late = at(tournament, 10, 50)
    (item,) = found("early_start", late)
    dismiss(item)
    run_timed_work(tournament.pk, late)
    assert found("early_start", late)[0].dismissed and publish() == []


@pytest.mark.parametrize("sent", ["of the old page", "none"])
def test_a_clearance_is_only_for_what_the_person_saw(tournament, stage, found, client_for, sent):
    semi = scheduled_match(stage, start=at(tournament, 9))
    final = scheduled_match(
        stage,
        start=at(tournament, 9, 10),
        home_team=None,
        home_placeholder=f"Winner of {semi.code}",
    )
    (item,) = found("early_start")
    data = {"key": item.key}
    if sent == "of the old page":
        data["covers"] = item.covers_digest
    _change(final, scheduled_start=at(tournament, 9, 5))  # a colleague, meanwhile

    url = reverse("tournament:todo_dismiss", args=[tournament.slug])
    response = client_for("soccer.committee").post(url, data, follow=True)

    assert not TodoDismissal.objects.exists()
    (message,) = response.context["messages"]
    assert message.level_tag == "error"
    assert str(message) == (
        "These matches changed since you opened the page, so nothing was cleared. "
        "Look at them again, then press Clear."
    )


def _slot(tournament, time):
    return at(tournament, *time)


@pytest.mark.parametrize(
    ("public", "draft", "selected", "held"),
    [
        pytest.param(
            {"SF1": (9, 0), "F": (10, 0)},
            {"SF1": (10, 30), "F": (11, 30)},
            ["SF1"],
            {"SF1": "together"},
            id="only the earlier of two moved later",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (10, 0)},
            {"SF1": (8, 0), "F": (8, 30)},
            ["F"],
            {"F": "together"},
            id="only the later of two moved earlier",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (10, 0)},
            {"SF1": (10, 30), "F": "team picked by hand"},
            ["SF1"],
            {"SF1": "together"},
            id="the source changed in the draft only",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (10, 0)},
            {"SF1": (10, 30), "F": "cancelled"},
            ["SF1"],
            {"SF1": "together"},
            id="cancelled in the draft only",
        ),
        pytest.param(
            {"SF1": (9, 0), "SF2": (9, 0), "F": (10, 0)},
            {"SF1": (10, 30), "SF2": (11, 20), "F": (11, 30)},
            ["SF1", "SF2", "F"],
            {"SF1": "other held", "SF2": "other held", "F": "uncleared"},
            id="held for a second feeder",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (10, 0)},
            {"SF1": "other field", "F": (9, 10)},
            ["SF1"],
            {},
            id="an unrelated change, early in the draft only",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (9, 10)},
            {"SF1": "other field"},
            ["SF1"],
            {},
            id="an unrelated change to the feeder of a public early match",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (9, 10)},
            {"F": "other field"},
            ["F"],
            {"F": "uncleared"},
            id="a change to a public early match",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (9, 10)},
            {"SF1": "internal", "F": "internal"},
            ["F"],
            {"F": "uncleared"},
            id="the match it waits for is not public",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (9, 10)},
            {"SF1": "other field", "F": "internal"},
            ["SF1"],
            {},
            id="an unrelated change, the early match is not public",
        ),
        pytest.param(
            {"SF1": (9, 0), "F": (9, 10)},
            {"SF1": (10, 30)},
            ["SF1"],
            {"SF1": "uncleared"},
            id="a new time in a pair that is early in public",
        ),
        pytest.param(
            {"QF": (8, 0), "SF1": (11, 0), "F": (12, 0)},
            {"QF": (8, 50), "SF1": (9, 0), "F": (10, 0)},
            ["QF", "SF1", "F"],
            {"SF1": "uncleared", "F": "other held"},
            id="three rounds: the match before it is held",
        ),
        pytest.param(
            {"QF": (8, 0), "SF1": (9, 0), "F": (11, 0)},
            {"QF": (10, 30), "SF1": (10, 40), "F": "other field"},
            ["QF", "SF1", "F"],
            {"QF": "other held", "SF1": "uncleared"},
            id="three rounds: an unrelated change to the last",
        ),
    ],
)
def test_publishing_judges_what_the_public_would_see(
    tournament, stage, host, public, draft, selected, held
):
    rows = {}
    for label, time in public.items():
        values = {"code": f"SO#{stage.order}:{label}", "visibility": "internal"}
        if label == "SF1" and "QF" in rows:
            values |= {"home_team": None, "home_placeholder": f"Winner of {rows['QF'].code}"}
        if label == "F":
            values |= {"home_team": None, "home_placeholder": f"Winner of {rows['SF1'].code}"}
            if "SF2" in rows:
                values |= {
                    "away_team": None,
                    "away_placeholder": f"Winner of {rows['SF2'].code}",
                }
        rows[label] = scheduled_match(stage, start=_slot(tournament, time), **values)
    publish_quietly(Match.objects.filter(pk__in=[m.pk for m in rows.values()]))
    for label, change in draft.items():
        rows[label].refresh_from_db()
        if change == "other field":
            _change(rows[label], field=open_field(tournament))
        elif change == "internal":
            _change(rows[label], visibility="internal", published_snapshot=None)
        elif change == "cancelled":
            _change(rows[label], status=Match.Status.CANCELLED)
        elif change == "team picked by hand":
            team = TeamFactory(league=stage.league)
            _change(rows[label], home_team=team, home_placeholder="")
        else:
            _change(rows[label], scheduled_start=_slot(tournament, change))

    result = set_visibility(tournament, [rows[x].pk for x in selected], "publish", actor=host)

    says = {" together": "together", "in the to-dos": "uncleared", "has ended": "other held"}
    kinds = {
        text.partition(":")[0]: next(kind for end, kind in says.items() if text.endswith(end))
        for text in result.skipped
    }
    assert kinds == held
    assert result.changed == len(selected) - len(held)


def test_the_access_of_a_controller_that_ends_too_early(tournament, stage, league, found, host):
    token, _secret = mint(tournament, host)
    _change(token, expires_at=at(tournament, 20))
    assert found("controller_access") == []  # nobody uses it
    _change(token, last_used_at=at(tournament, 7))
    (item,) = found("controller_access")
    assert "ends before the last day is over" in item.title and item.league is None
    assert "has ended" in found("controller_access", at(tournament, 21))[0].title
    after = at(tournament, 1) + (tournament.end_date - tournament.start_date) + dt.timedelta(days=1)
    assert found("controller_access", after) == []
    other, _secret = mint(tournament, host, league=league)
    _change(other, expires_at=after)
    assert found("controller_access")  # it is limited to one league
    _change(mint(tournament, host)[0], expires_at=after)  # and this one to nothing
    assert found("controller_access") == []
    _change(token, league=league, expires_at=at(tournament, 20))
    other.delete()
    assert found("controller_access") == []


def test_a_knockout_match_whose_feeder_gave_it_no_team(tournament, stage, league, found):
    semi = MatchFactory(stage=stage)
    final = MatchFactory(stage=stage, home_team=None, home_placeholder=f"Winner of {semi.code}")
    assert found("unfilled_match") == []
    _change(semi, status=Match.Status.CANCELLED)
    (item,) = found("unfilled_match")
    assert item.title == f"{final.code} still waits for a team"
    assert f"{semi.code} (cancelled)" in item.hint
    assert item.url.endswith("#match-teams")
    _change(final, home_team=TeamFactory(league=league))
    assert found("unfilled_match") == []


def test_a_waiting_knockout_match_appears_the_set_time_after_the_one_before(
    tournament, stage, league, found
):
    semi = report_match(MatchFactory(stage=stage), 2, 0)
    MatchFactory(stage=stage, home_team=None, home_placeholder=f"Winner of {semi.code}")
    ReminderRule.objects.create(
        tournament=tournament, category="todo.unfilled_match", reminders=[{"after_s": 1200}]
    )
    (item,) = found("unfilled_match", semi.reported_at + 19 * MINUTE)
    assert item.hidden
    assert not found("unfilled_match", semi.reported_at + 20 * MINUTE)[0].hidden
    # When a cancelled match ended is not known: no wait.
    other = MatchFactory(stage=stage, status=Match.Status.CANCELLED)
    MatchFactory(stage=stage, home_team=None, home_placeholder=f"Winner of {other.code}")
    assert not found("unfilled_match", semi.reported_at)[0].hidden


@pytest.fixture
def advanced(league):
    """Three teams played a round robin, and Advance took the best two into the final."""
    source = StageFactory(league=league, name="Groups", stage_type="round_robin", order=1)
    SoccerStageConfigFactory(stage=source)
    target = StageFactory(league=league, name="Final", stage_type="single_elim", order=2)
    SoccerStageConfigFactory(stage=target, se_bracket_size=2, seed_source_stage=source)
    ada, bob, cem = (TeamFactory(league=league, name=name) for name in ("Ada", "Bob", "Cem"))
    for team in (ada, bob, cem):
        StageEntryFactory(stage=source, team=team)
    report_match(MatchFactory(stage=source, home_team=ada, away_team=bob), 3, 0)
    report_match(MatchFactory(stage=source, home_team=ada, away_team=cem), 3, 0)
    decider = report_match(MatchFactory(stage=source, home_team=bob, away_team=cem), 2, 0)

    def advance(*teams):
        auto_seed_from_source(target, selected_team_ids=[team.pk for team in teams])
        MatchFactory(stage=target, home_team=teams[0], away_team=teams[1])
        return target.league.stages.select_related("soccer_config").get(pk=target.pk)

    return advance, (ada, bob, cem), decider


def _correct(match, home, away):
    points = Match.auto_points_for(home, away, match.stage.league.scoring())
    _change(
        match,
        home_goals=home,
        away_goals=away,
        home_points=points[0],
        away_points=points[1],
        reported_at=timezone.now(),
    )


def test_a_corrected_result_that_changes_who_goes_on(advanced, found, dismiss):
    advance, (ada, bob, cem), decider = advanced
    target = advance(ada, bob)
    step = "changed_qualifiers"
    assert found(step) == []
    _correct(decider, 3, 0)  # another score, the same teams go on
    assert found(step) == []
    _correct(decider, 0, 2)
    (item,) = found(step)
    assert item.title == "Check the teams of Final: a result of Groups changed"
    assert "Cem now qualifies but is not in it; Bob is in it" in item.hint
    dismiss(item)
    assert found(step)[0].dismissed
    StageEntry.objects.get(stage=target, team=bob).delete()
    StageEntryFactory(stage=target, team=cem)
    assert found(step) == []


def test_teams_picked_by_hand_raise_nothing(advanced, django_assert_num_queries):
    advance, (ada, _bob, cem), decider = advanced
    target = advance(ada, cem)  # Bob qualified, the host took Cem
    with django_assert_num_queries(1):  # nothing is ranked
        assert changed_qualifiers([target]) == []
    _correct(decider, 4, 0)
    assert changed_qualifiers([target]) == []
    _correct(decider, 0, 4)  # now Cem qualifies, who is in it
    assert changed_qualifiers([target]) == []


@pytest.mark.parametrize(
    ("teams", "sent", "saved", "waits"),
    [
        ("planned", (2, 1), None, True),
        ("planned", (2, 1), (2, 1), False),
        ("swapped", (1, 2), (2, 1), False),  # the controller's home side is the away team
        ("planned", (2, 1), (1, 2), True),
        ("others", (2, 1), (2, 1), True),
    ],
)
def test_a_final_score_of_a_controller(
    tournament, stage, league, host, client_for, teams, sent, saved, waits
):
    match = MatchFactory(stage=stage)
    if saved:
        report_match(match, *saved)
    played = [match.home_team, match.away_team]
    if teams == "swapped":
        played.reverse()
    if teams == "others":
        played[0] = TeamFactory(league=league, name="Dora")
    token, _secret = mint(tournament, host)
    status = ControllerUpdate.Status
    event = ControllerUpdate.objects.create(
        tournament=tournament,
        token=token,
        event_id="final",
        source="gc",
        session="s",
        seq=1,
        sent_at=timezone.now(),
        payload={"score": {"home": sent[0], "away": sent[1]}},
        match=match,
        home_team=played[0],
        away_team=played[1],
        status=status.OTHER_TEAMS if teams == "others" else status.APPLIED,
        is_final=True,
        final_state=ControllerUpdate.Final.STAGED,
    )

    page = reverse("tournament:dashboard", args=[tournament.slug])
    title = f"A final score of match {match.code} from the controller waits for you"
    organizer = client_for("host")
    assert title not in organizer.get(page).content.decode()  # the referee may still send theirs
    ControllerUpdate.objects.filter(pk=event.pk).update(received_at=timezone.now() - 6 * MINUTE)
    text = organizer.get(page).content.decode()
    assert (title in text) == waits
    if teams == "others":
        assert "Dora and" in text
    assert title not in client_for("soccer.committee").get(page).content.decode()
