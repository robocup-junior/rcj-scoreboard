"""Existing Soccer referees may join another discipline."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import StaffGrant, VolunteerRequest
from core.tests.test_join_link_discipline_boundary import setup_link
from core.volunteers.models import Volunteer
from soccer.models import Referee

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize("auto", [True, False])
def test_existing_referee_can_join_rescue(client, auto):
    tournament, _, host, link, user = setup_link(client, "rescue", auto)
    referee = Referee.objects.create(
        tournament=tournament, user=user, first_name="Ava", last_name="Helper"
    )
    url = reverse("core:join_code", args=[link.code])
    assert client.get(url).status_code == 200
    assert client.post(url, {"first_name": "Ava", "last_name": "Helper"}).status_code == 302
    request = VolunteerRequest.objects.get(tournament=tournament, user=user)
    if not auto:
        client.force_login(host)
        decision = reverse(
            "tournament:volunteer_request_decide",
            kwargs={"slug": tournament.slug, "pk": request.pk},
        )
        assert client.post(decision, {"action": "approve"}).status_code == 302
    assert "rescue" in Volunteer.objects.get(tournament=tournament, user=user).discipline_list
    assert set(
        StaffGrant.objects.filter(tournament=tournament, user=user).values_list("role", flat=True)
    ) == set(link.role_keys)
    assert list(Referee.objects.filter(tournament=tournament, user=user)) == [referee]


def test_existing_referee_still_redirects_from_soccer_link(client):
    tournament, _, _, link, user = setup_link(client, "soccer", True)
    Referee.objects.create(tournament=tournament, user=user, first_name="Ava", last_name="Helper")
    response = client.get(reverse("core:join_code", args=[link.code]))
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:my_matches", kwargs={"slug": tournament.slug}
    )
    assert not VolunteerRequest.objects.filter(tournament=tournament, user=user).exists()


def test_denying_existing_referees_rescue_request_notifies_them(client):
    from django.core import mail

    from core.models import PendingToast

    tournament, _, host, link, user = setup_link(client, "rescue", False)
    referee = Referee.objects.create(
        tournament=tournament, user=user, first_name="Ava", last_name="Helper"
    )
    assert (
        client.post(
            reverse("core:join_code", args=[link.code]),
            {"first_name": "Ava", "last_name": "Helper"},
        ).status_code
        == 302
    )
    request = VolunteerRequest.objects.get(tournament=tournament, user=user)
    assert not request.referee
    client.force_login(host)
    response = client.get(reverse("tournament:staff_roles", kwargs={"slug": tournament.slug}))
    page = response.content
    response = client.post(
        reverse(
            "tournament:volunteer_request_decide",
            kwargs={"slug": tournament.slug, "pk": request.pk},
        ),
        {"action": "deny"},
        follow=True,
    )
    request.refresh_from_db()
    assert request.status == "denied"
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert PendingToast.objects.filter(recipient=user, level="warning").exists()
    assert any(
        message.to == [user.email] and "declined" in message.subject for message in mail.outbox
    )
    assert b"Declined the request" in response.content
    assert b"They were not notified" not in response.content
    assert b"They get an email and can ask again later." in page
    assert b"They stay a referee and are not notified." not in page


@pytest.mark.parametrize("active", [True, False])
def test_denial_email_for_referees_nonref_request_has_usable_retry(client, active):
    from django.core import mail

    tournament, _, host, link, user = setup_link(client, "rescue", False)
    tournament.is_public = True
    tournament.accept_volunteer_requests = True
    tournament.save(update_fields=["is_public", "accept_volunteer_requests"])
    Referee.objects.create(tournament=tournament, user=user, first_name="Ava", last_name="Helper")
    join_url = reverse("core:join_code", args=[link.code])
    assert client.post(join_url, {"first_name": "Ava", "last_name": "Helper"}).status_code == 302
    request = VolunteerRequest.objects.get(tournament=tournament, user=user)
    if not active:
        link.active = False
        link.save(update_fields=["active"])
    client.force_login(host)
    assert (
        client.post(
            reverse(
                "tournament:volunteer_request_decide",
                kwargs={"slug": tournament.slug, "pk": request.pk},
            ),
            {"action": "deny"},
        ).status_code
        == 302
    )
    email = next(message for message in mail.outbox if message.to == [user.email])
    client.force_login(user)
    generic_url = reverse("tournament:volunteer_request", kwargs={"slug": tournament.slug})
    assert client.get(generic_url)["Location"] == reverse(
        "tournament:my_matches", kwargs={"slug": tournament.slug}
    )
    assert f"http://testserver{generic_url}" not in email.body
    assert f"http://testserver{join_url}" not in email.body
    assert "Contact the organizers" in email.body
    if active:
        assert client.get(join_url).status_code == 200
        assert (
            client.post(join_url, {"first_name": "Ava", "last_name": "Helper"}).status_code == 302
        )
        assert tournament.volunteer_requests.filter(user=user, status="pending").exists()
