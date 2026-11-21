"""The Approvals box "What this means right now" (CONCEPT-3, VOL-3, VOL-5)."""

import pytest
from django.urls import reverse

from core.models import JoinLink, TodoDismissal
from core.tests.factories import TournamentFactory, TournamentMembershipFactory, UserFactory
from core.volunteer_requests import SENTENCES, join_summary
from tests.helpers import roles

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=True)


def _at_once(tournament, label="Soccer volunteers"):
    return JoinLink.create_for(
        tournament, label=label, auto_approve=True, roles=roles(tournament, "soccer.scorekeeper")
    )


def test_default_state_has_the_five_lines_and_no_warning(tournament):
    _at_once(tournament)
    summary = join_summary(tournament, list(tournament.join_links.all()))
    assert summary["lines"][0] == SENTENCES["v2v_on"]
    assert summary["lines"][1] == SENTENCES["referees_on"]
    assert summary["lines"][2] == SENTENCES["form_on"]
    assert "Whoever opens Soccer volunteers" in summary["lines"][3]
    assert "Soccer: Scorekeeper" in summary["lines"][3] or "Scorekeeper" in summary["lines"][3]
    assert summary["lines"][4] == SENTENCES["shown_on"]
    assert not summary["warning"] and not summary["note"]


@pytest.mark.parametrize(
    ("changes", "index", "key"),
    [
        ({"volunteers_may_decide_requests": False}, 0, "v2v_off"),
        ({"referees_may_decide_requests": False}, 1, "referees_off"),
        ({"accept_volunteer_requests": False}, 2, "form_off"),
        ({"is_public": False}, 2, "form_private"),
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
    page = reverse("tournament:people_accounts", kwargs={"slug": tournament.slug})
    first = client.get(page)
    panel = first.context["join_panel"]
    assert panel["summary"]["warning"] and not panel["summary_dismissed"]
    done = reverse("tournament:join_warning_done", kwargs={"slug": tournament.slug})
    client.post(done, {"key": panel["summary"]["dismissed_key"]})
    assert TodoDismissal.objects.filter(key=panel["summary"]["dismissed_key"]).exists()
    assert client.get(page).context["join_panel"]["summary_dismissed"]
    tournament.refresh_from_db()
    tournament.referees_may_decide_requests = False
    tournament.save()
    assert not client.get(page).context["join_panel"]["summary_dismissed"]


def test_a_stale_key_marks_nothing(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=tournament, role="host")
    client.force_login(host)
    done = reverse("tournament:join_warning_done", kwargs={"slug": tournament.slug})
    client.post(done, {"key": "volunteers:direct_join:nope"})
    assert not TodoDismissal.objects.exists()
