"""Publishing with unpublished changes (2026-11-04): a published match keeps a snapshot of what
teams and the public see; saving changes the working values only; "Publish changes" copies them
over, and that is the only moment followers are told."""

import datetime as dt
import json
import re

import icalendar
import pytest
from auditlog.models import LogEntry
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.archive import TournamentArchived
from core.ical import links
from core.models import NotificationOptIn, OutboundEmail, Stage, TeamContact
from core.notifications.items import display_opponent, soccer_referee_items, soccer_team_items
from core.notifications.planner import plan_tournament
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.stage_summary import fixture_summaries
from core.teams.schedule import team_schedule
from core.tests.factories import StageEntryFactory, StageFactory, UserFactory
from soccer.calendar.ical import _referee_items
from soccer.fixtures import generate_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, LeagueScheduleOverrides, Match, ScheduleTemplate
from soccer.publish import matches as publishing
from soccer.publish.snapshot import CHANGED, INTERNAL, PUBLISHED, published_view, snapshot_of
from soccer.schedule.changes import ScheduleChangeError, swap_match_slots
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    SoccerStageConfigFactory,
    report_match,
)
from soccer.tests.publish_changes_helpers import _fresh_cache as _fresh_cache
from soccer.tests.publish_changes_helpers import at, publish, resave
from soccer.tests.publish_changes_helpers import world as world
from soccer.views.display import upcoming_matches
from tests.audit_guard import unlogged_writes
from tests.calendar_tokens import with_tokens
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def public_start(w, team):
    rows = team_schedule(team, public=True)["upcoming"]
    return [(r.when, r.venue) for r in rows]


def plan(w, now):
    return plan_tournament(w.t, now)


def change_notices():
    return OutboundEmail.objects.filter(kind="change")


def publish_url(w):
    return reverse(
        "soccer:stage_publish", kwargs={"slug": w.t.slug, "abbrev": "SO", "pk": w.stage.pk}
    )


def _referee(world, email="ref@example.test", **kw):
    return RefereeFactory(tournament=world.t, person__email=email, **kw)


# --- states and the snapshot -------------------------------------------------------------


