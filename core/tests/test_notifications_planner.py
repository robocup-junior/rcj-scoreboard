"""Reminders and change notices (#184, PR 3). The planner takes ``now`` as an argument."""

import datetime as dt

import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
)
from core.notifications import optin as optins
from core.notifications.planner import plan_all, plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

UTC = dt.UTC


class raw:
    """Queryset updates in test setup bypass the audit trail on purpose."""

    def __init__(self, qs):
        self.qs = qs

    def update(self, **fields):
        with unlogged_writes("test data: the tests move schedules with queryset updates"):
            return self.qs.update(**fields)


def at(hour, minute=0, day=0):
    return dt.datetime(2030, 3, 14 + day, hour, minute, tzinfo=UTC)


def set_rule(
    tournament,
    category="",
    before=(),
    minimum=(),
    *,
    discipline="",
    league=None,
    team=None,
    item_key="",
):
    """Write the rule of one level (the same selectors replace it)."""
    from core.models import ReminderRule
    from core.notifications import reminders

    rule, _ = ReminderRule.objects.update_or_create(
        tournament=tournament,
        category=category,
        discipline=discipline,
        league=league,
        team=team,
        item_key=item_key,
        defaults={
            "reminders": reminders.as_entries(list(before)),
            "minimum": reminders.as_entries(list(minimum)),
        },
    )
    return rule


@pytest.fixture
def world():
    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    conf = NotificationSettings.objects.create(
        tournament=tournament,
        enabled=True,
        batch_minutes=10,
    )
    # One reminder 30 minutes before, so these tests need not count three.
    for category in ("match", "shift"):
        set_rule(tournament, category, [30])
    league = LeagueFactory(tournament=tournament, abbrev="SO")
    stage = StageFactory(league=league, status="open")
    home = TeamFactory(league=league, name="Home FC")
    away = TeamFactory(league=league, name="Away FC")
    home.contacts.create(email="h@example.test", kind="mentor")
    optins.record_optin(tournament, "h@example.test", source="host")
    field = FieldFactory(tournament=tournament, name="Table 3")
    match = MatchFactory(
        stage=stage, home_team=home, away_team=away, scheduled_start=at(14, 0), field=field
    )

    class W:
        pass

    w = W()
    w.__dict__.update(
        tournament=tournament,
        conf=conf,
        league=league,
        stage=stage,
        home=home,
        away=away,
        field=field,
        match=match,
    )
    return w


def plan(w, now, **kw):
    return plan_tournament(w.tournament, now, **kw)


def deliveries(kind=None):
    qs = OutboundEmail.objects.all()
    return qs.filter(kind=kind) if kind else qs


# --- baseline and reminders -------------------------------------------------------------


def test_a_first_time_recipient_is_baselined_silently(world):
    plan(world, at(8))
    assert not deliveries()
    assert NotifiedItemState.objects.filter(email="h@example.test").exists()


def test_reminder_goes_out_exactly_at_start_minus_lead_and_not_again(world):
    plan(world, at(8))
    plan(world, at(13, 29))
    assert not deliveries()
    plan(world, at(13, 30))
    reminder = deliveries("reminder").get()
    assert reminder.to_email == "h@example.test" and "Away FC" in reminder.payload["lines"][0]
    assert reminder.payload["expires_at"] == at(14).isoformat()
    assert list(reminder.teams.all()) == [world.home]
    assert reminder.team == world.home and reminder.team_name == world.home.name
    assert reminder.sport == world.home.league.league_type
    plan(world, at(13, 31))
    plan(world, at(13, 31))
    assert deliveries("reminder").count() == 1


def test_a_moved_match_gets_a_new_reminder_for_the_new_start_with_the_change_merged(world):
    plan(world, at(8))
    plan(world, at(13, 30))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(15, 0))
    plan(world, at(14, 40))  # inside the new lead window
    _first, second = deliveries("reminder").order_by("id")
    assert "15:00" in second.subject
    assert any("moved from" in line for line in second.payload["lines"])
    assert not deliveries("change")


def test_notifier_down_until_five_minutes_before_still_sends_and_after_start_drops(world):
    plan(world, at(8))
    plan(world, at(13, 55))
    assert deliveries("reminder").count() == 1
    plan(world, at(14, 1))  # started: nothing new, item state dropped
    assert deliveries("reminder").count() == 1


