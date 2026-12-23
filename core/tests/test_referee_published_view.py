"""A referee's own list, notices and calendar feed follow the published schedule (PB-044,
PB-045); people who can edit the schedule see the working assignments."""

import icalendar
import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.ical import links
from core.notifications.items import soccer_referee_items
from core.tests.factories import UserFactory
from soccer.models import MatchReferee, RefereeTeamConflict
from soccer.publish import matches as publishing
from soccer.referees.conflict_alerts import NOTICE
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
from soccer.tests.publish_changes_helpers import _fresh_cache as _fresh_cache
from soccer.tests.publish_changes_helpers import publish, resave
from soccer.tests.publish_changes_helpers import world as world
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def referee(world, email):
    user = UserFactory(email=email)
    return RefereeFactory(tournament=world.t, person__user=user, person__email=email)


def client_of(ref):
    client = Client()
    client.force_login(ref.person.user)
    return client


def my_matches(ref):
    return client_of(ref).get(
        reverse("tournament:my_matches", kwargs={"slug": ref.tournament.slug})
    )


def listed(response):
    return [
        (a.match.pk, a.role)
        for key in ("upcoming", "unscheduled", "past")
        for a in response.context[key]
    ]


def home_count(ref):
    """The "upcoming matches" count of Home (opened from a page, so it does not redirect)."""
    response = client_of(ref).get(reverse("core:home"), HTTP_REFERER="http://testserver/")
    return response.context["upcoming_count"]


def unassign(match, ref):
    MatchReferee.objects.get(match=match, referee=ref).delete()


def feed(ref):
    cache.clear()  # the feed body is cached for a minute
    link = links.get_or_create_link(ref.tournament, "referee", referee=ref)[0]
    response = Client().get(reverse("core:ical_feed", args=[link.token]))
    events = icalendar.Calendar.from_ical(response.content).walk("VEVENT")
    return sorted(str(event["SUMMARY"]) for event in events)


def test_a_referee_follows_the_published_schedule_and_an_editor_the_working_one(world):
    """One world, scenarios in turn; each ends published, so the next starts clean."""
    # My matches, Home and the notices list the published assignments. Swapping the referees
    # is a change to publish: both lists stay as published.
    first, second = referee(world, "first@example.test"), referee(world, "second@example.test")
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    MatchRefereeFactory(match=m, referee=first)
    publish(world, m)
    MatchRefereeFactory(match=m, referee=second, role="assistant")
    unassign(m, first)
    assert listed(my_matches(first)) == [(m.pk, "main")]
    assert listed(my_matches(second)) == []
    assert home_count(second) == 0
    assert [i.scope for i in soccer_referee_items(world.t)] == [("referee", first.pk)]
    publishing.publish_changes(world.t)
    assert listed(my_matches(first)) == []
    assert listed(my_matches(second)) == [(m.pk, "assistant")]
    assert home_count(second) == 1
    assert [i.scope for i in soccer_referee_items(world.t)] == [("referee", second.pk)]

    # A changed role shows when published.
    ref = referee(world, "role@example.test")
    m = world.match(2, home_team=world.mine, away_team=world.rival)
    row = MatchRefereeFactory(match=m, referee=ref)
    publish(world, m)
    row.role = "reserve"
    row.save()
    assert listed(my_matches(ref)) == [(m.pk, "main")]
    publishing.publish_changes(world.t)
    assert listed(my_matches(ref)) == [(m.pk, "reserve")]

    # A conflict notice waits for the assignment to be published.
    ref = referee(world, "conflict@example.test")
    m = world.match(3, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    MatchRefereeFactory(match=m, referee=ref)
    RefereeTeamConflict.objects.create(referee=ref, team=world.mine)
    notice = NOTICE.format(code=m.code)
    assert my_matches(ref).context["conflict_notices"] == []
    publishing.publish_changes(world.t)
    assert my_matches(ref).context["conflict_notices"] == [notice]

    # The calendar feed lists the published assignments as last published.
    ref = referee(world, "feed@example.test")
    slot = world.match(
        4, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1"
    )
    later = world.match(5, home_team=world.mine, away_team=world.rival)
    internal = world.match(6, home_team=world.rival, away_team=world.third)
    row = MatchRefereeFactory(match=slot, referee=ref)
    MatchRefereeFactory(match=internal, referee=ref)
    publish(world, slot, later)
    before = ["Referee (Main): Mine v Winner SF1 (SO)"]
    assert feed(ref) == before
    # Working changes: a new assignment, a new role, hidden placeholders. Nothing moves yet.
    MatchRefereeFactory(match=later, referee=ref)
    row.role = "assistant"
    row.save()
    resave(slot, hide_placeholders=True)
    assert feed(ref) == before
    publishing.publish_changes(world.t)
    assert feed(ref) == [
        "Referee (Assistant): Mine v Opponent to be decided (SO)",
        "Referee (Main): Mine v Rival (SO)",
    ]
    # A removed assignment stays in the feed until it is published.
    unassign(later, ref)
    assert "Referee (Main): Mine v Rival (SO)" in feed(ref)
    publishing.publish_changes(world.t)
    assert feed(ref) == ["Referee (Assistant): Mine v Opponent to be decided (SO)"]

    # A referee who edits the schedule sees the working assignments there, and their own list
    # still follows the published version.
    editor = referee(world, "editor@example.test")
    give_permission(editor.person.user, world.t, "soccer.committee")
    m = world.match(7, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    MatchRefereeFactory(match=m, referee=editor)
    referee_page = client_of(editor).get(
        reverse("tournament:referee_matches", kwargs={"slug": world.t.slug, "pk": editor.pk})
    )
    assert listed(referee_page) == [(m.pk, "main")]
    assert listed(my_matches(editor)) == []

    # An internal match lists its live assignment.
    live = referee(world, "live@example.test")
    m = world.match(8, home_team=world.mine, away_team=world.rival)
    MatchRefereeFactory(match=m, referee=live)
    assert listed(my_matches(live)) == [(m.pk, "main")]
