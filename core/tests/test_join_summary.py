"""The Approvals box "What this means right now" (CONCEPT-3, VOL-3, VOL-5)."""

import pytest
from django.urls import reverse

from core.models import JoinLink, TodoDismissal
from core.people.applications import SENTENCES, join_summary
from core.people.models import Role
from core.tests.factories import TournamentFactory, TournamentMembershipFactory, UserFactory
from tests.helpers import roles

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=True)


def _at_once(tournament, label="Soccer volunteers"):
    return JoinLink.create_for(
        tournament, label=label, auto_approve=True, roles=roles(tournament, "soccer.inspector")
    )


def test_the_join_summary(tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    defaults = {
        "accept_volunteer_requests": True,
        "volunteers_may_decide_requests": True,
        "show_join_link_to_members": True,
        "is_public": True,
    }

    def reset():
        for name, value in defaults.items():
            setattr(tournament, name, value)

    link = _at_once(tournament)
    # The default state has the five lines and no warning.
    summary = join_summary(tournament, [link])
    assert summary["lines"][0] == SENTENCES["v2v_on"]
    assert summary["lines"][1] == SENTENCES["form_on"]
    assert "Whoever opens Soccer volunteers" in summary["lines"][2]
    assert "Soccer: Robot inspector" in summary["lines"][2]
    assert summary["lines"][3] == SENTENCES["shown_on"]
    assert not summary["warning"] and not summary["note"]
    # Each switch has one sentence per state.
    for changes, index, key in (
        ({"volunteers_may_decide_requests": False}, 0, "v2v_off"),
        ({"accept_volunteer_requests": False}, 1, "form_off"),
        ({"is_public": False}, 1, "form_private"),
    ):
        reset()
        for name, value in changes.items():
            setattr(tournament, name, value)
        assert join_summary(tournament, [link])["lines"][index] == SENTENCES[key], key
    reset()
    # The sentence about who sees the card names them.
    on = join_summary(tournament, [link])["lines"][3]
    assert on == SENTENCES["shown_on"] and "volunteers who may accept applications" in on
    tournament.volunteers_may_decide_requests = False
    off = join_summary(tournament, [link])["lines"][3]
    assert off == SENTENCES["shown_on_staff"]
    assert "Staff and referees see only the links of their own sport" in off
    assert "Volunteers do not" in off
    reset()
    # Links say what happens, and a no-roles link waits.
    referees = JoinLink.create_for(
        tournament, label="Referees", roles=roles(tournament, "soccer.committee")
    )
    bare = JoinLink.create_for(tournament, label="Bare", auto_approve=True)  # no roles
    lines = join_summary(tournament, [link, referees, bare])["lines"]
    assert any("Referees lands on the wait list with" in line for line in lines)
    assert any("Bare lands on the wait list. It has no roles" in line for line in lines)
    # No active link, and a deactivated one.
    gone = _at_once(tournament, label="Gone")
    gone.deactivate()
    lines = join_summary(tournament, [gone])["lines"]
    assert SENTENCES["links_none"] in lines and SENTENCES["shown_on_no_link"] in lines
    # The warning when v2v has nothing to approve or show, and the key changes with the switches.
    tournament.accept_volunteer_requests = False
    tournament.show_join_link_to_members = False
    summary = join_summary(tournament, [link])
    assert summary["warning"].startswith(SENTENCES["warning"])
    assert "Soccer volunteers) but is not shown to members" in summary["warning"]
    assert summary["lines"][-1] == SENTENCES["shown_off"]
    tournament.show_join_link_to_members = True
    assert join_summary(tournament, [link])["dismissed_key"] != summary["dismissed_key"]
    # A plain note when v2v is off and nothing is set up.
    tournament.volunteers_may_decide_requests = False
    summary = join_summary(tournament, [])
    assert summary["note"] == SENTENCES["note"] and not summary["warning"]
    reset()
    # A link shown in the card counts as passed on for the warning and the note: members see an
    # at-once link in the Invite people card, so nobody has to wait; hide it and they do.
    tournament.accept_volunteer_requests = False
    assert not join_summary(tournament, [link])["warning"]
    tournament.volunteers_may_decide_requests = False
    assert not join_summary(tournament, [link])["note"]
    tournament.show_join_link_to_members = False
    assert join_summary(tournament, [link])["note"] == SENTENCES["note"]
    reset()
    # An at-once link of several sports does not count as passed on: it shows only to people who
    # hold both, so no deciding volunteer of one sport can hand it out. A one-sport or a
    # sport-free link still counts.
    tournament.accept_volunteer_requests = False
    soccer = roles(tournament, "soccer.inspector")
    rescue = roles(tournament, "rescue.judge")
    both = JoinLink.create_for(tournament, label="Both", auto_approve=True, roles=soccer + rescue)
    warning = join_summary(tournament, [both])["warning"]
    assert "these links (Both) only if they belong to every sport" in warning
    assert "mark this as done" in warning
    tournament.show_join_link_to_members = False
    hidden_warning = join_summary(tournament, [both])["warning"]
    assert "Both) but is not shown to members" in hidden_warning
    tournament.show_join_link_to_members = True
    archived_warning = join_summary(tournament, [both], overrides={"is_archived": True})["warning"]
    assert archived_warning == hidden_warning
    one = JoinLink.create_for(tournament, label="One", auto_approve=True, roles=soccer)
    assert not join_summary(tournament, [both, one])["warning"]
    general = Role.objects.create(tournament=tournament, name="Desk")
    free = JoinLink.create_for(tournament, label="Free", auto_approve=True, roles=[general])
    assert not join_summary(tournament, [both, free])["warning"]
    tournament.volunteers_may_decide_requests = False
    assert join_summary(tournament, [both])["note"] == SENTENCES["note"]


def test_the_warning_can_be_marked_as_done_and_returns_on_change(client, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)
    done = reverse("tournament:join_warning_done", kwargs={"slug": tournament.slug})
    # A stale key marks nothing.
    client.post(done, {"key": "volunteers:direct_join:nope"})
    assert not TodoDismissal.objects.exists()
    tournament.accept_volunteer_requests = False
    tournament.show_join_link_to_members = False
    tournament.save()
    _at_once(tournament)
    page = reverse("tournament:join_links", kwargs={"slug": tournament.slug})
    first = client.get(page)
    panel = first.context["join_panel"]
    assert panel["summary"]["warning"] and not panel["summary_dismissed"]
    client.post(done, {"key": panel["summary"]["dismissed_key"]})
    assert TodoDismissal.objects.filter(key=panel["summary"]["dismissed_key"]).exists()
    assert client.get(page).context["join_panel"]["summary_dismissed"]
    link = tournament.join_links.get()
    link.label = "Renamed"  # a change that matters: a new key
    link.save(update_fields=["label"])
    assert not client.get(page).context["join_panel"]["summary_dismissed"]