def test_no_reminder_after_the_start_when_none_was_sent(world):
    plan(world, at(8))
    plan(world, at(14, 5))
    assert not deliveries()


def test_reminders_can_be_switched_off(world):
    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(reminders_enabled=False)
    plan(world, at(8))
    plan(world, at(13, 40))
    assert not deliveries()


def test_a_member_without_an_optin_gets_nothing(world):
    world.home.contacts.create(email="member@example.test", kind="member")
    plan(world, at(8))
    plan(world, at(13, 40))
    assert set(deliveries().values_list("to_email", flat=True)) == {"h@example.test"}


# --- what never sends -------------------------------------------------------------------------


def test_internal_matches_never_send(world):
    world.match.visibility = "internal"
    world.match.save()
    plan(world, at(8))
    plan(world, at(13, 40))
    assert not deliveries()


def test_disabled_archived_and_out_of_window_tournaments_plan_nothing(world):
    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(enabled=False)
    assert plan_all(at(13, 40)) == 0
    raw(NotificationSettings.objects.filter(pk=world.conf.pk)).update(enabled=True)
    assert plan_all(at(13, 40, day=10)) == 0  # outside the dates
    world.tournament.is_archived = True
    world.tournament.save()
    assert plan_all(at(13, 40)) == 0
    assert not deliveries()


def test_plan_all_queues_in_the_window(world):
    plan_all(at(8))
    assert plan_all(at(13, 40)) == 1


# --- change batching ------------------------------------------------------------------------------


def change_world(world):
    plan(world, at(8))  # baseline


def move(world, hour, minute=0):
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(hour, minute))


def test_three_changes_in_the_window_make_one_message_with_the_final_state(world):
    change_world(world)
    move(world, 15)
    plan(world, at(9, 0))
    move(world, 16)
    plan(world, at(9, 4))
    move(world, 17)
    plan(world, at(9, 9))
    assert not deliveries()
    plan(world, at(9, 10))
    change = deliveries("change").get()
    assert len(change.payload["lines"]) == 1
    assert "17:00" in change.payload["lines"][0] and "14:00" in change.payload["lines"][0]
    plan(world, at(9, 30))
    assert deliveries("change").count() == 1


def test_a_change_and_its_revert_send_nothing(world):
    change_world(world)
    move(world, 15)
    plan(world, at(9, 0))
    move(world, 14)
    plan(world, at(9, 5))
    plan(world, at(9, 30))
    assert not deliveries("change")


def test_change_to_a_started_or_reported_match_gives_nothing(world):
    change_world(world)
    raw(Match.objects.filter(pk=world.match.pk)).update(
        scheduled_start=at(9, 0), status="completed"
    )
    plan(world, at(9, 30))
    assert not deliveries()


def test_cancelled_gives_one_notice_and_no_reminder(world):
    change_world(world)
    raw(Match.objects.filter(pk=world.match.pk)).update(status="cancelled")
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    plan(world, at(13, 40))
    change = deliveries("change").get()
    assert change.payload["lines"][0].startswith("Cancelled")
    assert not deliveries("reminder")


def test_field_change_is_named(world):
    change_world(world)
    other = FieldFactory(tournament=world.tournament, name="Table 9")
    raw(Match.objects.filter(pk=world.match.pk)).update(field=other)
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    line = deliveries("change").get().payload["lines"][0]
    assert "Table 3" in line and "Table 9" in line


def test_a_placeholder_opponent_filled_in_says_so(world):
    world.match.away_team = None
    world.match.away_placeholder = "Winner of A"
    raw(Match.objects.filter(pk=world.match.pk)).update(
        away_team=None, away_placeholder="Winner of A"
    )
    change_world(world)
    raw(Match.objects.filter(pk=world.match.pk)).update(away_team=world.away, away_placeholder="")
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    assert "your opponent is Away FC" in deliveries("change").get().payload["lines"][0]


