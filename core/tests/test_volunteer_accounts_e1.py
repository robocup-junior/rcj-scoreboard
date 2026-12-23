"""W3-E1: the admin sidebar is staff only; requests are decided under People, with a
count in the sidebar; no Request to volunteer for someone with permissions; join links of other
kinds of league make no referee; role ticks carry the kind of league; Rescue, OnStage, Soccer."""

import re

import pytest
from django.urls import reverse

from core.models import JoinLink, TeamContact
from core.people.join_links import ensure_default_join_links
from core.people.models import Person
from core.tests.facet_runner import run_facets
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory, make_applicant
from core.tests.volunteer_form_helpers import TICK
from tests.helpers import decide_data, make_caller

pytestmark = pytest.mark.django_db


def _dash(client, tournament):
    response = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    return response.content.decode()


def _sidebar(body):
    """Scope navigation checks to the sidebar, not the page's Dashboard breadcrumb."""
    match = re.search(r'<aside\b[^>]*id="app-sidebar"[^>]*>(.*?)</aside>', body, re.S)
    return match.group(1) if match else ""


@pytest.fixture
def public_t(tournament):
    tournament.is_public = True
    tournament.accept_volunteer_requests = True
    tournament.save()
    LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    return tournament


ADMIN_ENTRIES = (">Leagues<", ">Teams<", ">Fields &amp; rooms<", ">People<")


def facet_below_committee_see_no_admin_sidebar_and_no_fields_link(client_for, public_t):
    """The calendar card replaces the hero's Full schedule; Fields & rooms is a committee page."""
    for role in ("viewer", "soccer.inspector", "anon"):
        dashboard = _dash(client_for(role), public_t)
        body = _sidebar(dashboard)
        assert ">Dashboard<" in body or role == "anon", role
        for entry in ADMIN_ENTRIES:
            assert entry not in body, (role, entry)
        assert 'id="tournament-calendar"' in dashboard, role
        assert reverse("tournament:locations", kwargs={"slug": public_t.slug}) not in dashboard


def facet_applicants_and_team_contacts_see_no_admin_sidebar(client, public_t):
    user = UserFactory()
    make_applicant(tournament=public_t, user=user, first_name="Ada", last_name="Applicant")
    TeamContact.objects.create(
        team=TeamFactory(league=public_t.leagues.get(abbrev="SO")), email=user.email, kind="member"
    )
    client.force_login(user)
    body = _sidebar(_dash(client, public_t))
    assert ">Dashboard<" in body
    for entry in ADMIN_ENTRIES:
        assert entry not in body, entry


def facet_committee_and_host_see_the_sidebar(client_for, public_t):
    committee = _sidebar(_dash(client_for("soccer.committee"), public_t))
    assert ">Teams<" in committee and ">Fields &amp; rooms<" in committee
    host = _sidebar(_dash(client_for("host"), public_t))
    assert ">Leagues<" in host and ">People<" in host


def facet_sidebar_team_count_includes_every_league(client_for, public_t):
    soccer = public_t.leagues.get(abbrev="SO")
    rescue = LeagueFactory(tournament=public_t, abbrev="RE", league_type="rescue")
    TeamFactory.create_batch(2, league=soccer)
    TeamFactory.create_batch(3, league=rescue)
    response = client_for("host").get(
        reverse("tournament:dashboard", kwargs={"slug": public_t.slug})
    )
    assert response.context["nav_tournament_team_count"] == 5


