"""Publishing and visibility (2026-11-03): one visibility per match, bulk actions, the host
table, hide placeholders, the "publish this one too?" prompt, teams seeing published matches
only, derived stage completion and the welcome mail at the first publish."""

import datetime as dt
import re

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse

from core.models import (
    NotificationOptIn,
    NotificationSettings,
    OutboundEmail,
    StageRound,
    TeamContact,
)
from core.notifications import optin as optins
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.teams.schedule import team_schedule
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.fixtures.generate import generate_fixtures
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.publish import matches as publishing
from soccer.publish.notices import team_items
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match
from soccer.tests.publish_changes_helpers import publish_changes
from soccer.views.display import upcoming_matches
from tests.facets import run_facets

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


# --- the model and the bulk actions -----------------------------------------------------


def facet_visibility_is_internal_by_default_and_bulk_actions_skip_what_cannot_publish(world, host):
    row = Match.objects.create(stage=world.stage, sequence=1)
    assert (row.visibility, row.hide_placeholders, row.published_at) == ("internal", False, None)
    assert not row.is_published
    assert list(Match.objects.published()) == [] and list(Match.objects.internal()) == [row]

    a, b = world.match(2, home_team=world.mine, away_team=world.rival), world.match(3)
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

    # Byes and cancelled matches are skipped, the rest still publish; a time is not needed.
    ok = world.match(4)
    cancelled = world.match(5, status=Match.Status.CANCELLED)
    bye = world.match(6, is_bye=True, away_team=None)
    untimed = world.match(7, scheduled_start=None)
    result = publishing.set_visibility(
        world.t, [ok.pk, cancelled.pk, bye.pk, untimed.pk], publishing.PUBLISH, actor=host
    )
    assert result.changed == 2 and len(result.skipped) == 2
    assert set(Match.objects.published().exclude(pk=b.pk)) == {ok, untimed}
    # Only matches of this tournament are touched.
    foreign = MatchFactory(visibility="internal")
    assert publishing.set_visibility(world.t, [foreign.pk], publishing.PUBLISH).changed == 0
    foreign.refresh_from_db()
    assert not foreign.is_published

    # A knockout is grouped by round.
    knockout = StageFactory(league=world.league, name="KO", stage_type="single_elim")
    for seq, label in enumerate(("QF1", "QF2", "SF1", "F"), start=1):
        MatchFactory(stage=knockout, sequence=seq, code=f"SO#{knockout.order}:{label}")
    titles = [title for title, _ in publishing.rounds_of(knockout)]
    assert titles == ["Quarter-finals", "Semi-finals", "Final"]


# --- the host table ---------------------------------------------------------------------


def _todo_item(world):
    ctx = TodoContext.load(world.t, staff=StaffSnapshot(everything=True), leagues=[world.league])
    return next(i for i in league_todo(world.league, ctx=ctx) if i.step == "publish")