def test_newly_added_and_removed_matches(world):
    change_world(world)
    other = MatchFactory(
        stage=world.stage, home_team=world.home, scheduled_start=at(16), field=world.field
    )
    Match.objects.filter(pk=world.match.pk).delete()
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    lines = deliveries("change").get().payload["lines"]
    assert any(line.startswith("New:") for line in lines)
    assert any(line.startswith("No longer on your schedule") for line in lines)
    assert other.pk


def test_an_item_added_and_removed_inside_the_window_sends_nothing(world):
    change_world(world)
    extra = MatchFactory(
        stage=world.stage, home_team=world.home, scheduled_start=at(16), field=world.field
    )
    plan(world, at(9, 0))
    extra.delete()
    plan(world, at(9, 5))
    plan(world, at(9, 30))
    assert not deliveries("change")


def test_referee_added_and_unassigned(world):
    ref_user = make_caller("viewer", world.tournament)
    referee = RefereeFactory(tournament=world.tournament, person__user=ref_user)
    optins.record_optin(world.tournament, ref_user.email, source="host")
    plan(world, at(8))
    assignment = MatchRefereeFactory(match=world.match, referee=referee)
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    change = deliveries("change").get(to_email=ref_user.email)
    assert change.for_referee and change.payload["lines"][0].startswith("New: Refereeing")
    assert "Table 3" in change.payload["lines"][0]
    assignment.delete()
    plan(world, at(10, 0))
    plan(world, at(10, 10))
    assert deliveries("change").filter(to_email=ref_user.email).count() == 2


def test_team_messages_never_carry_referee_names_contacts_or_tokens(world):
    referee = RefereeFactory(
        tournament=world.tournament,
        person__first_name="Rex",
        person__last_name="Whistle",
        person__user=make_caller("viewer", world.tournament),
    )
    MatchRefereeFactory(match=world.match, referee=referee)
    world.home.contacts.create(email="other-contact@example.test", kind="member")
    change_world(world)
    move(world, 15)
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    plan(world, at(14, 40))
    for d in deliveries().filter(to_email="h@example.test"):
        blob = str(d.payload) + d.subject
        assert "Whistle" not in blob and "other-contact" not in blob
        assert "token" not in blob.lower()


# --- late changes ------------------------------------------------------------------------------------


def test_a_late_change_sends_at_the_end_of_the_batching_window(world):
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(10, 0, day=1))
    plan(world, at(20))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(11, 0, day=1))
    plan(world, at(23, 0))
    assert not deliveries("change")
    plan(world, at(23, 9))
    assert not deliveries("change")
    plan(world, at(23, 10))
    assert deliveries("change").count() == 1


def test_an_urgent_change_goes_out_before_the_batching_window_ends(world):
    # The one "Minimum rest before match" setting is also the urgent window (an hour here).
    set_short_notice(world, 60)
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(23, 35))
    plan(world, at(20))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(23, 40))
    plan(world, at(23, 0))
    assert deliveries("change").count() == 1


def set_short_notice(world, minutes):
    """The one tournament-wide short-notice number (Scheduling settings)."""
    template = world.tournament.schedule_template
    template.rest_threshold_minutes = minutes  # the one "Minimum rest before match" setting
    template.save(update_fields=["rest_threshold_minutes"])


def test_is_urgent_is_true_for_an_item_starting_within_the_window(world):
    from core.notifications.items import Item
    from core.notifications.planner import is_urgent

    set_short_notice(world, 45)
    soon = Item(key="a", scope=("team", 1), title="", start=at(14, 44), fp={})
    later = Item(key="b", scope=("team", 1), title="", start=at(14, 46), fp={})
    assert is_urgent(soon, at(14, 0), world.conf)
    assert not is_urgent(later, at(14, 0), world.conf)
    assert not is_urgent(
        Item(key="c", scope=("team", 1), title="", start=None, fp={}), at(14, 0), world.conf
    )


def test_the_urgent_window_is_the_short_notice_setting(world):
    set_short_notice(world, 15)
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(23, 35))
    plan(world, at(20))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(23, 40))
    plan(world, at(23, 0))
    assert not deliveries("change")  # 40 minutes ahead is not urgent now
    plan(world, at(23, 5))
    assert not deliveries("change")
    set_short_notice(world, 45)
    plan(world, at(23, 6))
    assert deliveries("change").count() == 1  # now within the window: urgent


