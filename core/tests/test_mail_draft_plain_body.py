"""Opening and sending a saved draft preserves an independent plain-text body."""

import pytest
from django.core import mail
from django.urls import reverse

from core.mail.models import Mailing, OutboundEmail
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("plain", ["Hello ${team_name}. Bring the signed form.", ""])
def test_reopened_draft_send_preserves_custom_plain_text_and_blank_fallback(client, plain):
    tournament = TournamentFactory()
    team = TeamFactory(league=LeagueFactory(tournament=tournament), name="Example Team")
    team.contacts.create(email="mentor@example.test", kind="mentor")
    host = make_caller("host", tournament)
    client.force_login(host)
    draft = Mailing.objects.create(
        tournament=tournament,
        subject="Hello ${team_name}",
        html_body="<p>Hello ${team_name}</p>",
        plain_body=plain,
        fixed=True,
        fixed_recipients=[{"email": "mentor@example.test", "team_id": team.pk}],
        status="draft",
        created_by=host,
    )
    url = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
    opened = client.get(url, {"draft": draft.pk})
    assert opened.status_code == 200
    form = opened.context["form"]
    assert form["subject"].value() == draft.subject
    assert form["html_body"].value() == draft.html_body
    assert list(form["teams"].value()) == [team.pk]
    # Submit exactly what the reopened editor displays, without restoring the fixture by hand.
    submitted = client.post(
        url,
        {
            "teams": form["teams"].value(),
            "subject": form["subject"].value(),
            "html_body": form["html_body"].value(),
            "plain_body": form["plain_body"].value() or "",
        },
    )
    assert submitted.status_code == 302
    delivery = OutboundEmail.objects.get(tournament=tournament)
    assert delivery.status == "sent" and delivery.to_email == "mentor@example.test"
    assert "<p>Hello Example Team</p>" in delivery.html_body
    assert len(mail.outbox) == 1
    expected = "Hello Example Team. Bring the signed form." if plain else "Hello Example Team"
    assert delivery.plain_body == expected
    assert mail.outbox[0].body == expected
    assert (form["plain_body"].value() or "") == plain
    sent_mailing = Mailing.objects.exclude(pk=draft.pk).get(tournament=tournament)
    assert sent_mailing.plain_body == (plain or "Hello ${team_name}")
