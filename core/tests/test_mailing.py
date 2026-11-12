"""Mailing: a composed send, scheduled, held back, and expanded by the outbox pass."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from core.mail_models import Mailing, OutboundEmail
from core.notifications import outbox
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory

pytestmark = pytest.mark.django_db

HOUR = datetime.timedelta(hours=1)


@pytest.fixture(autouse=True)
def _base_url():
    with override_settings(PUBLIC_BASE_URL="https://scoreboard.example.test"):
        yield


@pytest.fixture
def tourney():
    return TournamentFactory()


def scheduled(tournament, *, send_at, recipients=None, **kwargs):
    team = TeamFactory(league=LeagueFactory(tournament=tournament), name="Robo FC")
    recipients = recipients or [
        {"email": "a@example.test", "team_id": team.pk},
        {"email": "b@example.test", "team_id": team.pk},
    ]
    return Mailing.objects.create(
        tournament=tournament,
        subject="Poster for ${team_name}",
        html_body="<p>Hello ${team_name}</p>",
        plain_body="Hello ${team_name}",
        fixed=True,
        fixed_recipients=recipients,
        send_at=send_at,
        status=Mailing.Status.SCHEDULED,
        **kwargs,
    )


def test_a_scheduled_mailing_becomes_one_row_per_recipient_at_send_at(tourney):
    now = timezone.now()
    mailing = scheduled(tourney, send_at=now + HOUR)
    assert outbox.expand_due_mailings(now) == 0  # not yet
    assert not OutboundEmail.objects.exists()
    assert outbox.expand_due_mailings(now + HOUR) == 2
    mailing.refresh_from_db()
    assert mailing.status == Mailing.Status.SENT
    rows = OutboundEmail.objects.filter(mailing=mailing).order_by("to_email")
    assert [r.to_email for r in rows] == ["a@example.test", "b@example.test"]
    assert rows[0].subject == "Poster for Robo FC" and "Hello Robo FC" in rows[0].html_body
    assert {r.status for r in rows} == {"queued"} and rows[0].team.name == "Robo FC"


def test_expanding_twice_is_idempotent(tourney):
    now = timezone.now()
    scheduled(tourney, send_at=now)
    assert outbox.expand_due_mailings(now) == 2
    assert outbox.expand_due_mailings(now) == 0
    assert OutboundEmail.objects.count() == 2


def test_a_row_that_already_exists_is_not_duplicated_after_a_half_finished_expansion(tourney):
    now = timezone.now()
    mailing = scheduled(tourney, send_at=now)
    OutboundEmail.objects.create(
        tournament=tourney,
        mailing=mailing,
        to_email="a@example.test",
        subject="x",
        team=None,
        dedupe_key=f"mailing:{mailing.pk}:{mailing.fixed_recipients[0]['team_id']}:a@example.test",
    )
    outbox.expand_due_mailings(now)
    assert OutboundEmail.objects.filter(to_email="a@example.test").count() == 1


def test_hold_before_send_at_leaves_no_rows_and_a_draft_is_never_expanded(tourney):
    now = timezone.now()
    mailing = scheduled(tourney, send_at=now + HOUR)
    user = UserFactory()
    assert mailing.hold(actor=user) is True
    assert mailing.status == Mailing.Status.DRAFT
    assert outbox.expand_due_mailings(now + 2 * HOUR) == 0
    assert not OutboundEmail.objects.exists()
    assert mailing.hold() is False  # not scheduled any more
    entry = LogEntry.objects.filter(object_pk=str(mailing.pk), action=1).latest("pk")
    assert entry.actor == user and "status" in entry.changes


def test_hold_after_the_expansion_does_nothing(tourney):
    now = timezone.now()
    mailing = scheduled(tourney, send_at=now)
    outbox.expand_due_mailings(now)
    assert mailing.hold() is False
    mailing.refresh_from_db()
    assert mailing.status == Mailing.Status.SENT and OutboundEmail.objects.count() == 2


def test_the_pass_expands_then_sends_the_rows(tourney):
    now = timezone.now()
    scheduled(tourney, send_at=now - HOUR)
    result = outbox.drain(now)
    assert result.sent == 2
    assert sorted(m.to[0] for m in mail.outbox) == ["a@example.test", "b@example.test"]
    assert not OutboundEmail.objects.exclude(status="sent").exists()


def test_expansion_is_audited(tourney):
    now = timezone.now()
    mailing = scheduled(tourney, send_at=now)
    outbox.expand_due_mailings(now)
    entries = LogEntry.objects.filter(object_pk=str(mailing.pk), action=1)
    assert any(e.changes.get("status") == ["scheduled", "sent"] for e in entries)


def test_a_rule_mailing_waits_until_the_evaluator_exists(tourney):
    now = timezone.now()
    mailing = scheduled(tourney, send_at=now, recipient_rule={"audience": {}})
    mailing.fixed = False
    mailing.save()
    try:
        import core.mail_recipients  # noqa: F401
    except ImportError:
        assert outbox.expand_due_mailings(now) == 0
        mailing.refresh_from_db()
        assert mailing.status == Mailing.Status.SCHEDULED


def test_an_archived_tournament_is_not_expanded(tourney):
    now = timezone.now()
    scheduled(tourney, send_at=now)
    tourney.is_archived = True
    tourney.archived_at = now
    tourney.save()
    assert outbox.expand_due_mailings(now) == 0


def test_an_expanded_row_has_the_teams_portal_link_like_compose(tourney):
    """P-N16: ``${portal_url}`` in a rule Mailing was left empty."""
    from urllib.parse import urlparse

    from django.urls import reverse

    from rescue.portal import get_or_create_team_profile, portal_home_path

    now = timezone.now()
    mailing = scheduled(tourney, send_at=now)
    mailing.html_body = '<p><a href="${portal_url}">Hand in</a> for ${team_name}</p>'
    mailing.plain_body = "Hand in at ${portal_url}"
    mailing.save()
    from core.models import TeamContact

    for recipient in mailing.fixed_recipients:
        TeamContact.objects.create(
            team_id=recipient["team_id"], email=recipient["email"], kind="mentor"
        )
    assert outbox.expand_due_mailings(now + HOUR) == 2
    row = OutboundEmail.objects.filter(mailing=mailing).order_by("to_email").first()
    assert "${portal_url}" not in row.html_body
    assert 'href=""' not in row.html_body and "Hand in at \n" not in row.plain_body
    # A click-tracked redirect, which leads to the team's private portal link.
    path = urlparse(row.html_body.split('href="')[1].split('"')[0]).path
    assert path.startswith(reverse("core:mail_click", args=[row.tracking_token, "x"])[:-2])
    [target] = row.click_map.values()
    team = row.team
    assert target.endswith(portal_home_path(team, get_or_create_team_profile(team).access_token))
    assert target.startswith("https://scoreboard.example.test/")


def test_a_mailing_that_never_names_the_portal_link_makes_no_portal_profile(tourney):
    from rescue.models import RescueTeamProfile

    now = timezone.now()
    mailing = scheduled(tourney, send_at=now)
    outbox.expand_due_mailings(now + HOUR)
    row = OutboundEmail.objects.filter(mailing=mailing).first()
    assert row.click_map == {}
    assert not RescueTeamProfile.objects.filter(team=row.team).exists()