# --- the per-recipient cap ----------------------------------------------------------------------------


@override_settings(NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR=1)
def test_a_recipient_at_the_cap_keeps_changes_pending_for_the_next_window(world):
    change_world(world)
    move(world, 15)
    plan(world, at(9, 0))
    plan(world, at(9, 10))
    assert deliveries("change").count() == 1
    OutboundEmail.objects.update(created_at=at(9, 10))
    move(world, 16)
    plan(world, at(9, 20))
    plan(world, at(9, 31))
    assert deliveries("change").count() == 1  # held: one an hour
    assert NotifiedItemState.objects.get(email="h@example.test").pending_since is not None
    plan(world, at(10, 11))  # the hour is over: the held change goes out
    assert deliveries("change").count() == 2


# --- opt-outs and removed people -----------------------------------------------------------------------


@pytest.mark.parametrize("tracking", ["open", "click"])
@pytest.mark.parametrize("queue_age_minutes", [0, 90])
@override_settings(NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR=1)
def test_tracked_change_mail_still_reserves_the_recipient_cap(
    world, client, monkeypatch, tracking, queue_age_minutes
):
    from django.urls import reverse

    from core.notifications import outbox

    change_world(world)
    move(world, 15)
    plan(world, at(9))
    plan(world, at(9, 10))
    first = deliveries("change").get()
    OutboundEmail.objects.filter(pk=first.pk).update(
        created_at=at(9, 10) - dt.timedelta(minutes=queue_age_minutes)
    )
    monkeypatch.setattr("django.utils.timezone.now", lambda: at(9, 10))
    with override_settings(PUBLIC_BASE_URL="https://scoreboard.example.test"):
        assert outbox.drain(at(9, 10)).sent == 1
    first.refresh_from_db()
    if tracking == "open":
        response = client.get(reverse("core:mail_open", args=[first.tracking_token]))
        assert response.status_code == 200
    else:
        key = next(iter(first.click_map))
        response = client.get(reverse("core:mail_click", args=[first.tracking_token, key]))
        assert response.status_code == 302
    first.refresh_from_db()
    assert first.status == ("opened" if tracking == "open" else "clicked")

    move(world, 16)
    plan(world, at(9, 20))
    plan(world, at(9, 31))

    assert deliveries("change").count() == 1
    assert NotifiedItemState.objects.get(email="h@example.test").pending_since is not None
    plan(world, at(10, 11))
    assert deliveries("change").count() == 2


def test_opted_out_removed_and_deactivated_people_stop_getting_mail(world):
    plan(world, at(8))
    optin = NotificationOptIn.objects.get()
    optins.opt_out(optin)
    plan(world, at(13, 40))
    assert not deliveries()
    optins.record_optin(world.tournament, "h@example.test", source="self")
    world.home.contacts.all().delete()
    plan(world, at(13, 41))
    assert not deliveries()


def test_changes_off_for_a_person_syncs_state_without_mail(world):
    plan(world, at(8))
    raw(NotificationOptIn.objects.all()).update(changes=False)
    move(world, 15)
    plan(world, at(9, 0))
    plan(world, at(9, 30))
    assert not deliveries("change")
    state = NotifiedItemState.objects.get(email="h@example.test")
    assert state.pending_since is None and state.notified_fp == state.current_fp


# --- races and scale ------------------------------------------------------------------------------------


def test_planning_twice_at_the_same_moment_queues_one_reminder(world):
    plan(world, at(8))
    plan(world, at(13, 40))
    # Simulate a racing planner that read the state before the first one committed.
    NotifiedItemState.objects.update(reminded_for=None)
    plan(world, at(13, 40))
    assert deliveries("reminder").count() == 1


def test_dry_run_writes_nothing(world):
    plans = plan(world, at(8), dry_run=True)
    assert plans and not NotifiedItemState.objects.exists()


def _bulk_world(teams):
    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league, status="open")
    created = [TeamFactory(league=league) for _ in range(teams)]
    for i, team in enumerate(created):
        email = f"c{i}@example.test"
        team.contacts.create(email=email, kind="mentor")
        optins.record_optin(tournament, email, source="host")
    for i in range(0, teams - 1, 2):
        MatchFactory(
            stage=stage, home_team=created[i], away_team=created[i + 1], scheduled_start=at(14)
        )
    return tournament