def facet_the_host_table_publishes_the_selection_and_shows_local_time_and_placeholders(
    host_client, world
):
    world.t.timezone = "Europe/Berlin"
    world.t.save()
    a, b = world.match(1, label="SF1"), world.match(2)
    todo = _todo_item(world)
    assert todo.title == f"The schedule of 2 matches in {world.stage.name} are not published yet"
    assert todo.url == url("stage_publish", world) and not todo.done and not todo.required

    page = url("stage_publish", world)
    response = host_client.get(page)
    html = response.content.decode()
    assert response.status_code == 200
    assert f'name="match_ids" value="{a.pk}"' in html
    for label in ("Publish", "Unpublish", "Hide placeholders", "Show placeholders", "Select all"):
        assert label in html
    assert "Publish all" not in html
    assert 'id="publish-verb"' in html and "Not published" in html
    assert " disabled" in re.search(r'<button[^>]*id="publish-selected"[^>]*>', html).group(0)
    # W-27: 10:30 UTC on 14 March 2030 is 11:30 in Berlin; the table must not show UTC.
    assert "Thu 11:30" in html and "Thu 10:30" not in html and "(Europe/Berlin)" in html

    assert host_client.post(page, {"action": "publish", "match_ids": [a.pk]}).status_code == 302
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_published and not b.is_published
    host_client.post(page, {"action": "publish", "match_ids": [a.pk, b.pk]})
    host_client.post(page, {"action": "unpublish", "match_ids": [b.pk]})
    host_client.post(page, {"action": "republish", "match_ids": [a.pk]})
    # The split button: the dropdown's verb is applied to the ticked rows.
    host_client.post(page, {"action": "selected", "verb": "unpublish", "match_ids": [a.pk]})
    a.refresh_from_db()
    assert not a.is_published
    host_client.post(page, {"action": "selected", "verb": "publish", "match_ids": [a.pk]})
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.is_published and not b.is_published
    nothing = host_client.post(page, {"action": "publish"}, follow=True)
    assert "Select at least one match" in nothing.content.decode()

    # Placeholders are shown by default and hidden per match.
    row = world.match(
        3, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1"
    )
    title = lambda: [r.title for r in team_schedule(world.mine, public=True)["upcoming"]]  # noqa: E731
    assert title() == []  # internal: teams see nothing yet
    edit = reverse(
        "tournament:team_edit", kwargs={"slug": world.t.slug, "abbrev": "SO", "pk": world.mine.pk}
    )
    html = host_client.get(edit).content.decode()
    assert "See the team's public page" in html
    assert "Not published yet" in html and "teams can" in html
    publishing.set_visibility(world.t, [row.pk], publishing.PUBLISH)
    assert "Not published yet" not in host_client.get(edit).content.decode()
    assert title() == ["Soccer vs Winner SF1"]
    host_client.post(
        page, {"action": "selected", "verb": "hide_placeholders", "match_ids": [row.pk]}
    )
    row.refresh_from_db()
    assert row.hide_placeholders
    # A working change: teams keep seeing the published text until it is published.
    assert title() == ["Soccer vs Winner SF1"]
    publish_changes(world.t)
    assert title() == ["Soccer vs Opponent to be decided"]
    # Once the slot is filled, the team shows whatever the flag says.
    row.refresh_from_db()
    row.away_team = world.rival
    row.save()
    publish_changes(world.t)
    assert title() == ["Soccer vs Rival"]
    host_client.post(
        page, {"action": "selected", "verb": "show_placeholders", "match_ids": [row.pk]}
    )
    row.refresh_from_db()
    assert not row.hide_placeholders

    # The stage schedule page is gone (P-C11): it redirects to the fixtures calendar, and the
    # stage's Publish button is on the progress page.
    assert host_client.get(url("stage_schedule", world)).status_code == 302
    assert page in host_client.get(url("stage_progress", world)).content.decode()
    publishing.set_visibility(world.t, list(Match.objects.values_list("pk", flat=True)), "publish")
    assert _todo_item(world).done


# --- teams see published matches only ---------------------------------------------------


def _contact_client(team, email="mum@example.org"):
    user = UserFactory(email=email)
    TeamContact.objects.create(team=team, email=email, kind="mentor")
    client = Client()
    client.force_login(user)
    return client


