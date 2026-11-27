"""Publishing and visibility (2026-11-03): one visibility per match, bulk actions, the host
table, hide placeholders, the "publish this one too?" prompt, teams seeing published matches
only, derived stage completion and the welcome mail at the first publish."""

import datetime as dt
import re

import pytest
from auditlog.models import LogEntry
from django.conf import settings
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse

from core.models import NotificationSettings, OutboundEmail, StageRound, TeamContact
from core.notifications import optin as optins
from core.notifications.items import soccer_team_items
from core.teams.schedule import team_schedule
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

START = dt.datetime(2030, 3, 14, 10, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def world(public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", name="Soccer")
    stage = StageFactory(league=league, name="Finals", stage_type="single_elim")
    mine = TeamFactory(league=league, name="Mine")
    rival = TeamFactory(league=league, name="Rival")

    def match(seq, **kw):
        kw.setdefault("visibility", "internal")
        kw.setdefault("scheduled_start", START + dt.timedelta(minutes=30 * seq))
        return MatchFactory(
            stage=stage,
            sequence=seq,
            code=f"SO#{stage.order}:{kw.pop('label', f'M{seq}')}",
            **kw,
        )

    class W:
        pass

    w = W()
    w.t, w.league, w.stage, w.mine, w.rival, w.match = (
        public_tournament,
        league,
        stage,
        mine,
        rival,
        match,
    )
    return w


def url(name, w, **kw):
    kwargs = {"slug": w.t.slug, "abbrev": w.league.abbrev, "pk": w.stage.pk}
    return reverse(f"soccer:{name}", kwargs={**kwargs, **kw})


def schedule_url(w, team):
    return reverse(
        "tournament:team_schedule",
        kwargs={"slug": w.t.slug, "abbrev": w.league.abbrev, "team_pk": team.pk},
    )


# --- the model: internal by default -----------------------------------------------------


def test_a_new_match_is_internal_with_placeholders_shown(world):
    row = Match.objects.create(stage=world.stage, sequence=1)
    assert (row.visibility, row.hide_placeholders, row.published_at) == ("internal", False, None)
    assert not row.is_published
    assert list(Match.objects.published()) == [] and list(Match.objects.internal()) == [row]


# --- bulk publish, unpublish, republish -------------------------------------------------


def test_publish_unpublish_and_republish_are_bulk_actions_over_matches(world, host):
    a, b = world.match(1, home_team=world.mine, away_team=world.rival), world.match(2)
    version = a.version
    ids = [a.pk, b.pk]

    result = publishing.set_visibility(world.t, ids, publishing.PUBLISH, actor=host)
    assert result.changed == 2 and not result.skipped
    a.refresh_from_db()
    assert a.is_published and a.published_at is not None
    assert a.version == version  # visibility is not result data: no live-scoring conflict
    first_stamp = a.published_at

    again = publishing.set_visibility(world.t, ids, publishing.PUBLISH, actor=host)
    assert again.changed == 0  # already published: nothing to do

    publishing.set_visibility(world.t, ids, publishing.REPUBLISH, actor=host)
    a.refresh_from_db()
    assert a.published_at > first_stamp  # the change marker moves

    publishing.set_visibility(world.t, [a.pk], publishing.UNPUBLISH, actor=host)
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.visibility, a.published_at) == ("internal", None) and b.is_published
    # One audit entry per match and action, naming the visibility change.
    entries = LogEntry.objects.filter(object_pk=str(a.pk), content_type__model="match")
    assert any("visibility" in (e.changes or {}) for e in entries)


def test_byes_and_cancelled_matches_are_skipped_and_the_rest_still_publish(world, host):
    ok = world.match(1)
    cancelled = world.match(2, status=Match.Status.CANCELLED)
    bye = world.match(3, is_bye=True, away_team=None)
    result = publishing.set_visibility(
        world.t, [ok.pk, cancelled.pk, bye.pk], publishing.PUBLISH, actor=host
    )
    assert result.changed == 1 and len(result.skipped) == 2
    assert Match.objects.published().get() == ok


def test_a_match_without_a_time_can_be_published(world, host):
    row = world.match(1, scheduled_start=None)
    assert publishing.set_visibility(world.t, [row.pk], publishing.PUBLISH).changed == 1


def test_only_matches_of_this_tournament_are_touched(world):
    foreign = MatchFactory(visibility="internal")
    assert publishing.set_visibility(world.t, [foreign.pk], publishing.PUBLISH).changed == 0
    foreign.refresh_from_db()
    assert not foreign.is_published


def test_rounds_of_groups_a_knockout_by_round(world):
    for seq, label in enumerate(("QF1", "QF2", "SF1", "F"), start=1):
        world.match(seq, label=label)
    titles = [title for title, _ in publishing.rounds_of(world.stage)]
    assert titles == ["Quarter-finals", "Semi-finals", "Final"]


# --- the host table ---------------------------------------------------------------------


def test_the_publish_table_lists_matches_with_checkboxes(host_client, world):
    first = world.match(1, home_team=world.mine, away_team=world.rival, label="SF1")
    response = host_client.get(url("stage_publish", world))
    html = response.content.decode()
    assert response.status_code == 200
    assert f'name="match_ids" value="{first.pk}"' in html
    for label in (
        "Publish",
        "Make internal",
        "Hide placeholders",
        "Show placeholders",
        "Select all",
    ):
        assert label in html
    assert "Publish all" not in html
    assert 'id="publish-verb"' in html and "Internal" in html
    assert " disabled" in re.search(r'<button[^>]*id="publish-selected"[^>]*>', html).group(0)


def test_the_table_publishes_unpublishes_and_republishes_the_selection(host_client, world):
    a, b = world.match(1), world.match(2)
    page = url("stage_publish", world)
    assert host_client.post(page, {"action": "publish", "matches": [a.pk]}).status_code == 302
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_published and not b.is_published
    host_client.post(page, {"action": "publish", "matches": [a.pk, b.pk]})
    host_client.post(page, {"action": "unpublish", "matches": [b.pk]})
    host_client.post(page, {"action": "republish", "matches": [a.pk]})
    # The split button: the dropdown's verb is applied to the ticked rows.
    host_client.post(page, {"action": "selected", "verb": "unpublish", "matches": [a.pk]})
    a.refresh_from_db()
    assert not a.is_published
    host_client.post(page, {"action": "selected", "verb": "publish", "matches": [a.pk]})
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_published and not b.is_published
    nothing = host_client.post(page, {"action": "publish"}, follow=True)
    assert "Select at least one match" in nothing.content.decode()


def test_the_table_is_for_schedule_editors(client_for, world):
    page = url("stage_publish", world)
    assert client_for("host").get(page).status_code == 200
    for role in ("anon", "viewer"):
        assert client_for(role).get(page).status_code != 200
        assert client_for(role).post(page, {"action": "publish"}).status_code != 200
    assert not Match.objects.published().exists()


# --- placeholders -----------------------------------------------------------------------


def test_placeholders_are_shown_by_default_and_hidden_per_match(world, host_client):
    row = world.match(
        1, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1"
    )
    title = lambda: [r.title for r in team_schedule(world.mine, public=True)["upcoming"]]  # noqa: E731
    assert title() == []  # internal: teams see nothing yet
    publishing.set_visibility(world.t, [row.pk], publishing.PUBLISH)
    assert title() == ["Soccer vs Winner SF1"]

    page = url("stage_publish", world)
    host_client.post(page, {"action": "selected", "verb": "hide_placeholders", "matches": [row.pk]})
    row.refresh_from_db()
    assert row.hide_placeholders
    # A working change: teams keep seeing the published text until it is published.
    assert title() == ["Soccer vs Winner SF1"]
    publishing.publish_changes(world.t)
    assert title() == ["Soccer vs Opponent to be decided"]
    # Once the slot is filled, the team shows whatever the flag says.
    row.refresh_from_db()
    row.away_team = world.rival
    row.save()
    publishing.publish_changes(world.t)
    assert title() == ["Soccer vs Rival"]

    host_client.post(page, {"action": "selected", "verb": "show_placeholders", "matches": [row.pk]})
    row.refresh_from_db()
    assert not row.hide_placeholders


# --- teams see published matches only ---------------------------------------------------


def _contact_client(team, email="mum@example.org"):
    user = UserFactory(email=email)
    TeamContact.objects.create(team=team, email=email, kind="mentor")
    client = Client()
    client.force_login(user)
    return client


def test_teams_do_not_see_internal_matches_anywhere(world):
    hidden_rival = TeamFactory(league=world.league, name="Hidden Rival")
    published = world.match(1, home_team=world.mine, away_team=world.rival, visibility="published")
    internal = world.match(2, home_team=world.mine, away_team=hidden_rival)
    seen = lambda public: {  # noqa: E731
        r.key for part in team_schedule(world.mine, public=public).values() for r in part
    }
    # The team portal (public=False) and the public page alike.
    assert seen(False) == {f"match-{published.pk}"}
    assert seen(True) == {f"match-{published.pk}"}
    schedule = reverse("portal:schedule", kwargs={"slug": world.t.slug, "team_pk": world.mine.pk})
    portal = _contact_client(world.mine).get(schedule).content.decode()
    assert "Soccer vs Rival" in portal and "Hidden Rival" not in portal
    keys = {i.key for i in soccer_team_items(world.t)}
    assert keys == {
        f"soccer.match:{published.pk}:{world.mine.pk}",
        f"soccer.match:{published.pk}:{world.rival.pk}",
    }
    publishing.set_visibility(world.t, [internal.pk], publishing.PUBLISH)
    assert len(seen(False)) == 2


def test_the_public_pages_leave_internal_matches_out(world, client):
    from soccer.views.display import upcoming_matches

    shown = world.match(1, home_team=world.mine, away_team=world.rival, visibility="published")
    world.match(2, home_team=world.rival, away_team=world.mine)
    page = reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    anon = client.get(page)
    assert [m.pk for m in anon.context["upcoming_matches"]] == [shown.pk]
    assert anon.context["upcoming_total"] == 1
    assert list(upcoming_matches(world.t)) == [shown]  # the public big-screen display
    assert (
        client.get(reverse("soccer:next_matches", kwargs={"slug": world.t.slug})).status_code == 200
    )


def test_staff_still_see_internal_matches(host_client, world):
    world.match(1, home_team=world.mine, away_team=world.rival)
    page = reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    assert len(host_client.get(page).context["upcoming_matches"]) == 1


def test_standings_and_results_are_public_whatever_the_visibility(world, client):
    from soccer.tests.factories import report_match

    row = world.match(1, home_team=world.mine, away_team=world.rival)
    report_match(row, 2, 1)
    page = reverse("soccer:league_standings", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    assert client.get(page).status_code == 200  # no visibility gate
    row.refresh_from_db()
    assert not row.is_published


# --- adding a match to a published round: the prompt ------------------------------------


def _round(world, *, published):
    swiss = StageFactory(league=world.league, stage_type="swiss", name="Swiss")
    round_ = StageRound.objects.create(stage=swiss, index=1)
    rows = [
        MatchFactory(
            stage=swiss,
            stage_round=round_,
            sequence=n,
            scheduled_start=START,
            visibility="published" if published else "internal",
        )
        for n in (1, 2)
    ]
    return swiss, round_, rows


def test_a_match_added_to_a_fully_published_round_asks_and_yes_publishes(world, host_client):
    swiss, round_, _rows = _round(world, published=True)
    added = MatchFactory(
        stage=swiss, stage_round=round_, sequence=3, scheduled_start=START, visibility="internal"
    )
    assert publishing.flag_added_matches(swiss, [added]) == [added]
    added.refresh_from_db()
    assert added.publish_prompt_pending and not added.is_published

    kwargs = {"slug": world.t.slug, "abbrev": "SO", "pk": swiss.pk}
    progress = host_client.get(reverse("soccer:stage_progress", kwargs=kwargs)).content.decode()
    assert "Everything else in this round is published." in progress
    assert "Publish this one too?" in progress and "prompt_yes" in progress
    assert "<dialog" in progress and "publish_prompt.js" in progress  # V8-17: a real modal dialog

    page = reverse("soccer:stage_publish", kwargs=kwargs)
    assert host_client.post(page, {"action": "prompt_yes"}).status_code == 302
    added.refresh_from_db()
    assert added.is_published and not added.publish_prompt_pending
    assert (
        "Everything else"
        not in host_client.get(reverse("soccer:stage_progress", kwargs=kwargs)).content.decode()
    )


def test_no_to_the_prompt_keeps_the_match_internal(world, host_client):
    swiss, round_, _rows = _round(world, published=True)
    added = MatchFactory(stage=swiss, stage_round=round_, sequence=3, visibility="internal")
    publishing.flag_added_matches(swiss, [added])
    kwargs = {"slug": world.t.slug, "abbrev": "SO", "pk": swiss.pk}
    host_client.post(reverse("soccer:stage_publish", kwargs=kwargs), {"action": "prompt_no"})
    added.refresh_from_db()
    assert not added.is_published and not added.publish_prompt_pending
    assert publishing.pending_prompts(swiss) == []


def test_no_prompt_when_something_else_in_the_round_is_internal(world):
    swiss, round_, rows = _round(world, published=True)
    publishing.set_visibility(world.t, [rows[0].pk], publishing.UNPUBLISH)
    added = MatchFactory(stage=swiss, stage_round=round_, sequence=3, visibility="internal")
    assert publishing.flag_added_matches(swiss, [added]) == []
    swiss2, round2, _ = _round(world, published=False)
    # (a second stage in the same league: every other match is internal, so nothing to ask)
    other = MatchFactory(stage=swiss2, stage_round=round2, sequence=9, visibility="internal")
    assert publishing.flag_added_matches(swiss2, [other]) == []


def test_the_fixture_writer_flags_a_new_row_of_a_published_planned_round(world):
    """A pairing that finds no planned row left is a new match in a published round."""
    from soccer.fixtures import generate_swiss_round
    from soccer.models import STAGE_TYPE_SWISS
    from soccer.tests.factories import make_soccer_stage, report_match

    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=2)
    generate_swiss_round(stage)
    planned = list(Match.objects.filter(stage=stage, stage_round__index=2).order_by("sequence"))
    assert len(planned) == 2
    publishing.publish_quietly(Match.objects.filter(pk__in=[m.pk for m in planned]))
    Match.objects.get(pk=planned[1].pk).delete()  # one planned slot fewer than pairings
    for match in Match.objects.filter(stage=stage, stage_round__index=1):
        report_match(match, 1, 0)

    generate_swiss_round(stage)

    round2 = Match.objects.filter(stage=stage, stage_round__index=2)
    assert round2.count() == 2
    kept, new = round2.get(pk=planned[0].pk), round2.exclude(pk=planned[0].pk).get()
    assert kept.is_published  # a planned row keeps its state when the teams are filled in
    assert not new.is_published and new.publish_prompt_pending
    assert publishing.pending_prompts(stage) == [new]


# --- the welcome mail -------------------------------------------------------------------


@pytest.fixture
def mailing(world):
    NotificationSettings.objects.create(tournament=world.t, enabled=True)
    world.mine.contacts.create(email="mum@example.test", kind="mentor")
    world.rival.contacts.create(email="dad@example.test", kind="mentor")
    for email in ("mum@example.test", "dad@example.test"):
        optins.record_optin(world.t, email, source="host")
    return world


def welcomes():
    return OutboundEmail.objects.filter(kind="welcome")


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_the_welcome_mail_waits_for_the_first_publish_and_goes_once(mailing):
    from core.models import NotificationOptIn

    world = mailing
    first, second = world.match(1), world.match(2)
    for row in NotificationOptIn.objects.filter(tournament=world.t):
        assert optins.queue_welcome(row) is None  # contacts were added: nothing yet
    assert welcomes().count() == 0

    publishing.set_visibility(world.t, [first.pk], publishing.PUBLISH)
    assert welcomes().count() == 2
    publishing.set_visibility(world.t, [second.pk], publishing.PUBLISH)
    publishing.set_visibility(world.t, [first.pk], publishing.UNPUBLISH)
    publishing.set_visibility(world.t, [first.pk], publishing.PUBLISH)
    assert welcomes().count() == 2  # first publish only


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_the_manual_welcome_is_confirmed_in_the_page_then_sent_once(host_client, mailing):
    world = mailing
    page = reverse("tournament:notification_welcome", kwargs={"slug": world.t.slug})
    assert "Not sent yet" in host_client.get(page).content.decode()

    first = host_client.post(page, {})
    assert (
        first.status_code == 200
        and "Send a welcome email to 2 addresses?" in first.content.decode()
    )
    assert welcomes().count() == 0  # the first step only asks

    assert host_client.post(page, {"confirm": "1"}).status_code == 302
    assert welcomes().count() == 2
    assert host_client.post(page, {"confirm": "1"}).status_code == 302
    assert welcomes().count() == 2  # unsent only


@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_the_manual_welcome_can_go_to_one_contact(host_client, mailing):
    from core.models import NotificationOptIn

    world = mailing
    chosen = NotificationOptIn.objects.get(tournament=world.t, email="dad@example.test")
    page = reverse("tournament:notification_welcome", kwargs={"slug": world.t.slug})
    host_client.post(page, {"optin": chosen.pk, "confirm": "1"})
    assert list(welcomes().values_list("to_email", flat=True)) == ["dad@example.test"]


def test_the_manual_welcome_needs_notifications_on(host_client, mailing):
    conf = NotificationSettings.objects.get(tournament=mailing.t)
    conf.enabled = False
    conf.save()
    page = reverse("tournament:notification_welcome", kwargs={"slug": mailing.t.slug})
    host_client.post(page, {"confirm": "1"})
    assert welcomes().count() == 0


# --- notifications default on -----------------------------------------------------------


def test_a_new_tournament_has_notifications_and_follow_on(client, region_admin, tournament):
    client.force_login(region_admin)
    response = client.post(
        reverse("core:tournament_create"),
        {
            "name": "Fresh",
            "slug": "fresh",
            "region": tournament.region,
            "start_date": "2026-06-01",
            "end_date": "2026-06-03",
            "timezone": "Europe/Bratislava",
            "description": "",
        },
    )
    assert response.status_code == 302
    conf = NotificationSettings.objects.get(tournament__slug="fresh")
    assert conf.enabled and conf.public_follow_enabled and conf.enabled_at is not None


# --- labels and to-do (U006) ------------------------------------------------------------


def test_the_host_team_page_says_when_matches_are_not_published(host_client, world):
    world.match(1, home_team=world.mine, away_team=world.rival)
    edit = reverse(
        "tournament:team_edit",
        kwargs={"slug": world.t.slug, "abbrev": "SO", "pk": world.mine.pk},
    )
    html = host_client.get(edit).content.decode()
    assert "Public team schedule" in html
    assert "Not published yet" in html and "teams can" in html
    publishing.set_visibility(world.t, list(Match.objects.values_list("pk", flat=True)), "publish")
    assert "Not published yet" not in host_client.get(edit).content.decode()


def test_the_todo_list_links_unpublished_matches_to_the_publish_table(world):
    from core.scopes import StaffSnapshot
    from core.setup.todo import TodoContext, league_todo

    world.match(1, home_team=world.mine, away_team=world.rival)
    world.match(2, home_team=world.mine, away_team=world.rival)

    def item():
        ctx = TodoContext.load(
            world.t, staff=StaffSnapshot(everything=True), leagues=[world.league]
        )
        return next(i for i in league_todo(world.league, ctx=ctx) if i.step == "publish")

    todo = item()
    assert todo.title == f"The schedule of 2 matches in {world.stage.name} are not published yet"
    assert todo.url == url("stage_publish", world) and not todo.done and not todo.required
    publishing.set_visibility(world.t, list(Match.objects.values_list("pk", flat=True)), "publish")
    assert item().done


def test_the_publish_table_shows_the_tournament_local_time_with_a_zone_label(host_client, world):
    """W-27: 10:00 UTC on 14 March 2030 is 11:00 in Berlin; the table must not show UTC."""
    world.t.timezone = "Europe/Berlin"
    world.t.save()
    world.match(0, home_team=world.mine, away_team=world.rival, label="SF1")
    html = host_client.get(url("stage_publish", world)).content.decode()
    assert "Thu 11:00" in html
    assert "Thu 10:00" not in html
    assert "(Europe/Berlin)" in html


def test_the_schedule_page_links_to_publish(host_client, world):
    world.match(1, home_team=world.mine, away_team=world.rival)
    # The stage schedule page is gone (P-C11): it redirects to the fixtures calendar, and the
    # stage's Publish button is on the progress page (the fixtures page shows the
    # "unpublished changes" banner with its link when there are any).
    assert host_client.get(url("stage_schedule", world)).status_code == 302
    html = host_client.get(url("stage_progress", world)).content.decode()
    assert url("stage_publish", world) in html


def test_the_publish_button_names_the_count_and_header_boxes_enable_it(host_client, world):
    world.match(1, home_team=world.mine, away_team=world.rival)
    html = host_client.get(url("stage_publish", world)).content.decode()
    assert 'src="/static/js/publish_table.js"' in html or "publish_table.js" in html
    script = (settings.BASE_DIR / "static/js/publish_table.js").read_text()
    assert "(tick matches first)" in script and "selected)" in script
