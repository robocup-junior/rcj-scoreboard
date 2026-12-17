"""Post-event prompts use the notifier, including its dry run and queue checks."""

from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse

from core.models import OutboundEmail
from core.notifications.archive_prompt import plan_archive_prompts
from core.notifications.passes import run_pass
from core.tests.factories import TournamentMembershipFactory


@pytest.fixture
def due(tournament, settings):
    settings.PUBLIC_BASE_URL = "https://event.example.test"
    settings.MAIL_TEST_MODE = False
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    tournament.timezone = "Asia/Tokyo"
    tournament.save()
    return datetime.combine(
        tournament.end_date + timedelta(days=30), datetime.min.time(), UTC
    ) - timedelta(hours=9)


def test_one_prompt_per_active_host_on_local_day_30(due, tournament, host, mailoutbox):
    other = TournamentMembershipFactory(tournament=tournament)
    TournamentMembershipFactory(tournament=tournament, user__is_active=False)
    assert run_pass(due - timedelta(minutes=1)).drain.sent == 0
    assert run_pass(due, dry_run=True).drain.would_send_new == 2
    assert not OutboundEmail.objects.exists()
    assert run_pass(due).drain.sent == 2
    assert run_pass(due + timedelta(minutes=1)).drain.sent == 0
    assert sorted(m.to[0] for m in mailoutbox) == sorted([host.email, other.user.email])
    archive = reverse("tournament:archive", args=[tournament.slug])
    assert (
        "https://event.example.test" + archive in OutboundEmail.objects.first().click_map.values()
    )
    tournament.refresh_from_db()
    assert not tournament.is_archived


@pytest.mark.parametrize("drain_before_new_date", [True, False])
def test_postponing_replaces_an_unsent_prompt_only_once(
    due, tournament, host, mailoutbox, drain_before_new_date
):
    plan_archive_prompts(due)
    tournament.end_date += timedelta(days=1)
    tournament.save()
    if drain_before_new_date:
        assert run_pass(due).drain.dropped == 1
    assert run_pass(due + timedelta(days=1)).drain.sent == 1
    tournament.end_date += timedelta(days=1)
    tournament.save()
    assert run_pass(due + timedelta(days=2)).drain.sent == 0
    assert [message.to for message in mailoutbox] == [[host.email]]


def test_prompt_rechecks_host_membership_before_sending(due, tournament, host, mailoutbox):
    plan_archive_prompts(due)
    tournament.memberships.get(user=host).delete()
    assert run_pass(due).drain.dropped == 1
    assert not mailoutbox