def facet_publishing_keeps_a_snapshot_and_the_three_states(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    same = world.match(2, home_team=world.mine, away_team=world.third)
    assert m.publish_state == INTERNAL and m.published_snapshot is None
    publish(world, m, same)
    m.refresh_from_db()
    assert m.publish_state == PUBLISHED
    assert m.published_snapshot == snapshot_of(m)
    assert m.published_snapshot["field"] == world.t3.pk
    assert m.published_snapshot["home_team"] == world.mine.pk
    resave(m, scheduled_start=at(16))
    assert m.publish_state == CHANGED
    assert m.unpublished_changes == ["start time"]
    resave(m, scheduled_start=at(14))  # changed back: nothing differs any more
    assert m.publish_state == PUBLISHED
    resave(same, home_team=world.rival)
    assert same.unpublished_changes == ["home team"]
    resave(same, home_team=world.mine)

    # Publishing a changed match updates its snapshot, audited per match; an unchanged one is left.
    same.refresh_from_db()
    stamp = same.published_at
    resave(m, field=world.t5)
    before = LogEntry.objects.filter(object_pk=str(m.pk)).count()
    result = publishing.publish_changes(world.t)
    assert result.changed == 1
    m.refresh_from_db()
    same.refresh_from_db()
    assert m.publish_state == PUBLISHED and m.published_snapshot["field"] == world.t5.pk
    assert same.published_at == stamp
    entries = LogEntry.objects.filter(object_pk=str(m.pk)).order_by("-pk")
    assert entries.count() == before + 1
    assert "published_snapshot" in entries[0].changes_dict

    # The published view is read-only and does not touch the row.
    resave(m, scheduled_start=at(16), field=world.t3)
    (view,) = published_view(Match.objects.filter(pk=m.pk))
    assert view.scheduled_start == at(14) and view.field == world.t5
    with pytest.raises(RuntimeError):
        view.save()
    m.refresh_from_db()
    assert m.scheduled_start == at(16)

    # Unpublishing removes the snapshot; publishing again makes a new one.
    publishing.set_visibility(world.t, [m.pk], publishing.UNPUBLISH)
    m.refresh_from_db()
    assert m.publish_state == INTERNAL and m.published_snapshot is None and m.published_at is None
    publish(world, m)
    m.refresh_from_db()
    assert m.published_snapshot["start"] == at(16).isoformat()

    # A cancelled published match can be republished (v8-2) and made internal again.
    resave(m, status=Match.Status.CANCELLED)
    result = publishing.set_visibility(world.t, [m.pk], publishing.REPUBLISH)
    assert result.changed == 1 and not result.skipped
    m.refresh_from_db()
    assert m.published_snapshot["cancelled"] is True
    assert publishing.set_visibility(world.t, [m.pk], publishing.UNPUBLISH).changed == 1

    # Referees, results and comments are not part of the snapshot.
    resave(same, comment="staff only")
    report_match(same, 2, 1)
    same.refresh_from_db()
    assert same.status == "completed" and same.publish_state == PUBLISHED


# --- saving without publishing -----------------------------------------------------------


def _todo_item(world):
    ctx = TodoContext.load(world.t, staff=StaffSnapshot(everything=True), leagues=[world.league])
    return next(
        (i for i in league_todo(world.league, ctx=ctx) if i.step == "publish_changes"), None
    )


def facet_a_save_without_publish_shows_published_values_to_readers_until_published(
    world, host_client
):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    user = UserFactory(email="ref@example.test")
    ref = _referee(world, person__user=user)
    MatchRefereeFactory(match=m, referee=ref)
    publish(world, m)
    assert _todo_item(world) is None
    resave(m, scheduled_start=at(16), field=world.t5)

    # Teams and the public: the published values.
    assert public_start(world, world.mine) == [(at(14), "Table 3")]
    assert [(x.scheduled_start, x.home_team) for x in upcoming_matches(world.t)] == [
        (at(14), world.mine)
    ]
    league_page = reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    public_up = Client().get(league_page).context["upcoming_matches"]
    assert [(x.scheduled_start, x.field) for x in public_up] == [(at(14), world.t3)]
    # Staff: the working values, marked.
    staff_up = host_client.get(league_page).context["upcoming_matches"]
    assert [(x.scheduled_start, x.field) for x in staff_up] == [(at(16), world.t5)]
    # The stage schedule page sends everyone to the fixtures calendar (P-C11), banner included.
    page = host_client.get(
        reverse(
            "soccer:stage_schedule",
            kwargs={"slug": world.t.slug, "abbrev": "SO", "pk": world.stage.pk},
        ),
        follow=True,
    )
    assert "1 match has changes not published" in page.content.decode()
    table = host_client.get(publish_url(world)).content.decode()
    assert "Published, changed since" in table and "Publish all" not in table
    assert "start time, field" in table
    # The to-do item links the changes to the publish table.
    todo = _todo_item(world)
    assert todo.title == "Publish 1 change in SO \u00b7 Swiss"
    assert todo.url == (
        reverse("tournament:calendar", kwargs={"slug": world.t.slug}) + f"?stage={world.stage.pk}"
    )

    # The team and league feeds and the portal read the snapshot.
    link = links.get_or_create_link(world.t, "team", team=world.mine)[0]
    league_link = links.get_or_create_link(world.t, "league", league=world.league)[0]

    def events(token):
        response = Client().get(reverse("core:ical_feed", args=[token]))
        assert response.status_code == 200
        return list(icalendar.Calendar.from_ical(response.content).walk("VEVENT"))

    for token in (link.token, league_link.token):
        (event,) = [e for e in events(token) if "Soccer" in str(e["SUMMARY"])]
        assert event["DTSTART"].dt == at(14)
        assert "Table 3" in str(event["LOCATION"])
    TeamContact.objects.create(team=world.mine, email="mum@example.org", kind="mentor")
    mum = Client()
    mum.force_login(UserFactory(email="mum@example.org"))
    calendar = reverse(
        "portal:calendar_data", kwargs={"slug": world.t.slug, "team_pk": world.mine.pk}
    )
    tables = lambda: [t["name"] for t in mum.get(calendar).json()["tables"]]  # noqa: E731
    assert tables() == ["Table 3"]
    # A referee's own list and notices read the published version too (P-3).
    (notice,) = soccer_referee_items(world.t)
    assert notice.start == at(14)
    ref_client = Client()
    ref_client.force_login(user)
    my_matches = reverse("tournament:my_matches", kwargs={"slug": world.t.slug})
    html = ref_client.get(my_matches).content.decode()
    assert "Table 3" in html and "Table 5" not in html

    publishing.publish_changes(world.t)
    cache.clear()  # the feeds are cached for a while
    for token in (link.token, league_link.token):
        (event,) = [e for e in events(token) if "Soccer" in str(e["SUMMARY"])]
        assert event["DTSTART"].dt == at(16)
    assert tables() == ["Table 5"]
    assert "Table 5" in ref_client.get(my_matches).content.decode()
    assert soccer_referee_items(world.t)[0].start == at(16)
    assert _todo_item(world) is None

    # A cancel is a change until published: teams still see the match, then it goes.
    resave(m, status="cancelled")
    assert m.publish_state == CHANGED and m.unpublished_changes == ["cancelled"]
    assert public_start(world, world.mine) == [(at(16), "Table 5")]
    assert [x.pk for x in upcoming_matches(world.t)] == [m.pk]
    assert [x.pk for x in Client().get(league_page).context["upcoming_matches"]] == [m.pk]
    publishing.publish_changes(world.t)
    assert upcoming_matches(world.t) == []
    assert Client().get(league_page).context["upcoming_matches"] == []
    assert public_start(world, world.mine) == []


# --- bulk publish ------------------------------------------------------------------------


def facet_publish_changes_notifies_only_changed_matches_and_only_once(world):
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.mine, away_team=world.third)
    c = world.match(3, home_team=world.rival, away_team=world.third)
    publish(world, a, b, c)
    plan(world, at(8))
    resave(a, scheduled_start=at(17))
    resave(b, field=world.t5)
    plan(world, at(9))
    plan(world, at(9, 30))
    plan(world, at(10))
    assert not change_notices(), "a save without publish sends no notification"
    items = {i.key: i for i in soccer_team_items(world.t)}
    assert items[f"soccer.match:{a.pk}:{world.mine.pk}"].start == at(14)

    result = publishing.publish_changes(world.t)
    assert result.changed == 2
    for m in (a, b, c):
        m.refresh_from_db()
        assert m.publish_state == PUBLISHED
    assert a.published_snapshot["start"] == at(17).isoformat()

    plan(world, at(10, 5))
    plan(world, at(10, 30))
    notice = change_notices().get()  # one mail for the contact, listing the changed matches
    lines = notice.payload["lines"]
    assert len(lines) == 2
    assert any("17:00" in line for line in lines) and any("Table 5" in line for line in lines)
    assert not any("Third" in line and "Rival" in line for line in lines)  # c is unchanged
    assert publishing.publish_changes(world.t).changed == 0  # publishing again notifies once
    plan(world, at(11))
    assert change_notices().count() == 1


