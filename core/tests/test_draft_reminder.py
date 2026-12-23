"""Unsent volunteer application drafts (``core.people.drafts``): saving one from the form, and
who is reminded of one, when."""

import datetime

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose
from core.models.hours import tournament_tz
from core.people.approval_models import ApplicationDraft
from core.people.drafts import draft_for, remind_drafts, remind_due_drafts, save_draft
from core.people.models import Person
from core.tests.factories import RoleFactory, UserFactory, make_applicant
from core.tests.volunteer_form_helpers import TICK, wishes
from tests.audit_guard import unlogged_writes
from tests.helpers import make_caller


def _draft(tournament, now, *, idle_days):
    """A draft of a new account, last touched ``idle_days`` before ``now``."""
    user = UserFactory()
    save_draft(tournament, user, {"first_name": "Grace"})
    with unlogged_writes("the test backdates the draft"):
        ApplicationDraft.objects.filter(tournament=tournament, user=user).update(
            updated_at=now - datetime.timedelta(days=idle_days)
        )
    return draft_for(tournament, user)


def _reminded(tournament):
    rows = OutboundEmail.objects.filter(tournament=tournament).order_by("id")
    return [row.to_email for row in rows if Purpose.DRAFT_REMINDER in row.types]


def _client(user):
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_a_draft_is_kept_filled_in_again_replaced_and_deleted_when_the_application_is_sent(
    public_tournament, tournament
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    user = UserFactory()
    client = _client(user)
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    url = reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})
    client.post(url, {"save_draft": "1", "first_name": "Grace", "application_note": "Fridays"})
    assert draft_for(public_tournament, user).data["first_name"] == "Grace"
    assert not Person.objects.filter(tournament=public_tournament, user=user).exists()
    page = client.get(url).content.decode()
    assert 'value="Grace"' in page
    assert "Fridays" in page
    assert not mail.outbox  # a draft tells nobody
    # Saving again replaces the draft.
    save_draft(tournament, user, {"first_name": "Grace"})
    save_draft(tournament, user, {"first_name": "Ada"})
    assert draft_for(tournament, user).data == {"first_name": "Ada"}
    assert ApplicationDraft.objects.filter(tournament=tournament, user=user).count() == 1

    client.post(url, {"first_name": "Grace", "last_name": "Hopper", **TICK, **wishes(runner)})
    person = Person.objects.get(tournament=public_tournament, user=user)
    assert person.status == Person.Status.APPLIED
    assert draft_for(public_tournament, user) is None
    # The "application received" text goes to the applicant with the submission itself.
    [received] = OutboundEmail.objects.filter(tournament=public_tournament)
    assert Purpose.APPLICATION_RECEIVED in received.types
    assert [m.to for m in mail.outbox] == [[user.email]]
    # Someone who already applied saves no draft.
    _client(person.user).post(url, {"save_draft": "1", "first_name": "Changed"})
    assert draft_for(public_tournament, person.user) is None
    person.refresh_from_db()
    assert person.first_name != "Changed"


@pytest.mark.django_db
def test_a_draft_is_reminded_after_the_set_days_and_never_when_closed_or_applied(tournament, host):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    now = timezone.now()

    def forget_drafts():
        with unlogged_writes("the test starts the next case from no drafts"):
            ApplicationDraft.objects.filter(tournament=tournament).delete()

    # No reminder days means no timed reminder.
    assert tournament.draft_reminder_days is None
    _draft(tournament, now, idle_days=30)
    assert remind_due_drafts(tournament, now) == 0
    assert _reminded(tournament) == []
    forget_drafts()
    # A draft is reminded after the set days and not again within them.
    tournament.draft_reminder_days = 3
    tournament.save(update_fields=["draft_reminder_days"])
    old = _draft(tournament, now, idle_days=4)
    fresh = _draft(tournament, now, idle_days=0)
    assert remind_due_drafts(tournament, now) == 1
    assert _reminded(tournament) == [old.user.email]
    old.refresh_from_db()
    assert old.last_reminded_at == now
    assert remind_due_drafts(tournament, now + datetime.timedelta(hours=1)) == 0
    assert remind_due_drafts(tournament, now + datetime.timedelta(days=2)) == 0
    # Four days on, the first is due again and the second for the first time.
    assert remind_due_drafts(tournament, now + datetime.timedelta(days=4)) == 2
    assert sorted(_reminded(tournament)) == sorted([old.user.email] * 2 + [fresh.user.email])
    forget_drafts()
    sent = len(_reminded(tournament))
    # No draft is reminded once the applications closed; the closing day itself still counts.
    today = timezone.localdate(now, timezone=tournament_tz(tournament))
    tournament.volunteer_applications_close_on = today - datetime.timedelta(days=1)
    tournament.save(update_fields=["volunteer_applications_close_on"])
    _draft(tournament, now, idle_days=10)
    assert remind_due_drafts(tournament, now) == 0
    assert remind_drafts(tournament, by=host) == 0
    assert len(_reminded(tournament)) == sent
    tournament.volunteer_applications_close_on = today
    tournament.save(update_fields=["volunteer_applications_close_on"])
    assert remind_due_drafts(tournament, now) == 1
    forget_drafts()
    sent = len(_reminded(tournament))
    # Someone who has applied since is left alone.
    tournament.volunteer_applications_close_on = None
    tournament.save(update_fields=["volunteer_applications_close_on"])
    draft = _draft(tournament, now, idle_days=10)
    make_applicant(tournament=tournament, user=draft.user)
    assert remind_due_drafts(tournament, now) == 0
    assert remind_drafts(tournament, by=host) == 0
    assert len(_reminded(tournament)) == sent


@pytest.mark.django_db
def test_the_reminder_button(tournament, host, host_client):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    url = reverse("tournament:applications_remind_drafts", kwargs={"slug": tournament.slug})
    now = timezone.now()
    # It reminds every draft at once, but once a day.
    drafts = [_draft(tournament, now, idle_days=0), _draft(tournament, now, idle_days=9)]
    host_client.post(url)
    host_client.post(url)
    assert sorted(_reminded(tournament)) == sorted(draft.user.email for draft in drafts)
    for draft in drafts:
        draft.refresh_from_db()
        assert draft.last_reminded_at is not None
    # One draft is reminded alone and the draft keeps who asked.
    one, other = _draft(tournament, now, idle_days=5), _draft(tournament, now, idle_days=5)
    saved = one.updated_at
    response = host_client.post(url, {"draft": one.pk})
    assert response["Location"] == reverse(
        "tournament:applications_drafts", kwargs={"slug": tournament.slug}
    )
    assert _reminded(tournament)[-1] == one.user.email and len(_reminded(tournament)) == 3
    one.refresh_from_db()
    other.refresh_from_db()
    assert (one.last_reminded_by, other.last_reminded_at) == (host, None)
    assert one.last_reminded_at is not None
    assert one.updated_at == saved  # "last saved" stays the volunteer's own
    # A draft named by no number is refused ("²" is a digit to str.isdigit(), not to int()).
    for bad in ("x", "²"):
        assert host_client.post(url, {"draft": bad}).status_code == 400
    assert len(_reminded(tournament)) == 3
    # A volunteer manager of one league may press it.
    committee = _client(make_caller("soccer.committee", tournament))
    committee.post(url)
    assert _reminded(tournament)[-1] == other.user.email and len(_reminded(tournament)) == 4