def test_the_number_of_queries_does_not_grow_with_the_number_of_teams():
    counts = []
    for teams in (20, 60):
        tournament = _bulk_world(teams)
        plan_tournament(tournament, at(8))
        with CaptureQueriesContext(connection) as ctx:
            plan_tournament(tournament, at(13, 50))
        counts.append(len(ctx))
        assert OutboundEmail.objects.filter(tournament=tournament).count() == teams
    assert counts[0] == counts[1], counts


def test_a_full_pass_plans_and_sends_the_reminder(world, settings):
    from django.core import mail

    from core.notifications.passes import run_pass

    settings.PUBLIC_BASE_URL = "https://x.example.test"
    run_pass(at(8))
    result = run_pass(at(13, 40))
    assert result.drain.sent == 1
    body = mail.outbox[0].body
    assert "Away FC" in body and "Table 3" in body and "/notify/" in body


def test_a_referee_known_only_by_login_email_has_items():
    from django.utils import timezone

    from core.notifications.items import soccer_referee_items
    from core.tests.factories import LeagueFactory, StageFactory
    from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

    referee = RefereeFactory(person__email="ref@example.test", person__user=None)
    stage = StageFactory(league=LeagueFactory(tournament=referee.tournament), status="open")
    MatchRefereeFactory(
        referee=referee, match=MatchFactory(stage=stage, scheduled_start=timezone.now())
    )
    assert [i.scope for i in soccer_referee_items(referee.tournament)] == [("referee", referee.pk)]


# --- V2-2: one broken tournament, long keys and titles ------------------------------------


def test_fit_key_leaves_short_keys_and_hashes_long_ones():
    from core.notifications.planner import fit_key

    assert fit_key("rem:1:a@b.test:x:y") == "rem:1:a@b.test:x:y"
    long = "rem:1:" + "a" * 254 + ":k"
    fitted = fit_key(long)
    assert len(fitted) <= 255 and fitted == fit_key(long) and fitted != fit_key(long + "x")


def test_long_titles_and_addresses_fit_the_columns(world):
    world.home.name = "H" * 120
    world.home.save()
    world.away.name = "A" * 120
    world.away.save()
    long_email = "x" * 240 + "@e.test"
    world.home.contacts.create(email=long_email, kind="mentor")
    optins.record_optin(world.tournament, long_email, source="host")
    plan(world, at(8))
    plan(world, at(13, 40))
    assert all(len(s.title) <= 200 for s in NotifiedItemState.objects.all())
    keys = [d.dedupe_key for d in deliveries("reminder")]
    assert len(keys) == 2 and all(len(k) <= 255 for k in keys)


def test_one_failing_tournament_does_not_stop_the_others(world, monkeypatch):
    from core.notifications import planner as planner_mod

    other = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    NotificationSettings.objects.create(tournament=other, enabled=True)
    plan_all(at(8))  # baseline both before anything breaks
    real = planner_mod.plan_tournament
    seen = []

    def flaky(tournament, *a, **k):
        seen.append(tournament.pk)
        if len(seen) == 1:  # the first one tried breaks; the second must still be planned
            raise RuntimeError("boom")
        return real(tournament, *a, **k)

    monkeypatch.setattr(planner_mod, "plan_tournament", flaky)
    with pytest.raises(planner_mod.PlanningFailed):
        plan_all(at(13, 40))
    assert set(seen) == {world.tournament.pk, other.pk}
    assert len(seen) == 2


def test_opting_in_again_baselines_instead_of_reporting_changes_made_while_opted_out(world):
    plan(world, at(8))
    optins.opt_out(NotificationOptIn.objects.get())
    plan(world, at(9))
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(15, 0))
    optins.record_optin(world.tournament, "h@example.test", source="self")
    plan(world, at(9, 30))
    assert not deliveries("change")
    assert not deliveries()
    raw(Match.objects.filter(pk=world.match.pk)).update(scheduled_start=at(16, 0))
    plan(world, at(9, 40))
    plan(world, at(9, 50))  # the batch window (10 minutes) has passed
    assert deliveries("change").count() == 1
