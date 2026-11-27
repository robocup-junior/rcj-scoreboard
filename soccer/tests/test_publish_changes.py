"""Publishing with unpublished changes (2026-11-04): a published match keeps a snapshot of what
teams and the public see; saving changes the working values only; "Publish changes" copies them
over, and that is the only moment followers are told."""

import datetime as dt
import re

import icalendar
import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.ical import links
from core.models import NotificationSettings, OutboundEmail, ReminderRule, Stage, TeamContact
from core.notifications import optin as optins
from core.notifications.items import soccer_team_items
from core.notifications.planner import plan_tournament
from core.teams.schedule import team_schedule
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import Match, ScheduleTemplate
from soccer.publish import matches as publishing
from soccer.publish.snapshot import CHANGED, INTERNAL, PUBLISHED, published_view, snapshot_of
from soccer.schedule.changes import ScheduleChangeError, swap_match_slots
from soccer.tests.factories import MatchFactory, report_match
from soccer.views.display import upcoming_matches

pytestmark = pytest.mark.django_db

UTC = dt.UTC


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def world(public_tournament):
    t = public_tournament
    t.timezone = "UTC"
    t.start_date, t.end_date = dt.date(2030, 3, 14), dt.date(2030, 3, 16)
    t.save()
    ScheduleTemplate.objects.get_or_create(
        tournament=t, defaults={"default_match_duration": dt.timedelta(minutes=20)}
    )
    NotificationSettings.objects.create(tournament=t, enabled=True, batch_minutes=10)
    # One reminder 30 minutes before (the old single lead time), as reminder rules.
    # The seed's match, shift and wildcard rows ("" is everything else, already 30 minutes).
    for rule in ReminderRule.objects.filter(tournament=t, category__in=["match", "shift", ""]):
        rule.reminders, rule.minimum = [{"before": 30}], []
        rule.save()
    league = LeagueFactory(tournament=t, abbrev="SO", name="Soccer")
    stage = StageFactory(league=league, name="Swiss", status="open")
    mine = TeamFactory(league=league, name="Mine")
    rival = TeamFactory(league=league, name="Rival")
    third = TeamFactory(league=league, name="Third")
    mine.contacts.create(email="mum@example.test", kind="mentor")
    optins.record_optin(t, "mum@example.test", source="host")
    t3, t5 = FieldFactory(tournament=t, name="Table 3"), FieldFactory(tournament=t, name="Table 5")

    class W:
        pass

    w = W()
    w.__dict__.update(
        t=t, league=league, stage=stage, mine=mine, rival=rival, third=third, t3=t3, t5=t5
    )

    def match(seq, **kw):
        kw.setdefault("visibility", "internal")
        kw.setdefault("scheduled_start", at(14) + dt.timedelta(hours=seq - 1))
        kw.setdefault("field", t3)
        return MatchFactory(stage=stage, sequence=seq, code=f"SO#1:{seq:02d}", **kw)

    w.match = match
    return w


def publish(w, *matches):
    return publishing.set_visibility(w.t, [m.pk for m in matches], publishing.PUBLISH)


def resave(match, **fields):
    """A plain save of the working values, as every staff page does it."""
    match.refresh_from_db()
    for name, value in fields.items():
        setattr(match, name, value)
    match.save()
    return match


def public_start(w, team):
    rows = team_schedule(team, public=True)["upcoming"]
    return [(r.when, r.venue) for r in rows]


def plan(w, now):
    return plan_tournament(w.t, now)


def change_notices():
    return OutboundEmail.objects.filter(kind="change")


# --- states and the snapshot -------------------------------------------------------------


