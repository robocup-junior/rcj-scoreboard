"""Regression tests for the step 8 review findings (V8-*), over the publishing test world."""

from pathlib import Path

import pytest
from django.urls import reverse

from core.notifications.items import soccer_referee_items, soccer_team_items
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.publish.snapshot import PUBLISHED
from soccer.tests import test_publish_changes as base
from tests.audit_guard import unlogged_writes
from tests.calendar_tokens import with_tokens

at, publish, resave = base.at, base.publish, base.resave
# The publishing world (fixtures) of the publish-changes tests.
world = base.world
_fresh_cache = base._fresh_cache

pytestmark = pytest.mark.django_db


def publish_url(w):
    return reverse(
        "soccer:stage_publish", kwargs={"slug": w.t.slug, "abbrev": "SO", "pk": w.stage.pk}
    )


def test_v8_2_a_cancelled_published_match_can_be_published_from_the_table(world, host_client):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    internal_cancelled = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, m)
    resave(m, status=Match.Status.CANCELLED)
    resave(internal_cancelled, status=Match.Status.CANCELLED)
    html = host_client.get(publish_url(world)).content.decode()
    assert f'name="match_ids" value="{m.pk}"' in html
    # An internal cancelled match still has nothing to publish.
    assert f'name="match_ids" value="{internal_cancelled.pk}"' not in html
    host_client.post(
        publish_url(world), {"action": "selected", "verb": "publish", "matches": [m.pk]}
    )
    m.refresh_from_db()
    assert m.publish_state == PUBLISHED and m.published_snapshot["cancelled"] is True


def test_v8_2_a_cancelled_published_match_can_be_republished_and_made_internal(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, status=Match.Status.CANCELLED)
    result = publishing.set_visibility(world.t, [m.pk], publishing.REPUBLISH)
    assert result.changed == 1 and not result.skipped
    m.refresh_from_db()
    assert m.published_snapshot["cancelled"] is True
    assert publishing.set_visibility(world.t, [m.pk], publishing.UNPUBLISH).changed == 1


def test_v8_3_a_cancel_reaches_the_display_and_up_next_only_when_published(world):
    from django.test import Client

    from soccer.views.display import upcoming_matches

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, status=Match.Status.CANCELLED)
    league_page = reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    assert [x.pk for x in upcoming_matches(world.t)] == [m.pk]
    assert [x.pk for x in Client().get(league_page).context["upcoming_matches"]] == [m.pk]
    publishing.publish_changes(world.t)
    assert upcoming_matches(world.t) == []
    assert Client().get(league_page).context["upcoming_matches"] == []


def test_v8_4_hiding_placeholders_is_limited_to_the_stage_of_the_publish_page(world, host_client):
    from core.tests.factories import StageFactory

    mine = world.match(1, home_team=world.mine, away_team=None, away_placeholder="Winner of SF1")
    other_stage = StageFactory(league=world.league, name="Other", order=900)
    elsewhere = Match.objects.get(pk=world.match(2).pk)
    elsewhere.stage = other_stage
    elsewhere.save()
    host_client.post(
        publish_url(world),
        {"action": "hide_placeholders", "matches": [mine.pk, elsewhere.pk]},
    )
    mine.refresh_from_db()
    elsewhere.refresh_from_db()
    assert mine.hide_placeholders is True
    assert elsewhere.hide_placeholders is False