def facet_publish_changes_by_stage_round_and_tournament(world):
    other_stage = StageFactory(league=world.league, name="Other", status="open")
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.mine, away_team=world.third)
    c = MatchFactory(
        stage=other_stage,
        sequence=1,
        code="SO#2:01",
        scheduled_start=at(20),
        home_team=world.rival,
        away_team=world.third,
        visibility="internal",
    )
    publish(world, a, b, c)
    for m in (a, b, c):
        resave(m, scheduled_start=m.scheduled_start + dt.timedelta(hours=1))
    assert publishing.changed_count(world.t) == 3
    assert publishing.changed_count(world.t, stage=world.stage) == 2
    assert publishing.publish_changes(world.t, stage=world.stage, match_ids=[a.pk]).changed == 1
    assert publishing.changed_count(world.t, stage=world.stage) == 1
    assert publishing.publish_changes(world.t, stage=world.stage).changed == 1
    assert publishing.changed_count(world.t) == 1
    assert publishing.publish_changes(world.t).changed == 1
    assert publishing.changed_count(world.t) == 0


def facet_the_publish_table_ticks_publishes_and_names_its_verbs_the_same_everywhere(
    host_client, world
):
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.mine, away_team=world.third)
    internal = world.match(3, home_team=world.rival, away_team=world.third)
    internal_cancelled = world.match(4, home_team=world.rival, away_team=world.mine)
    publish(world, a, b)
    resave(a, scheduled_start=at(18))
    resave(b, scheduled_start=at(19), status=Match.Status.CANCELLED)
    resave(internal_cancelled, status=Match.Status.CANCELLED)
    page = publish_url(world)
    html = host_client.get(page).content.decode()
    # No "Publish all": "Select all" only ticks the boxes, so the host sees what will be published.
    assert "Publish all" not in html and 'value="publish_all' not in html
    select_all = re.search(r'<button[^>]*id="publish-select-all"[^>]*>(.*?)</button>', html, re.S)
    assert select_all and select_all.group(1) == "Select all"
    assert 'id="publish-select-area"' in html and 'id="publish-clear"' in html  # V8-12, V8-6
    assert 'type="button"' in select_all.group(0)  # it submits nothing
    selected = re.search(r'<button[^>]*id="publish-selected"[^>]*>', html).group(0)
    assert " disabled" in selected  # nothing ticked
    # V8-14: without JavaScript the greyed button cannot submit, so a plain one stands in.
    assert re.search(r"<noscript><button[^>]*type=\"submit\"[^>]*>Apply to the ticked", html)
    assert 'class="table-responsive"' in html  # V8-18: six columns scroll on a phone
    for m in (a, b, internal):  # every match of the table has its own tick box for it to tick
        assert f'name="match_ids" value="{m.pk}"' in html
    # A published cancelled match is tickable; an internal cancelled one has nothing to publish.
    assert f'name="match_ids" value="{internal_cancelled.pk}"' not in html
    # The ticks are ``match_ids``: a field called ``matches`` shadowed a DOM method on the form.
    assert 'name="matches"' not in html
    host_client.post(page, {"action": "selected", "verb": "publish", "match_ids": [internal.pk]})
    internal.refresh_from_db()
    assert internal.is_published
    # Ticking the rest and choosing Publish publishes the changes (the old name is still read).
    host_client.post(page, {"action": "selected", "verb": "publish", "matches": [a.pk, b.pk]})
    for m in (a, b):
        m.refresh_from_db()
        assert m.publish_state == PUBLISHED
    assert a.published_snapshot["start"] == at(18).isoformat()
    assert b.published_snapshot["cancelled"] is True

    # V8-15: the calendar and the table name the verbs the same.
    calendar = reverse("tournament:calendar_publish", kwargs={"slug": world.t.slug})

    def post(verb):
        return host_client.post(
            calendar,
            json.dumps(with_tokens({"verb": verb, "matches": [a.pk]}, host_client, calendar)),
            content_type="application/json",
        )

    assert post("unpublish").json()["message"] == "Unpublished 1 match(es)."
    host_client.post(page, {"action": "selected", "verb": "publish", "match_ids": [a.pk]})

    def flashes(data):
        response = host_client.post(page, data, follow=True)
        return [str(x) for x in response.context["messages"]]

    verb = {"action": "selected", "verb": "unpublish", "match_ids": [a.pk]}
    assert "Unpublished 1 match(es)." in flashes(verb)
    assert "Choose Publish, Unpublish or a placeholder setting." in flashes(
        {"action": "bogus", "match_ids": [a.pk]}
    )

    # An archive that lands between the page and the locked write is a 423, not a 500.
    def archived(*args, **kwargs):
        raise TournamentArchived(world.t)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(publishing, "set_visibility", archived)
        assert post("publish").status_code == 423


