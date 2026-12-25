"""Mail's raw and saved audiences only read accounts currently in this tournament."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.audience import Audience, Directory
from core.mail.models import Mailing, OutboundEmail
from core.mail.recipients import evaluate
from core.notifications.outbox import expand_due_mailings
from core.tests.factories import PersonFactory, TournamentMembershipFactory, UserFactory
from tests.helpers import give_permission, make_caller

pytestmark = pytest.mark.django_db


def test_raw_json_recipient_preview_does_not_reveal_an_unrelated_account(client, tournament):
    client.force_login(make_caller("host", tournament))
    path = reverse("tournament:mail_recipients", kwargs={"slug": tournament.slug})
    for named in (False, True):
        outsider = UserFactory(
            first_name="Private" if named else "", last_name="Person" if named else ""
        )
        response = client.post(path, {"audience": json.dumps({"people": [outsider.pk]})})
        assert response.status_code == 200
        assert response.context["other"] == []
        assert outsider.email not in response.content.decode()
        assert "Private Person" not in response.content.decode()


@pytest.mark.sweep
def test_current_tournament_accounts_remain_valid_named_mail_recipients(tournament):
    for seat in ("membership", "grant", "volunteer"):
        user = UserFactory()
        if seat == "membership":
            TournamentMembershipFactory(tournament=tournament, user=user)
        elif seat == "grant":
            give_permission(user, tournament, "soccer.inspector")
        else:
            PersonFactory(tournament=tournament, user=user)
        result = evaluate({"audience": {"people": [user.pk]}}, tournament=tournament)
        assert result.addresses() == [{"email": user.email, "team_id": None}], seat


@pytest.mark.sweep
def test_live_named_mail_stops_after_the_accounts_last_tournament_role_is_removed(tournament):
    user = UserFactory()
    grant = give_permission(user, tournament, "soccer.inspector")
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
    grant.person.delete()  # removed from the tournament: the person and their roles go
    # Explicit event audience retention remains global policy; mail adds its own current gate.
    assert Audience.from_json(rule["audience"]).reached(Directory(tournament)).users == {user.pk}
    assert expand_due_mailings(mailing.send_at) == []
    assert not OutboundEmail.objects.filter(mailing=mailing).exists()
