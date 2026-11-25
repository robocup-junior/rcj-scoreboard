"""Mail's raw and saved audiences only read accounts currently in this tournament."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core import audience
from core.mail.models import Mailing, OutboundEmail
from core.mail.recipients import evaluate
from core.models import StaffGrant
from core.notifications.outbox import expand_due_mailings
from core.tests.factories import TournamentMembershipFactory, UserFactory, VolunteerFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("named", [False, True])
def test_raw_json_recipient_preview_does_not_reveal_an_unrelated_account(client, tournament, named):
    outsider = UserFactory(
        first_name="Private" if named else "", last_name="Person" if named else ""
    )
    client.force_login(make_caller("host", tournament))
    path = reverse("tournament:mail_recipients", kwargs={"slug": tournament.slug})
    response = client.post(path, {"audience": json.dumps({"people": [outsider.pk]})})
    assert response.status_code == 200
    assert response.context["other"] == []
    assert outsider.email not in response.content.decode()
    assert "Private Person" not in response.content.decode()


@pytest.mark.parametrize("seat", ["membership", "grant", "volunteer"])
def test_current_tournament_accounts_remain_valid_named_mail_recipients(tournament, seat):
    user = UserFactory()
    if seat == "membership":
        TournamentMembershipFactory(tournament=tournament, user=user)
    elif seat == "grant":
        StaffGrant.objects.create(tournament=tournament, user=user, role="soccer.scorekeeper")
    else:
        VolunteerFactory(tournament=tournament, user=user)
    result = evaluate({"audience": {"people": [user.pk]}}, tournament=tournament)
    assert result.addresses() == [{"email": user.email, "team_id": None}]


def test_live_named_mail_stops_after_the_accounts_last_tournament_role_is_removed(tournament):
    user = UserFactory()
    grant = StaffGrant.objects.create(tournament=tournament, user=user, role="soccer.scorekeeper")
    rule = {"audience": {"people": [user.pk]}}
    assert evaluate(rule, tournament=tournament).addresses() == [
        {"email": user.email, "team_id": None}
    ]
    mailing = Mailing.objects.create(
        tournament=tournament,
        subject="Live note",
        html_body="Hello",
        recipient_rule=rule,
        fixed=False,
        send_at=timezone.now(),
        status="scheduled",
    )
    grant.delete()
    # Explicit event audience retention remains global policy; mail adds its own current gate.
    assert audience.resolve(tournament, rule["audience"]).users == {user.pk}
    assert expand_due_mailings(mailing.send_at) == 0
    assert not OutboundEmail.objects.filter(mailing=mailing).exists()