def facet_hiding_placeholders_is_a_change_to_publish_for_teams_and_referees(world, host_client):
    mine = world.match(
        1, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1"
    )
    ref = _referee(world)
    MatchRefereeFactory(match=mine, referee=ref)
    publish(world, mine)
    # The opponent fingerprint keeps the raw placeholder text: a humanized one would read as
    # "opponent changed" for every open slot at deploy.
    item = next(i for i in soccer_team_items(world.t) if i.scope == ("team", world.mine.pk))
    assert item.fp["opponent"] == "Winner of SO#0:SF1" and item.fp["opponent_known"] is False
    assert item.title == "Soccer match against Winner SF1"
    assert display_opponent("Winner of SO#0:SF1", False) == "Winner SF1"
    assert display_opponent("Rival", True) == "Rival"
    (feed,) = _referee_items(ref)
    assert "Winner SF1" in feed.summary
    (notice,) = soccer_referee_items(world.t)
    assert notice.fp["away"] == "Winner of SO#0:SF1"

    host_client.post(
        publish_url(world),
        {"action": "selected", "verb": "hide_placeholders", "matches": [mine.pk]},
    )
    mine.refresh_from_db()
    assert mine.publish_state == CHANGED
    title = lambda: [r.title for r in team_schedule(world.mine, public=True)["upcoming"]]  # noqa: E731
    assert title() == ["Soccer vs Winner SF1"]
    assert "Winner SF1" in _referee_items(ref)[0].summary
    publishing.publish_changes(world.t)
    assert title() == ["Soccer vs Opponent to be decided"]
    (feed,) = _referee_items(ref)
    assert "Opponent to be decided" in feed.summary and "SF1" not in feed.summary
    (notice,) = soccer_referee_items(world.t)
    assert notice.fp["away"] == "Opponent to be decided" and "SF1" not in notice.title

    # Hiding placeholders is limited to the stage of the publish page.
    other_stage = StageFactory(league=world.league, name="Other", order=900)
    elsewhere = Match.objects.get(pk=world.match(2).pk)
    elsewhere.stage = other_stage
    elsewhere.save()
    host_client.post(
        publish_url(world), {"action": "hide_placeholders", "matches": [mine.pk, elsewhere.pk]}
    )
    mine.refresh_from_db()
    elsewhere.refresh_from_db()
    assert mine.hide_placeholders is True and elsewhere.hide_placeholders is False