def test_publishing_stores_a_snapshot_and_the_three_states(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    assert m.publish_state == INTERNAL and m.published_snapshot is None
    publish(world, m)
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


def test_referees_results_and_comments_are_not_part_of_the_snapshot(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, comment="staff only")
    report_match(m, 2, 1)
    m.refresh_from_db()
    assert m.status == "completed" and m.publish_state == PUBLISHED


def test_a_cancelled_match_is_a_change_until_published(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, status="cancelled")
    assert m.publish_state == CHANGED and m.unpublished_changes == ["cancelled"]
    assert public_start(world, world.mine) == [(at(14), "Table 3")]  # teams still see it
    publishing.publish_changes(world.t)
    assert public_start(world, world.mine) == []


def test_unpublish_removes_the_snapshot_and_publish_makes_a_new_one(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, scheduled_start=at(16))
    publishing.set_visibility(world.t, [m.pk], publishing.UNPUBLISH)
    m.refresh_from_db()
    assert m.publish_state == INTERNAL and m.published_snapshot is None and m.published_at is None
    publish(world, m)
    m.refresh_from_db()
    assert m.published_snapshot["start"] == at(16).isoformat()


def test_publishing_a_changed_match_updates_the_snapshot_but_an_unchanged_one_is_left(world):
    changed = world.match(1, home_team=world.mine, away_team=world.rival)
    same = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, changed, same)
    same.refresh_from_db()
    stamp = same.published_at
    resave(changed, scheduled_start=at(18))
    result = publish(world, changed, same)
    assert result.changed == 1
    changed.refresh_from_db()
    same.refresh_from_db()
    assert changed.publish_state == PUBLISHED and changed.published_snapshot["start"] == (
        at(18).isoformat()
    )
    assert same.published_at == stamp


def test_publishing_is_audited_per_match_with_the_snapshot_change(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, field=world.t5)
    before = LogEntry.objects.filter(object_pk=str(m.pk)).count()
    publishing.publish_changes(world.t)
    entries = LogEntry.objects.filter(object_pk=str(m.pk)).order_by("-pk")
    assert entries.count() == before + 1
    assert "published_snapshot" in entries[0].changes_dict


def test_the_published_view_is_read_only_and_does_not_touch_the_row(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, scheduled_start=at(16), field=world.t5)
    (view,) = published_view(Match.objects.filter(pk=m.pk))
    assert view.scheduled_start == at(14) and view.field == world.t3
    with pytest.raises(RuntimeError):
        view.save()
    m.refresh_from_db()
    assert m.scheduled_start == at(16)


# --- saving without publishing -----------------------------------------------------------


def test_a_save_without_publish_shows_old_values_to_the_public_new_ones_to_staff(
    world, host_client, client
):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, scheduled_start=at(16), field=world.t5, home_team=world.third)

    # Teams and the public: the published values.
    assert public_start(world, world.mine) == [(at(14), "Table 3")]
    assert public_start(world, world.third) == []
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
    html = page.content.decode()
    assert "1 match has changes not published" in html
    table = host_client.get(
        reverse(
            "soccer:stage_publish",
            kwargs={"slug": world.t.slug, "abbrev": "SO", "pk": world.stage.pk},
        )
    ).content.decode()
    assert "Published, with changes not published" in table and "Publish all" not in table
    assert "start time, field, home team" in table


def test_a_save_without_publish_sends_no_notification(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    plan(world, at(8))  # baseline
    resave(m, scheduled_start=at(16), field=world.t5)
    plan(world, at(9))
    plan(world, at(9, 30))
    plan(world, at(10))
    assert not change_notices()
    items = {i.key: i for i in soccer_team_items(world.t)}
    assert items[f"soccer.match:{m.pk}:{world.mine.pk}"].start == at(14)


# --- bulk publish ------------------------------------------------------------------------


def test_publish_changes_updates_snapshots_and_notifies_only_changed_matches(world):
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.mine, away_team=world.third)
    c = world.match(3, home_team=world.rival, away_team=world.third)
    publish(world, a, b, c)
    plan(world, at(8))
    resave(a, scheduled_start=at(17))
    resave(b, field=world.t5)
    plan(world, at(9))
    assert not change_notices()

    result = publishing.publish_changes(world.t)
    assert result.changed == 2
    for m in (a, b, c):
        m.refresh_from_db()
        assert m.publish_state == PUBLISHED
    assert a.published_snapshot["start"] == at(17).isoformat()

    plan(world, at(9, 5))
    plan(world, at(9, 30))
    notice = change_notices().get()  # one mail for the contact, listing the changed matches
    lines = notice.payload["lines"]
    assert len(lines) == 2
    assert any("17:00" in line for line in lines) and any("Table 5" in line for line in lines)
    assert not any("Third" in line and "Rival" in line for line in lines)  # c is unchanged


