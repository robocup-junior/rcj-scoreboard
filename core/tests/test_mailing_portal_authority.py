"""A fixed recipient snapshot is not authority to mint a team's regenerated private token."""

import datetime as dt

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.mail_models import Mailing, OutboundEmail
from core.models import tournament_tz
from core.notifications import outbox
from core.tests.factories import TeamFactory
from rescue.portal import get_or_create_team_profile, portal_home_path
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "state,link,expected",
    [("removed", True, 0), ("current", True, 1), ("recreated", True, 1), ("removed", False, 1)],
)
def test_fixed_mailing_checks_current_contact_before_minting_a_regenerated_link(
    client, tournament, league, settings, state, link, expected
):
    settings.PUBLIC_BASE_URL = "https://mail.example.test"
    team = TeamFactory(league=league)
    email = "mentor@example.test"
    contact = team.contacts.create(email=email, kind="mentor")
    client.force_login(make_caller("host", tournament))
    profile = get_or_create_team_profile(team)
    old_token = profile.access_token
    when = timezone.now() + dt.timedelta(hours=1)
    compose = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
    data = {
        "subject": "Scheduled note",
        "html_body": '<p><a href="${portal_url}">Hand in</a></p>'
        if link
        else "<p>Ordinary fixed note</p>",
        "teams": [team.pk],
        "action": "send_fixed",
        "send_at_fixed": when.astimezone(tournament_tz(tournament)).strftime("%Y-%m-%dT%H:%M"),
    }
    asked = client.post(compose, data)
    assert asked.status_code == 200 and asked.context["recipient_count"] == 1
    data["confirm_recipients"] = "1"
    assert client.post(compose, data).status_code == 302
    mailing = Mailing.objects.get()
    assert mailing.fixed and mailing.fixed_recipients == [{"team_id": team.pk, "email": email}]
    if state in ("removed", "recreated"):
        contact.delete()
    if state == "recreated":
        team.contacts.create(email=email, kind="mentor")
    rotate = reverse(
        "rescue:team_portal_regenerate", kwargs={"slug": tournament.slug, "team_pk": team.pk}
    )
    assert client.post(rotate).status_code == 302
    profile.refresh_from_db()
    assert profile.access_token != old_token
    assert Client().get(portal_home_path(team, old_token)).status_code == 404

    result = outbox.drain(mailing.send_at)

    rows = list(OutboundEmail.objects.filter(mailing=mailing))
    assert result.sent == len(rows) == len(mail.outbox) == expected
    if rows and link:
        assert profile.access_token in str(rows[0].click_map)
    elif rows:
        assert rows[0].click_map == {} and profile.access_token not in rows[0].html_body