def facet_a_referee_assignment_change_is_an_unpublished_change_notified_on_publish(world):
    first, second = _referee(world), _referee(world, "second@example.test")
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    MatchRefereeFactory(match=m, referee=first)
    publish(world, m)
    m.refresh_from_db()
    assert m.publish_state == PUBLISHED
    assert [i.scope for i in soccer_referee_items(world.t)] == [("referee", first.pk)]
    # Assigning a second referee and removing the first: nobody hears yet.
    MatchRefereeFactory(match=m, referee=second)
    m.match_referees.filter(referee=first).delete()
    m = Match.objects.get(pk=m.pk)
    assert m.publish_state == CHANGED and m.unpublished_changes == ["referees"]
    assert [i.scope for i in soccer_referee_items(world.t)] == [("referee", first.pk)]
    publishing.publish_changes(world.t)
    m.refresh_from_db()
    assert m.publish_state == PUBLISHED
    assert [i.scope for i in soccer_referee_items(world.t)] == [("referee", second.pk)]

    # A snapshot from before referees were part of it does not read as changed.
    legacy = {k: v for k, v in m.published_snapshot.items() if k != "referees"}
    with unlogged_writes("test data: a snapshot from before referees were part of it"):
        Match.objects.filter(pk=m.pk).update(published_snapshot=legacy)
    third = _referee(world, "third@example.test")
    MatchRefereeFactory(match=m, referee=third)
    assert Match.objects.get(pk=m.pk).publish_state == PUBLISHED
    # Its notices fall back to the live assignments until the next publish.
    assert {i.scope for i in soccer_referee_items(world.t)} == {
        ("referee", second.pk),
        ("referee", third.pk),
    }