def facet_requests_are_decided_under_people_with_a_count(client_for, public_t):
    asker = UserFactory()
    make_applicant(tournament=public_t, user=asker, first_name="Mia", last_name="Kowalski")
    host = client_for("host")
    accounts = host.get(reverse("tournament:applications", kwargs={"slug": public_t.slug}))
    body = accounts.content.decode()
    assert "Waiting for approval" in body and "Mia Kowalski" in body
    assert 'title="Waiting for approval (1)"' in body
    referees = host.get(reverse("tournament:referee_list", kwargs={"slug": public_t.slug}))
    assert "Mia Kowalski" not in referees.content.decode()
    assert "awaiting your review" not in _dash(host, public_t)
    req = Person.objects.get()
    decide = reverse("tournament:application_decide", kwargs={"slug": public_t.slug, "pk": req.pk})
    response = host.post(decide, decide_data(req, "decline"))
    assert response.status_code == 302
    assert response.url == reverse(
        "tournament:application_rejection", kwargs={"slug": public_t.slug, "pk": req.pk}
    )
    req.refresh_from_db()
    assert req.status == "declined"
    assert (
        'title="Waiting for approval (1)"'
        not in host.get(
            reverse("tournament:applications", kwargs={"slug": public_t.slug})
        ).content.decode()
    )


def facet_no_request_button_for_someone_with_permissions(client_for, public_t):
    assert "Request to volunteer" not in _dash(client_for("host"), public_t)
    assert "Request to volunteer" in _dash(client_for("viewer"), public_t)


def facet_only_soccer_links_enlist_referees(client_for, public_t, client):
    LeagueFactory(tournament=public_t, abbrev="RE", league_type="rescue")
    LeagueFactory(tournament=public_t, abbrev="OS", league_type="onstage")
    ensure_default_join_links(public_t)
    links = {lab.label: lab for lab in JoinLink.objects.filter(tournament=public_t)}
    assert links["Soccer volunteers"].enlists_referee
    assert not links["Rescue volunteers"].enlists_referee
    assert not links["OnStage volunteers"].enlists_referee
    user = make_caller("viewer", public_t)
    client.force_login(user)
    page = client.get(reverse("core:join_code", kwargs={"code": links["Rescue volunteers"].code}))
    assert page.status_code == 200 and "Leagues you can referee" not in page.content.decode()
    soccer = client.get(reverse("core:join_code", kwargs={"code": links["Soccer volunteers"].code}))
    assert "Leagues you can referee" in soccer.content.decode()
    response = client.post(
        reverse("core:join_code", kwargs={"code": links["Rescue volunteers"].code}),
        {"first_name": "Rex", "last_name": "Rescue", **TICK},
    )
    assert response.status_code == 302
    assert not public_t.referees.filter(person__user=user).exists()


def facet_role_ticks_carry_the_name_each_role_has_here(public_t):
    from core.people.default_roles import role_ticks
    from core.people.service import permission_role

    inspector_role = permission_role(public_t, "soccer.inspector")
    inspector_role.name = "Score desk"
    inspector_role.save(update_fields=["name"])
    labels = {tick.key: tick.label for tick in role_ticks(public_t, None, allowed=frozenset())}
    assert labels["soccer.inspector"] == "Score desk"
    # Not renamed: the stored name, the sport in front (VA-06).
    assert labels["soccer.committee"] == "Soccer committee"
    assert labels["rescue.judge"] == "Rescue judge"
    assert labels["rescue.reviewer"] == "Rescue: Document reviewer"


def facet_kinds_of_league_run_rescue_onstage_soccer(public_t):
    from core import audience as aud

    LeagueFactory(tournament=public_t, abbrev="OS", league_type="onstage")
    LeagueFactory(tournament=public_t, abbrev="RE", league_type="rescue")
    assert list(aud.Directory(public_t).by_discipline) == ["rescue", "onstage", "soccer"]
    assert aud.discipline_name("onstage") == "OnStage"


# --- VA-08: several kinds of league per volunteer (F's change), checked in E1 --------------------


