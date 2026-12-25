"""Scheduled mailing keys fit the database without merging distinct recipients."""

import pytest
from django.core.validators import validate_email
from django.utils import timezone

from core.mail.models import Mailing, OutboundEmail
from core.notifications import outbox
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def test_long_valid_mailing_address_keeps_per_team_idempotence():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    teams = [TeamFactory(league=league), TeamFactory(league=league)]
    address = "a" * 64 + "@" + ".".join(["b" * 63, "c" * 63, "d" * 53, "com"])
    assert len(address) == 250
    validate_email(address)
    now = timezone.now()
    mailing = Mailing.objects.create(
        tournament=tournament,
        subject="Schedule information",
        html_body="<p>Schedule information</p>",
        fixed=True,
        fixed_recipients=[{"email": address, "team_id": team.pk} for team in teams]
        + [
            {"email": address.upper(), "team_id": teams[0].pk},
            {"email": "short@example.test", "team_id": teams[0].pk},
        ],
        send_at=now,
        status=Mailing.Status.SCHEDULED,
    )

    assert outbox.expand_due_mailings(now) == []
    assert OutboundEmail.objects.count() == 3

    rows = list(OutboundEmail.objects.filter(mailing=mailing))
    assert len(rows) == 3
    assert {row.team_id for row in rows if row.to_email == address} == {t.pk for t in teams}
    keys = {row.dedupe_key for row in rows}
    assert len(keys) == 3 and all(len(key) <= 255 for key in keys)
    assert f"mailing:{mailing.pk}:{teams[0].pk}:short@example.test" in keys
    # Re-entering expansion after a partial retry must find exactly the same keys.
    Mailing.objects.filter(pk=mailing.pk).update(
        status=Mailing.Status.SCHEDULED, updated_at=timezone.now()
    )
    assert outbox.expand_due_mailings(now) == []
    assert (
        set(OutboundEmail.objects.filter(mailing=mailing).values_list("dedupe_key", flat=True))
        == keys
    )
    assert outbox.expand_due_mailings(now) == []
    assert OutboundEmail.objects.filter(mailing=mailing).count() == 3