# --- swap --------------------------------------------------------------------------------


def facet_swap_match_slots_is_one_audited_operation_and_refuses_what_it_cannot_do(world):
    a = world.match(1, home_team=world.mine, away_team=world.rival, field=world.t3)
    b = world.match(2, home_team=world.mine, away_team=world.third, field=world.t5)
    unplaced = world.match(3, home_team=world.third, away_team=world.rival, scheduled_start=None)
    publish(world, a, b)
    a.refresh_from_db()
    b.refresh_from_db()
    a_slot, b_slot = (a.scheduled_start, a.field_id), (b.scheduled_start, b.field_id)
    # Both teams of a play in b too, so a one-sided move would clash with the other match.
    swap_match_slots(a, b, confirmed_kinds={"team_rest", "off_grid"})
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.scheduled_start, a.field_id) == b_slot
    assert (b.scheduled_start, b.field_id) == a_slot
    assert a.version == 1 and b.version == 1
    for m in (a, b):
        assert LogEntry.objects.filter(object_pk=str(m.pk), changes__has_key="scheduled_start")
    # Working values only: the snapshots are untouched until published.
    assert a.publish_state == CHANGED and b.publish_state == CHANGED
    assert a.published_snapshot["start"] == a_slot[0].isoformat()
    assert publishing.publish_changes(world.t).changed == 2

    # A stale version changes nothing.
    stale_a = Match.objects.get(pk=a.pk)
    resave(a, comment="touched")  # bumps the version
    with pytest.raises(ScheduleChangeError) as error:
        swap_match_slots(stale_a, b, confirmed_kinds={"team_rest", "off_grid", "blocked_period"})
    assert error.value.stale
    b.refresh_from_db()
    assert (b.scheduled_start, b.field_id) == a_slot
    # Two placed matches of the same tournament are needed.
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(a, unplaced)
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(a, a)
    # The archive lock holds.
    world.t.is_archived = True
    world.t.save()
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(a, b, confirmed_kinds={"team_rest", "off_grid", "blocked_period"})
    a.refresh_from_db()
    assert a.scheduled_start == b_slot[0]


# --- durations are fixed at creation (P-2) -------------------------------------------------


def facet_a_match_keeps_the_duration_of_its_creation_and_a_published_one_does_not_move(world):
    first = world.match(1, home_team=world.mine, away_team=world.rival)
    assert first.duration == dt.timedelta(minutes=40)
    publish(world, first)
    template = ScheduleTemplate.objects.get(tournament=world.t)
    template.default_match_duration = dt.timedelta(minutes=50)
    template.save()
    first.refresh_from_db()
    assert first.duration == dt.timedelta(minutes=40)  # never changes retroactively
    assert first.published_snapshot["duration"] == 2400.0 and first.publish_state == PUBLISHED
    fresh = Stage.objects.get(pk=world.stage.pk)  # no cached template
    assert MatchFactory(stage=fresh, sequence=2, code="SO#1:02").duration == dt.timedelta(
        minutes=50
    )

    # Generated matches get a duration.
    stage = StageFactory(league=world.league, name="KO", stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed)
    made = generate_single_elim(stage)
    assert made and all(m.duration == dt.timedelta(minutes=50) for m in made)
    assert not stage.matches.filter(duration__isnull=True).exists()

    # A league override is copied at creation and an explicit value is kept.
    LeagueScheduleOverrides.objects.create(
        league=world.league, match_duration=dt.timedelta(minutes=12)
    )
    assert world.match(3).duration == dt.timedelta(minutes=12)
    assert world.match(4, duration=dt.timedelta(minutes=9)).duration == dt.timedelta(minutes=9)