def test_publishing_a_change_and_publishing_again_notifies_once(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    plan(world, at(8))
    resave(m, scheduled_start=at(16))
    publishing.publish_changes(world.t)
    plan(world, at(9))
    plan(world, at(9, 30))
    assert publishing.publish_changes(world.t).changed == 0
    plan(world, at(10))
    assert change_notices().count() == 1


def test_publish_changes_by_stage_round_and_tournament(world):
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


def test_the_publish_table_has_select_all_and_a_greyed_publish_selected(host_client, world):
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.mine, away_team=world.third)
    internal = world.match(3, home_team=world.rival, away_team=world.third)
    publish(world, a, b)
    resave(a, scheduled_start=at(18))
    resave(b, scheduled_start=at(19))
    page = reverse(
        "soccer:stage_publish", kwargs={"slug": world.t.slug, "abbrev": "SO", "pk": world.stage.pk}
    )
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
    # Ticking everything and choosing Publish publishes the internal match and the changes.
    host_client.post(
        page, {"action": "selected", "verb": "publish", "matches": [a.pk, b.pk, internal.pk]}
    )
    for m in (a, b, internal):
        m.refresh_from_db()
        assert m.publish_state == PUBLISHED
    assert a.published_snapshot["start"] == at(18).isoformat()


def test_hide_placeholders_is_a_change_to_publish(world, host_client):
    m = world.match(1, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1")
    publish(world, m)
    page = reverse(
        "soccer:stage_publish", kwargs={"slug": world.t.slug, "abbrev": "SO", "pk": world.stage.pk}
    )
    host_client.post(page, {"action": "selected", "verb": "hide_placeholders", "matches": [m.pk]})
    m.refresh_from_db()
    assert m.publish_state == CHANGED
    title = lambda: [r.title for r in team_schedule(world.mine, public=True)["upcoming"]]  # noqa: E731
    assert title() == ["Soccer vs Winner SF1"]
    publishing.publish_changes(world.t)
    assert title() == ["Soccer vs Opponent to be decided"]


def test_the_todo_item_links_the_changes_to_the_publish_table(world):
    from core.scopes import StaffSnapshot
    from core.setup.todo import TodoContext, league_todo

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)

    def item():
        ctx = TodoContext.load(
            world.t, staff=StaffSnapshot(everything=True), leagues=[world.league]
        )
        return next(
            (i for i in league_todo(world.league, ctx=ctx) if i.step == "publish_changes"), None
        )

    assert item() is None
    resave(m, scheduled_start=at(16))
    todo = item()
    assert todo.title == "Publish 1 change in SO \u00b7 Swiss"
    assert todo.url == (
        reverse("tournament:calendar", kwargs={"slug": world.t.slug}) + f"?stage={world.stage.pk}"
    )
    publishing.publish_changes(world.t)
    assert item() is None


# --- readers -----------------------------------------------------------------------------


def test_team_ical_and_portal_read_the_snapshot(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, scheduled_start=at(18), field=world.t5)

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

    user = UserFactory(email="mum@example.org")
    TeamContact.objects.create(team=world.mine, email="mum@example.org", kind="mentor")
    client = Client()
    client.force_login(user)
    calendar = reverse(
        "portal:calendar_data", kwargs={"slug": world.t.slug, "team_pk": world.mine.pk}
    )
    tables = lambda: [t["name"] for t in client.get(calendar).json()["tables"]]  # noqa: E731
    assert tables() == ["Table 3"]

    publishing.publish_changes(world.t)
    cache.clear()  # the feeds are cached for a while
    for token in (link.token, league_link.token):
        (event,) = [e for e in events(token) if "Soccer" in str(e["SUMMARY"])]
        assert event["DTSTART"].dt == at(18)
    assert tables() == ["Table 5"]


def test_a_referee_assignment_follows_the_snapshot_for_notifications(world):
    from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    ref = RefereeFactory(tournament=world.t, person__email="ref@example.test")
    MatchRefereeFactory(match=m, referee=ref)
    publish(world, m)
    resave(m, scheduled_start=at(16))
    from core.notifications.items import soccer_referee_items

    (item,) = soccer_referee_items(world.t)
    assert item.start == at(14)


# --- swap --------------------------------------------------------------------------------


def test_swap_match_slots_is_one_audited_operation(world):
    a = world.match(1, home_team=world.mine, away_team=world.rival, field=world.t3)
    b = world.match(2, home_team=world.mine, away_team=world.third, field=world.t5)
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


