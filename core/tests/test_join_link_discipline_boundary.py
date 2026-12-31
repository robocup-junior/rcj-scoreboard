"""Join links for other disciplines must not enlist Soccer referees."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.people.join_links import ensure_default_join_links
from core.people.models import Person, in_discipline
from core.people.service import referee_role
from core.tests.join_link_discipline_boundary_helpers import setup_link
from core.tests.volunteer_form_helpers import TICK, with_profile
from soccer.models import Referee
from tests.helpers import decide_data, held_keys, link_keys

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture(autouse=True)
def clear_join_rate_cache():
    cache.clear()
    yield
    cache.clear()


def _approve(client, tournament, host, request):
    """The host accepts, giving the link's roles and, to who offered, the referee role."""
    roles = [role.pk for role in request.join_link.roles.all()]
    if request.offers_to_referee:
        roles.append(referee_role(tournament).pk)
    client.force_login(host)
    response = client.post(
        reverse(
            "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": request.pk}
        ),
        decide_data(
            request,
            "approve",
            roles_shown="1",
            roles=roles,
            group_shown="1",
            group=tournament.leagues.get().pk,
        ),
    )
    assert response.status_code == 302


def _follow_the_rendered_form(client, discipline, auto_approve, *, check_form=False):
    """Join through a link of ``discipline`` as its rendered form asks, then (if it waits) have the
    host approve; the discipline is preserved and only a Soccer joiner enlists as a referee."""
    tournament, league, host, link, user = setup_link(client, discipline, auto_approve)
    url = reverse("core:join_code", args=[link.code])
    if check_form:
        with_profile(user)
        response = client.get(url)
        assert response.status_code == 200
        fields = response.context["form"].fields
        # The form only asks Soccer helpers for referee leagues.
        assert ("leagues" in fields) == (discipline == "soccer")
        assert ("wanted_leagues" in fields) == (discipline == "soccer")
        if discipline != "soccer":
            assert b"join as referee" not in response.content
            assert b"You are added to the referee list" not in response.content
    response = client.post(
        url, {"first_name": "Ava", "last_name": "Helper", **TICK, "wanted_leagues": [league.pk]}
    )
    assert response.status_code == 302
    request = Person.objects.get(tournament=tournament, user=user)
    if not link.approves_at_once:
        assert request.status == Person.Status.APPLIED
        assert not Referee.objects.filter(tournament=tournament, person__user=user).exists()
        _approve(client, tournament, host, request)
        client.force_login(user)
    else:
        # The default link has no referee role: a soccer joiner is a volunteer now (Ruling AT).
        destination = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    # A soccer joiner offers to referee. An approver gives the referee role on top of the
    # link's; an auto-approve link without it leaves the offer waiting (Ruling AT).
    made_referee = discipline == "soccer" and not link.approves_at_once
    # The referee role grants no permission set: only the link's own keys are held.
    assert held_keys(tournament, user) == set(link_keys(link))
    assert Referee.objects.filter(tournament=tournament, person__user=user).exists() == made_referee
    request.refresh_from_db()
    assert request.offers_to_referee == (discipline == "soccer")
    if discipline != "soccer":
        assert request.preferred_roles == []
        if not link.approves_at_once:
            assert discipline in request.discipline_list
            assert in_discipline(Person.objects.filter(pk=request.pk), discipline).exists()
    if made_referee:
        referee = Referee.objects.get(tournament=tournament, person__user=user)
        assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [league.pk]
        assert referee.league_eligibilities.get().wants
    if link.approves_at_once:
        assert response["Location"] == destination
        assert client.get(destination).status_code == 200


def test_a_rescue_link_does_not_enlist_referees(client):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    # The approval path of a non-soccer link is kept by the onstage test below.
    _follow_the_rendered_form(client, "rescue", True, check_form=True)
    # Already a volunteer: nothing waits; the link's sport applies, its roles do not.
    tournament, _, _host, link, user = setup_link(client, "rescue", False)
    Person.objects.create(
        tournament=tournament,
        user=user,
        first_name="Ava",
        last_name="Helper",
        email=user.email,
        league_type="soccer",
    )
    response = client.post(
        reverse("core:join_code", args=[link.code]),
        {"first_name": "Ava", "last_name": "Helper", **TICK},
    )
    assert response.status_code == 302
    request = Person.objects.get(tournament=tournament, user=user)
    assert response["Location"] == reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert request.status == Person.Status.APPROVED and request.join_link == link
    assert not held_keys(tournament, user)
    assert "already a volunteer" in client.get(response["Location"]).content.decode()
    assert {"soccer", "rescue"} <= set(request.discipline_list)
    assert not Referee.objects.filter(tournament=tournament, person__user=user).exists()


def test_a_soccer_link_asks_for_referee_leagues_and_makes_a_referee_only_when_approved(client):
    _follow_the_rendered_form(client, "soccer", True, check_form=True)
    _follow_the_rendered_form(client, "soccer", False)


def test_a_renamed_seeded_onstage_link_remains_onstage(client):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    tournament, _, host, link, user = setup_link(client, "onstage", False)
    link.label = "Other link"
    link.save(update_fields=["label"])
    [link] = ensure_default_join_links(tournament, host)
    client.force_login(host)
    url = reverse("tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk})
    assert client.post(url, {"action": "save", "label": "Stage helpers"}).status_code == 302
    link.refresh_from_db()
    assert not link.enlists_referee
    client.force_login(user)
    response = client.post(
        reverse("core:join_code", args=[link.code]),
        {"first_name": "Ava", "last_name": "Helper", **TICK},
    )
    assert response.status_code == 302
    request = Person.objects.get(tournament=tournament, user=user)
    assert not request.offers_to_referee
    _approve(client, tournament, host, request)
    volunteer = Person.objects.get(tournament=tournament, user=user)
    assert "onstage" in volunteer.discipline_list
    assert in_discipline(Person.objects.filter(pk=volunteer.pk), "onstage").exists()