def facet_teams_and_the_public_do_not_see_internal_matches_but_staff_do(world, client, host_client):
    hidden_rival = TeamFactory(league=world.league, name="Hidden Rival")
    published = world.match(1, home_team=world.mine, away_team=world.rival, visibility="published")
    internal = world.match(2, home_team=world.mine, away_team=hidden_rival)
    seen = lambda public: {  # noqa: E731
        r.key for part in team_schedule(world.mine, public=public).values() for r in part
    }
    # The team portal (public=False) and the public page alike.
    assert seen(False) == {f"match-{published.pk}"}
    assert seen(True) == {f"match-{published.pk}"}
    home = reverse("portal:home", kwargs={"slug": world.t.slug, "team_pk": world.mine.pk})
    portal = _contact_client(world.mine).get(home).content.decode()
    assert "Soccer vs Rival" in portal and "Hidden Rival" not in portal
    keys = {i.key for i in team_items(world.t)}
    assert keys == {
        f"soccer.match:{published.pk}:{world.mine.pk}",
        f"soccer.match:{published.pk}:{world.rival.pk}",
    }
    page = reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    anon = Client().get(page)
    assert [m.pk for m in anon.context["upcoming_matches"]] == [published.pk]
    assert anon.context["upcoming_total"] == 1
    assert list(upcoming_matches(world.t)) == [published]  # the public big-screen display
    assert (
        Client().get(reverse("soccer:next_matches", kwargs={"slug": world.t.slug})).status_code
        == 200
    )
    assert len(host_client.get(page).context["upcoming_matches"]) == 2  # staff still see it

    # Standings and results are public whatever the visibility.
    report_match(internal, 2, 1)
    standings = reverse("soccer:league_standings", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    assert client.get(standings).status_code == 200  # no visibility gate
    internal.refresh_from_db()
    assert not internal.is_published
    publishing.set_visibility(world.t, [internal.pk], publishing.PUBLISH)
    assert len(seen(False)) == 2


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


def facet_a_match_added_to_a_fully_published_round_asks_and_the_answer_is_kept(world, host_client):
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
    assert "publish_prompt.js" in progress  # V8-17: asked in the shared modal dialog
    # Without JavaScript the question and its form are on the page, not hidden.
    assert re.search(r'<section id="publish-prompt"[^>]*>', progress)
    assert 'id="publish-prompt" hidden' not in progress

    page = reverse("soccer:stage_publish", kwargs=kwargs)
    assert host_client.post(page, {"action": "prompt_yes"}).status_code == 302
    added.refresh_from_db()
    assert added.is_published and not added.publish_prompt_pending
    assert (
        "Everything else"
        not in host_client.get(reverse("soccer:stage_progress", kwargs=kwargs)).content.decode()
    )

    # No keeps the match internal; then no further match is asked about while it stays so.
    declined = MatchFactory(stage=swiss, stage_round=round_, sequence=4, visibility="internal")
    publishing.flag_added_matches(swiss, [declined])
    host_client.post(page, {"action": "prompt_no"})
    declined.refresh_from_db()
    assert not declined.is_published and not declined.publish_prompt_pending
    assert publishing.pending_prompts(swiss) == []
    later = MatchFactory(stage=swiss, stage_round=round_, sequence=5, visibility="internal")
    assert publishing.flag_added_matches(swiss, [later]) == []
    # Nothing to ask in a round where every other match is internal.
    swiss2, round2, _ = _round(world, published=False)
    other = MatchFactory(stage=swiss2, stage_round=round2, sequence=9, visibility="internal")
    assert publishing.flag_added_matches(swiss2, [other]) == []


def facet_the_fixture_writer_flags_a_new_row_of_a_published_planned_round(world):
    """A pairing that finds no planned row left is a new match in a published round."""
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=2)
    generate_fixtures(stage)
    planned = list(Match.objects.filter(stage=stage, stage_round__index=2).order_by("sequence"))
    assert len(planned) == 2
    publishing.publish_quietly(Match.objects.filter(pk__in=[m.pk for m in planned]))
    Match.objects.get(pk=planned[1].pk).delete()  # one planned slot fewer than pairings
    for match in Match.objects.filter(stage=stage, stage_round__index=1):
        report_match(match, 1, 0)

    generate_fixtures(stage)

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


@pytest.mark.sweep
@override_settings(PUBLIC_BASE_URL="https://x.example.test")
def test_the_welcome_mail_waits_for_the_first_publish_and_goes_once(mailing):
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
def test_the_manual_welcome_needs_notifications_on_is_confirmed_in_the_page_and_sent_once(
    host_client, mailing
):
    world = mailing
    page = reverse("tournament:notification_welcome", kwargs={"slug": world.t.slug})
    conf = NotificationSettings.objects.get(tournament=world.t)
    conf.enabled = False
    conf.save()
    host_client.post(page, {"confirm": "1"})
    assert welcomes().count() == 0, "notifications off"
    conf.enabled = True
    conf.save()

    assert "Not sent yet" in host_client.get(page).content.decode()
    first = host_client.post(page, {})
    assert (
        first.status_code == 200
        and "Send a welcome email to 2 addresses?" in first.content.decode()
    )
    assert welcomes().count() == 0  # the first step only asks

    chosen = NotificationOptIn.objects.get(tournament=world.t, email="dad@example.test")
    host_client.post(page, {"optin": chosen.pk, "confirm": "1"})
    assert list(welcomes().values_list("to_email", flat=True)) == ["dad@example.test"]
    assert host_client.post(page, {"confirm": "1"}).status_code == 302
    assert welcomes().count() == 2
    assert host_client.post(page, {"confirm": "1"}).status_code == 302
    assert welcomes().count() == 2  # unsent only


# --- notifications default on -----------------------------------------------------------


@pytest.mark.sweep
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


def test_publishing_and_visibility_part_1(public_tournament, world, host, host_client, client):
    """Publishing and visibility: one world per facet, each rolled back (run_facets). (Part 1 of 2.)"""
    run_facets(
        locals(),
        facet_the_host_table_publishes_the_selection_and_shows_local_time_and_placeholders,
        facet_the_fixture_writer_flags_a_new_row_of_a_published_planned_round,
    )


def test_publishing_and_visibility_part_2(public_tournament, world, host, host_client, client):
    """Publishing and visibility: one world per facet, each rolled back (run_facets). (Part 2 of 2.)"""
    run_facets(
        locals(),
        facet_visibility_is_internal_by_default_and_bulk_actions_skip_what_cannot_publish,
        facet_teams_and_the_public_do_not_see_internal_matches_but_staff_do,
        facet_a_match_added_to_a_fully_published_round_asks_and_the_answer_is_kept,
    )
