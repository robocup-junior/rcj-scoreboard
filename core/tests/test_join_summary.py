"""The Approvals box "What this means right now" (CONCEPT-3, VOL-3, VOL-5)."""

import pytest
from django.urls import reverse

from core.models import JoinLink, TodoDismissal
from core.people.applications import SENTENCES, join_summary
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


def test_default_state_has_the_five_lines_and_no_warning(tournament):
    _at_once(tournament)
    summary = join_summary(tournament, list(tournament.join_links.all()))
    assert summary["lines"][0] == SENTENCES["v2v_on"]
    assert summary["lines"][1] == SENTENCES["form_on"]
    assert "Whoever opens Soccer volunteers" in summary["lines"][2]
    assert "Soccer: Robot inspector" in summary["lines"][2]
    assert summary["lines"][3] == SENTENCES["shown_on"]
    assert not summary["warning"] and not summary["note"]


@pytest.mark.parametrize(
    ("changes", "index", "key"),
    [
        ({"volunteers_may_decide_requests": False}, 0, "v2v_off"),
        ({"accept_volunteer_requests": False}, 1, "form_off"),
        ({"is_public": False}, 1, "form_private"),
    ],
)
def test_each_switch_has_one_sentence_per_state(tournament, changes, index, key):
    _at_once(tournament)
    for name, value in changes.items():
        setattr(tournament, name, value)
    assert (
        join_summary(tournament, list(tournament.join_links.all()))["lines"][index]
        == SENTENCES[key]
    )


def test_links_say_what_happens_and_a_no_roles_link_waits(tournament):
    _at_once(tournament)
    JoinLink.create_for(tournament, label="Referees", roles=roles(tournament, "soccer.committee"))
    JoinLink.create_for(tournament, label="Bare", auto_approve=True)  # no roles
    lines = join_summary(tournament, list(tournament.join_links.all()))["lines"]
    assert any("Referees lands on the wait list with" in line for line in lines)
    assert any("Bare lands on the wait list. It has no roles" in line for line in lines)


def test_no_active_link_and_a_deactivated_one(tournament):
    link = _at_once(tournament)
    link.deactivate()
    lines = join_summary(tournament, list(tournament.join_links.all()))["lines"]
    assert SENTENCES["links_none"] in lines and SENTENCES["shown_on_no_link"] in lines


def test_warning_when_v2v_has_nothing_to_approve_or_show(tournament):
    tournament.accept_volunteer_requests = False
    tournament.show_join_link_to_members = False
    link = _at_once(tournament)
    summary = join_summary(tournament, [link])
    assert summary["warning"].startswith(SENTENCES["warning"])
    assert "Soccer volunteers) but is not shown to members" in summary["warning"]
    assert summary["lines"][-1] == SENTENCES["shown_off"]


def test_plain_note_when_v2v_is_off_and_nothing_is_set_up(tournament):
    tournament.accept_volunteer_requests = False
    tournament.volunteers_may_decide_requests = False
    summary = join_summary(tournament, [])
    assert summary["note"] == SENTENCES["note"] and not summary["warning"]


def test_the_key_changes_with_the_switches(tournament):
    link = _at_once(tournament)
    first = join_summary(tournament, [link])["dismissed_key"]
    tournament.show_join_link_to_members = False
    assert join_summary(tournament, [link])["dismissed_key"] != first


def test_the_warning_can_be_marked_as_done_and_returns_on_change(client, tournament):
    tournament.accept_volunteer_requests = False
    tournament.show_join_link_to_members = False
    tournament.save()
    _at_once(tournament)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)
    page = reverse("tournament:join_links", kwargs={"slug": tournament.slug})
    first = client.get(page)
    panel = first.context["join_panel"]
    assert panel["summary"]["warning"] and not panel["summary_dismissed"]
    done = reverse("tournament:join_warning_done", kwargs={"slug": tournament.slug})
    client.post(done, {"key": panel["summary"]["dismissed_key"]})
    assert TodoDismissal.objects.filter(key=panel["summary"]["dismissed_key"]).exists()
    assert client.get(page).context["join_panel"]["summary_dismissed"]
    link = tournament.join_links.get()
    link.label = "Renamed"  # a change that matters: a new key
    link.save(update_fields=["label"])
    assert not client.get(page).context["join_panel"]["summary_dismissed"]


def test_a_stale_key_marks_nothing(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)
    done = reverse("tournament:join_warning_done", kwargs={"slug": tournament.slug})
    client.post(done, {"key": "volunteers:direct_join:nope"})
    assert not TodoDismissal.objects.exists()


def test_the_shown_sentence_names_who_sees_the_card(tournament):
    link = _at_once(tournament)
    on = join_summary(tournament, [link])["lines"][3]
    assert on == SENTENCES["shown_on"] and "volunteers who may accept applications" in on
    tournament.volunteers_may_decide_requests = False
    off = join_summary(tournament, [link])["lines"][3]
    assert off == SENTENCES["shown_on_staff"]
    assert "Staff and referees see only the links of their own sport" in off
    assert "Volunteers do not" in off


def test_a_link_shown_in_the_card_counts_as_passed_on_for_the_warning_and_the_note(tournament):
    """Members see an at-once link in the Invite people card: nobody has to wait, so neither the
    volunteers' warning nor the "nobody can join" note applies; hide it and they do."""
    tournament.accept_volunteer_requests = False
    link = _at_once(tournament)
    assert not join_summary(tournament, [link])["warning"]
    tournament.volunteers_may_decide_requests = False
    assert not join_summary(tournament, [link])["note"]
    tournament.show_join_link_to_members = False
    assert join_summary(tournament, [link])["note"] == SENTENCES["note"]


def test_an_at_once_link_of_several_sports_does_not_count_as_passed_on(tournament):
    """A link naming two sports shows only to people who hold both: no deciding volunteer of one
    sport can hand it out, so with the form off the volunteers' warning stays; a one-sport or
    a sport-free link still counts."""
    from core.people.models import Role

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