def test_swap_refuses_on_a_stale_version_and_changes_nothing(world):
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.third, away_team=world.rival, field=world.t5)
    stale_a = Match.objects.get(pk=a.pk)
    resave(a, comment="touched")  # bumps the version
    with pytest.raises(ScheduleChangeError) as error:
        swap_match_slots(stale_a, b, confirmed_kinds={"team_rest", "off_grid", "blocked_period"})
    assert error.value.stale
    b.refresh_from_db()
    assert b.field_id == world.t5.pk and b.scheduled_start == at(15)


def test_swap_needs_two_placed_matches_in_the_same_tournament(world):
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    unplaced = world.match(2, home_team=world.third, away_team=world.rival, scheduled_start=None)
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(a, unplaced)
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(a, a)


def test_swap_respects_the_archive_lock(world):
    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.third, away_team=world.rival, field=world.t5)
    world.t.is_archived = True
    world.t.save()
    with pytest.raises(ScheduleChangeError):
        swap_match_slots(a, b, confirmed_kinds={"team_rest", "off_grid", "blocked_period"})
    a.refresh_from_db()
    assert a.scheduled_start == at(14)


def test_the_stage_summary_counts_changed_matches_without_extra_queries(world):
    from core.stage_summary import fixture_summaries

    a = world.match(1, home_team=world.mine, away_team=world.rival)
    b = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, a, b)
    assert fixture_summaries([world.stage])[world.stage.pk].changed_count == 0
    resave(a, field=world.t5)
    assert fixture_summaries([world.stage])[world.stage.pk].changed_count == 1


# --- durations are fixed at creation (P-2) -------------------------------------------------


def test_a_new_match_gets_the_default_duration_of_that_moment(world):
    first = world.match(1)
    assert first.duration == dt.timedelta(minutes=40)
    template = ScheduleTemplate.objects.get(tournament=world.t)
    template.default_match_duration = dt.timedelta(minutes=50)
    template.save()
    first.refresh_from_db()
    assert first.duration == dt.timedelta(minutes=40)  # never changes retroactively
    fresh = Stage.objects.get(pk=world.stage.pk)  # no cached template
    assert MatchFactory(stage=fresh, sequence=2, code="SO#1:02").duration == dt.timedelta(
        minutes=50
    )


def test_a_league_override_is_copied_at_creation_and_an_explicit_value_is_kept(world):
    from soccer.models import LeagueScheduleOverrides

    LeagueScheduleOverrides.objects.create(
        league=world.league, match_duration=dt.timedelta(minutes=12)
    )
    assert world.match(1).duration == dt.timedelta(minutes=12)
    assert world.match(2, duration=dt.timedelta(minutes=9)).duration == dt.timedelta(minutes=9)


def test_a_published_match_does_not_move_when_the_default_changes(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    template = ScheduleTemplate.objects.get(tournament=world.t)
    template.default_match_duration = dt.timedelta(minutes=45)
    template.save()
    m.refresh_from_db()
    assert m.published_snapshot["duration"] == 2400.0
    assert m.publish_state == PUBLISHED


def test_generated_matches_get_a_duration(world):
    from core.tests.factories import StageEntryFactory
    from soccer.fixtures import generate_single_elim
    from soccer.models import STAGE_TYPE_SINGLE_ELIM
    from soccer.tests.factories import SoccerStageConfigFactory

    stage = StageFactory(league=world.league, name="KO", stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed)
    made = generate_single_elim(stage)
    assert made and all(m.duration == dt.timedelta(minutes=40) for m in made)
    assert not stage.matches.filter(duration__isnull=True).exists()


# --- a referee's own list follows the published version (P-3) -------------------------------


def test_a_referees_own_list_reads_the_published_version(world):
    from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    user = UserFactory(email="ref@example.test")
    ref = RefereeFactory(tournament=world.t, person__user=user, person__email="ref@example.test")
    MatchRefereeFactory(match=m, referee=ref)
    publish(world, m)
    resave(m, field=world.t5)
    client = Client()
    client.force_login(user)
    html = client.get(
        reverse("tournament:my_matches", kwargs={"slug": world.t.slug})
    ).content.decode()
    assert "Table 3" in html and "Table 5" not in html
    publishing.publish_changes(world.t)
    html = client.get(
        reverse("tournament:my_matches", kwargs={"slug": world.t.slug})
    ).content.decode()
    assert "Table 5" in html
