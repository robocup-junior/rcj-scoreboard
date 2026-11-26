"""Join links for other disciplines must not enlist Soccer referees."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import JoinLink
from core.people.join_links import discipline_label, discipline_roles
from core.people.models import Person
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Referee
from tests.helpers import held_keys, link_keys

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clear_join_rate_cache():
    cache.clear()
    yield
    cache.clear()


def setup_link(client, discipline, auto_approve):
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type=discipline)
    host = TournamentMembershipFactory(tournament=tournament).user
    link = JoinLink.create_for(
        tournament,
        created_by=host,
        label=discipline_label(discipline),
        roles=discipline_roles(tournament, discipline),
        auto_approve=auto_approve,
    )
    user = UserFactory(first_name="Ava", last_name="Helper")
    client.force_login(user)
    return tournament, league, host, link, user


@pytest.mark.parametrize("discipline", ["rescue", "onstage", "soccer"])
def test_link_form_only_asks_soccer_helpers_for_referee_leagues(client, discipline):
    _, _, _, link, _ = setup_link(client, discipline, True)
    response = client.get(reverse("core:join_code", args=[link.code]))
    assert response.status_code == 200
    fields = response.context["form"].fields
    assert ("leagues" in fields) == (discipline == "soccer")
    assert ("wanted_leagues" in fields) == (discipline == "soccer")
    if discipline != "soccer":
        assert b"join as referee" not in response.content
        assert b"You are added to the referee list" not in response.content


@pytest.mark.parametrize("discipline", ["rescue", "onstage"])
def test_non_soccer_helper_can_submit_their_name_without_referee_selection(client, discipline):
    tournament, _, _, link, user = setup_link(client, discipline, True)
    response = client.post(
        reverse("core:join_code", args=[link.code]),
        {"first_name": "Ava", "last_name": "Helper"},
    )
    assert response.status_code == 302
    assert Person.objects.filter(tournament=tournament, user=user).exists()
    assert not Referee.objects.filter(tournament=tournament, person__user=user).exists()


@pytest.mark.parametrize(
    ("discipline", "auto_approve"),
    [("rescue", True), ("rescue", False), ("onstage", True), ("soccer", True), ("soccer", False)],
)
def test_following_rendered_join_form_preserves_discipline_through_approval(
    client, discipline, auto_approve
):
    tournament, league, host, link, user = setup_link(client, discipline, auto_approve)
    url = reverse("core:join_code", args=[link.code])
    assert client.get(url).status_code == 200
    response = client.post(
        url, {"first_name": "Ava", "last_name": "Helper", "wanted_leagues": [league.pk]}
    )
    assert response.status_code == 302
    request = Person.objects.get(tournament=tournament, user=user)
    if not link.approves_at_once:
        assert request.status == Person.Status.APPLIED
        assert not Referee.objects.filter(tournament=tournament, person__user=user).exists()
        client.force_login(host)
        response = client.post(
            reverse(
                "tournament:application_decide",
                kwargs={"slug": tournament.slug, "pk": request.pk},
            ),
            {"decision": "approve"},
        )
        assert response.status_code == 302
        client.force_login(user)
    else:
        # The default link has no referee role: a soccer joiner is a volunteer now (Ruling AT).
        destination = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert Person.objects.filter(tournament=tournament, user=user).exists()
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
    if made_referee:
        referee = Referee.objects.get(tournament=tournament, person__user=user)
        assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [league.pk]
        assert referee.league_eligibilities.get().wants
    if link.approves_at_once:
        assert response["Location"] == destination
        assert client.get(destination).status_code == 200


@pytest.mark.parametrize(
    "discipline,auto", [("rescue", True), ("rescue", False), ("onstage", False)]
)
@pytest.mark.parametrize("existing", [False, True])
def test_non_soccer_join_records_discipline_through_approval(client, discipline, auto, existing):
    from core.people.models import in_discipline

    tournament, _, host, link, user = setup_link(client, discipline, auto)
    if existing:
        volunteer = Person.objects.create(
            tournament=tournament,
            user=user,
            first_name="Ava",
            last_name="Helper",
            email=user.email,
            league_type="soccer",
        )
    response = client.post(
        reverse("core:join_code", args=[link.code]), {"first_name": "Ava", "last_name": "Helper"}
    )
    assert response.status_code == 302
    request = Person.objects.get(tournament=tournament, user=user)
    if existing and not link.approves_at_once:
        # Already a volunteer: nothing waits; the link's sport applies, its roles do not.
        assert response["Location"] == reverse(
            "tournament:dashboard", kwargs={"slug": tournament.slug}
        )
        assert request.status == Person.Status.APPROVED and request.join_link == link
        assert not held_keys(tournament, user)
        assert "already a volunteer" in client.get(response["Location"]).content.decode()
    elif not link.approves_at_once:
        client.force_login(host)
        assert (
            client.post(
                reverse(
                    "tournament:application_decide",
                    kwargs={"slug": tournament.slug, "pk": request.pk},
                ),
                {"decision": "approve"},
            ).status_code
            == 302
        )
    volunteer = Person.objects.get(tournament=tournament, user=user)
    assert discipline in volunteer.discipline_list
    assert in_discipline(Person.objects.filter(pk=volunteer.pk), discipline).exists()
    if existing:
        assert "soccer" in volunteer.discipline_list


def test_renamed_seeded_onstage_link_remains_onstage(client):
    tournament, _, host, link, user = setup_link(client, "onstage", False)
    from core.people.join_links import ensure_default_join_links

    link.label = "Other link"
    link.save(update_fields=["label"])
    [link] = ensure_default_join_links(tournament, host)
    client.force_login(host)
    url = reverse("tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk})
    assert client.post(url, {"action": "save", "label": "Stage helpers"}).status_code == 302
    link.refresh_from_db()
    assert not link.enlists_referee
    client.force_login(user)
    assert (
        client.post(
            reverse("core:join_code", args=[link.code]),
            {"first_name": "Ava", "last_name": "Helper"},
        ).status_code
        == 302
    )
    assert not Person.objects.get(tournament=tournament, user=user).offers_to_referee
    request = Person.objects.get(tournament=tournament, user=user)
    client.force_login(host)
    assert (
        client.post(
            reverse(
                "tournament:application_decide",
                kwargs={"slug": tournament.slug, "pk": request.pk},
            ),
            {"decision": "approve"},
        ).status_code
        == 302
    )
    volunteer = Person.objects.get(tournament=tournament, user=user)
    assert "onstage" in volunteer.discipline_list