def test_v8_5_the_opponent_fingerprint_keeps_the_raw_placeholder_text(world):
    """A team's last known state from before this step has the raw placeholder; changing it to
    the humanized text would read as "opponent changed" for every open slot at deploy."""
    from core.notifications.items import display_opponent

    m = world.match(1, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1")
    publish(world, m)
    item = next(i for i in soccer_team_items(world.t) if i.scope == ("team", world.mine.pk))
    assert item.fp["opponent"] == "Winner of SO#0:SF1" and item.fp["opponent_known"] is False
    assert item.title == "Soccer match against Winner SF1"
    assert display_opponent("Winner of SO#0:SF1", False) == "Winner SF1"
    assert display_opponent("Rival", True) == "Rival"


def _referee(world, email="ref@example.test"):
    from soccer.tests.factories import RefereeFactory

    return RefereeFactory(tournament=world.t, person__email=email)


def test_v8_7_the_referee_feed_reads_the_published_version_in_a_batch(world):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from soccer.calendar.ical import _referee_items
    from soccer.tests.factories import MatchRefereeFactory

    ref = _referee(world)
    matches = [world.match(n, home_team=world.mine, away_team=world.rival) for n in range(1, 5)]
    for m in matches:
        MatchRefereeFactory(match=m, referee=ref)
    publish(world, matches[0])
    with CaptureQueriesContext(connection) as one:
        assert len(_referee_items(ref)) == 1
    publish(world, *matches)
    with CaptureQueriesContext(connection) as four:
        assert len(_referee_items(ref)) == 4
    assert len(four) == len(one)


def test_v8_9_referee_feed_and_notices_follow_hide_placeholders(world):
    from soccer.calendar.ical import _referee_items
    from soccer.tests.factories import MatchRefereeFactory

    ref = _referee(world)
    m = world.match(1, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1")
    MatchRefereeFactory(match=m, referee=ref)
    publish(world, m)
    (item,) = _referee_items(ref)
    assert "Winner SF1" in item.summary
    (notice,) = soccer_referee_items(world.t)
    assert notice.fp["away"] == "Winner of SO#0:SF1"
    resave(m, hide_placeholders=True)
    # A change to publish, like for the teams: the published version still names the slot.
    assert "Winner SF1" in _referee_items(ref)[0].summary
    publishing.publish_changes(world.t)
    (item,) = _referee_items(ref)
    assert "Opponent to be decided" in item.summary and "SF1" not in item.summary
    (notice,) = soccer_referee_items(world.t)
    assert notice.fp["away"] == "Opponent to be decided" and "SF1" not in notice.title


def test_v8_10_a_referee_assignment_change_is_an_unpublished_change_notified_on_publish(world):
    from soccer.publish.snapshot import CHANGED
    from soccer.tests.factories import MatchRefereeFactory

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


def test_v8_10_a_snapshot_without_referees_does_not_read_as_changed(world):
    from soccer.tests.factories import MatchRefereeFactory

    ref = _referee(world)
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    legacy = {
        k: v for k, v in Match.objects.get(pk=m.pk).published_snapshot.items() if k != "referees"
    }
    with unlogged_writes("test data: a snapshot from before referees were part of it"):
        Match.objects.filter(pk=m.pk).update(published_snapshot=legacy)
    MatchRefereeFactory(match=m, referee=ref)
    assert Match.objects.get(pk=m.pk).publish_state == PUBLISHED
    # Its notices fall back to the live assignments until the next publish.
    assert [i.scope for i in soccer_referee_items(world.t)] == [("referee", ref.pk)]


def test_v8_11_the_cancel_reminder_is_an_in_page_dialog_with_a_link_for_publishers(
    world, host_client
):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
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


def test_v8_11_the_automatic_pairing_path_queues_the_reminder_too(world, rf):
    from django.contrib.sessions.backends.db import SessionStore

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    other = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, m, other)
    resave(m, status=Match.Status.CANCELLED)  # as the pairing's kept rows are
    request = rf.get("/")
    request.session = SessionStore()
    assert publishing.remind_to_publish_cancels(request, world.stage, can_publish=True) == 1
    (entry,) = publishing.pop_publish_reminder(request)
    assert entry["codes"] == [m.code] and entry["url"] == publish_url(world)
    assert publishing.pop_publish_reminder(request) == []
    # Nothing to remind once the cancel is published.
    publishing.publish_changes(world.t)
    assert publishing.remind_to_publish_cancels(request, world.stage, can_publish=True) == 0


def test_the_publish_table_ticks_do_not_shadow_form_matches(world, host_client):
    """A form field called ``matches`` replaces ``form.matches`` (a DOM method) and made the
    page's other scripts throw; the ticks are ``match_ids`` and both names are still read."""
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    html = host_client.get(publish_url(world)).content.decode()
    assert f'name="match_ids" value="{m.pk}"' in html and 'name="matches"' not in html
    host_client.post(
        publish_url(world), {"action": "selected", "verb": "publish", "match_ids": [m.pk]}
    )
    m.refresh_from_db()
    assert m.is_published


def test_v8_15_copy_names_the_verbs_the_same_everywhere(world, host_client, monkeypatch):
    import json

    from core.archive import TournamentArchived

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    calendar = reverse("tournament:calendar_publish", kwargs={"slug": world.t.slug})

    def post(verb):
        return host_client.post(
            calendar,
            json.dumps(with_tokens({"verb": verb, "matches": [m.pk]}, host_client, calendar)),
            content_type="application/json",
        )

    assert post("unpublish").json()["message"] == "Made internal 1 match(es)."
    host_client.post(
        publish_url(world), {"action": "selected", "verb": "publish", "match_ids": [m.pk]}
    )

    def flashes(data):
        response = host_client.post(publish_url(world), data, follow=True)
        return [str(x) for x in response.context["messages"]]

    verb = {"action": "selected", "verb": "unpublish", "match_ids": [m.pk]}
    assert "Made internal 1 match(es)." in flashes(verb)
    assert "Choose Publish, Make internal or a placeholder setting." in flashes(
        {"action": "bogus", "match_ids": [m.pk]}
    )

    # An archive that lands between the page and the locked write is a 423, not a 500.
    def archived(*args, **kwargs):
        raise TournamentArchived(world.t)

    monkeypatch.setattr(publishing, "set_visibility", archived)
    assert post("publish").status_code == 423


def test_v8_19_the_welcome_page_copy_and_the_confirm_step_edge_cases(world, host_client):
    from core.models import NotificationOptIn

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


def test_v8_20_small_maintainability_fixes(world, host_client):
    import inspect

    from core.stage_summary import fixture_summaries

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, scheduled_start=at(18))
    assert fixture_summaries([world.stage])[world.stage.pk].changed_count == 1
    # Without the count, no snapshot is read for it (a visitor's league page).
    assert fixture_summaries([world.stage], with_changes=False)[world.stage.pk].changed_count == 0
    # The split button has no |safe attribute string; the calendar still finds its button.
    assert "|safe" not in Path("templates/soccer/_publish_split.html").read_text()
    calendar = reverse("tournament:calendar", kwargs={"slug": world.t.slug})
    assert "data-calendar-publish" in host_client.get(calendar).content.decode()
    # The services layer does not import a view module.
    source = inspect.getsource(publishing)
    assert "from soccer.views" not in source and "import soccer.views" not in source