def facet_a_volunteer_can_be_saved_with_several_kinds_of_league_and_a_warning(
    host_client, tournament
):
    from core.people.models import Person

    url = reverse("tournament:person_create", kwargs={"slug": tournament.slug})
    response = host_client.post(
        url,
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "notes": "",
            "disciplines": ["rescue", "soccer", "onstage"],
        },
        follow=True,
    )
    volunteer = Person.objects.get(email="ada@example.org")
    assert volunteer.discipline_list == ["rescue", "soccer", "onstage"]
    assert volunteer.league_type == "rescue"
    texts = [str(m) for m in response.context["messages"]]
    assert any("more than one of Soccer, Rescue and OnStage" in t for t in texts)


def facet_the_grid_save_keeps_every_kind_when_the_primary_kind_is_unchanged(
    host_client, tournament
):
    """F's inline grid posts one kind per row. Unchanged, it must not collapse the list. (A change
    of the primary kind in the grid still replaces the list with that one kind: W3-E6 stores the
    kinds as one list and fixes that save.)"""
    from core.people.models import Person
    from core.tests.factories import PersonFactory

    volunteer = PersonFactory(tournament=tournament, league_type="rescue")
    volunteer.set_disciplines(["rescue", "soccer"])
    volunteer.save(update_fields=["league_type", "disciplines"])
    url = reverse("tournament:people_inline_assign", kwargs={"slug": tournament.slug})
    host_client.post(url, {"row": [volunteer.pk], f"row_type_{volunteer.pk}": "rescue"})
    assert Person.objects.get(pk=volunteer.pk).discipline_list == ["rescue", "soccer"]


# --- VA-03: the request page for someone who already holds a role -----------------------------


def facet_a_host_without_a_person_is_sent_back_from_the_request_page(client_for, public_t):
    client = client_for("host")
    dashboard = reverse("tournament:dashboard", kwargs={"slug": public_t.slug})
    url = reverse("tournament:volunteer_form", kwargs={"slug": public_t.slug})
    got = client.get(url)
    assert got.status_code == 302 and got["Location"] == dashboard
    # The form posts the same way: no application appears.
    assert client.post(url, {"first_name": "A", "last_name": "B"}).status_code == 302
    assert not Person.objects.filter(tournament=public_t, status=Person.Status.APPLIED).exists()


def facet_a_permission_holder_is_an_approved_volunteer_who_may_send_the_form_again(
    client_for, public_t
):
    """A permission holder already is an approved person (Ruling P): the page shows the form to
    change what is stored, and sending it makes no application."""
    client = client_for("soccer.inspector")
    url = reverse("tournament:volunteer_form", kwargs={"slug": public_t.slug})
    got = client.get(url)
    assert got.status_code == 200 and b'name="first_name"' in got.content
    assert not Person.objects.filter(tournament=public_t, status=Person.Status.APPLIED).exists()


def facet_a_caller_without_a_role_still_sees_the_request_form(client_for, public_t):
    got = client_for("viewer").get(
        reverse("tournament:volunteer_form", kwargs={"slug": public_t.slug})
    )
    assert got.status_code == 200


def test_the_sidebar_and_the_request_pages_of_the_dashboard(
    client_for, public_t, client, host_client, tournament, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_below_committee_see_no_admin_sidebar_and_no_fields_link,
        facet_applicants_and_team_contacts_see_no_admin_sidebar,
        facet_committee_and_host_see_the_sidebar,
        facet_sidebar_team_count_includes_every_league,
        facet_requests_are_decided_under_people_with_a_count,
        facet_no_request_button_for_someone_with_permissions,
        facet_only_soccer_links_enlist_referees,
        facet_role_ticks_carry_the_name_each_role_has_here,
        facet_kinds_of_league_run_rescue_onstage_soccer,
        facet_a_volunteer_can_be_saved_with_several_kinds_of_league_and_a_warning,
        facet_the_grid_save_keeps_every_kind_when_the_primary_kind_is_unchanged,
        facet_a_host_without_a_person_is_sent_back_from_the_request_page,
        facet_a_permission_holder_is_an_approved_volunteer_who_may_send_the_form_again,
        facet_a_caller_without_a_role_still_sees_the_request_form,
    )