# --- reminders and the welcome page ------------------------------------------------------


def facet_the_cancel_reminder_is_a_dialog_with_a_link_and_queued_for_the_automatic_pairing(
    world, host_client, rf
):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    other = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, m, other)
    edit = reverse("soccer:match_edit", kwargs={"slug": world.t.slug, "number": m.number})
    m.refresh_from_db()
    response = host_client.post(
        edit,
        {"status": "cancelled", "home_goals": "", "away_goals": "", "version": m.version},
    )
    assert response.status_code == 302
    page = host_client.get(response["Location"]).content.decode()
    assert '<dialog id="publish-reminder"' in page
    assert "Remember to publish this change so teams get notified." in page
    assert publish_url(world) in page.split('id="publish-reminder"')[1]
    assert 'id="publish-reminder"' not in host_client.get(response["Location"]).content.decode()

    # The automatic pairing path queues the reminder too, until the cancel is published.
    request = rf.get("/")
    request.session = SessionStore()
    assert publishing.remind_to_publish_cancels(request, world.stage, can_publish=True) == 1
    (entry,) = publishing.pop_publish_reminder(request)
    assert entry["codes"] == [m.code] and entry["url"] == publish_url(world)
    assert publishing.pop_publish_reminder(request) == []
    publishing.publish_changes(world.t)
    assert publishing.remind_to_publish_cancels(request, world.stage, can_publish=True) == 0


def facet_the_welcome_page_copy_the_summary_counts_and_the_calendar_publish_button(
    world, host_client
):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    welcome = reverse("tournament:notification_welcome", kwargs={"slug": world.t.slug})
    optin = NotificationOptIn.objects.get(tournament=world.t, email="mum@example.test")
    html = host_client.get(welcome).content.decode()
    assert "send it earlier or again" not in html
    assert "to a contact who has not had it yet" in html
    # Not yet sent: the confirm step names the address and hides the per-row buttons.
    page = host_client.post(welcome, {"optin": optin.pk}).content.decode()
    assert "Send a welcome email to 1 address?" in page
    assert page.count("Send welcome email</button>") == 0
    # Already sent (a stale single opt-in): nothing to send, no "to 0 addresses" question.
    publish(world, m)
    page = host_client.post(welcome, {"optin": optin.pk}).content.decode()
    assert "0 address" not in page and "Nothing to send" in page

    resave(m, scheduled_start=at(18))
    assert fixture_summaries([world.stage])[world.stage.pk].changed_count == 1
    # Without the count, no snapshot is read for it (a visitor's league page).
    assert fixture_summaries([world.stage], with_changes=False)[world.stage.pk].changed_count == 0
    # The calendar still finds the publish button.
    calendar = reverse("tournament:calendar", kwargs={"slug": world.t.slug})
    assert "data-calendar-publish" in host_client.get(calendar).content.decode()


def test_publishing_with_unpublished_changes(
    public_tournament, world, client, host, host_client, rf
):
    """Publishing with unpublished changes: one world per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_publishing_keeps_a_snapshot_and_the_three_states,
        facet_a_save_without_publish_shows_published_values_to_readers_until_published,
        facet_publish_changes_notifies_only_changed_matches_and_only_once,
        facet_publish_changes_by_stage_round_and_tournament,
        facet_the_publish_table_ticks_publishes_and_names_its_verbs_the_same_everywhere,
        facet_hiding_placeholders_is_a_change_to_publish_for_teams_and_referees,
        facet_a_referee_assignment_change_is_an_unpublished_change_notified_on_publish,
        facet_swap_match_slots_is_one_audited_operation_and_refuses_what_it_cannot_do,
        facet_a_match_keeps_the_duration_of_its_creation_and_a_published_one_does_not_move,
        facet_the_cancel_reminder_is_a_dialog_with_a_link_and_queued_for_the_automatic_pairing,
        facet_the_welcome_page_copy_the_summary_counts_and_the_calendar_publish_button,
    )
