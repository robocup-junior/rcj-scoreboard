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
class TestSavingADraft:
    def test_a_half_filled_form_is_kept_and_filled_in_again(self, public_tournament):
        user = UserFactory()
        client = _client(user)
        url = reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})
        client.post(url, {"save_draft": "1", "first_name": "Grace", "application_note": "Fridays"})
        assert draft_for(public_tournament, user).data["first_name"] == "Grace"
        assert not Person.objects.filter(tournament=public_tournament, user=user).exists()

        page = client.get(url).content.decode()
        assert 'value="Grace"' in page
        assert "Fridays" in page

    def test_sending_the_application_deletes_the_draft_and_says_it_arrived(self, public_tournament):
        user = UserFactory()
        client = _client(user)
        runner = RoleFactory(tournament=public_tournament, name="Runner")
        url = reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})
        client.post(url, {"save_draft": "1", "first_name": "Grace"})
        assert draft_for(public_tournament, user) is not None
        assert not mail.outbox  # a draft tells nobody

        client.post(
            url,
            {
                "first_name": "Grace",
                "last_name": "Hopper",
                **TICK,
                **wishes(runner),
            },
        )
        person = Person.objects.get(tournament=public_tournament, user=user)
        assert person.status == Person.Status.APPLIED
        assert draft_for(public_tournament, user) is None
        # The "application received" text goes to the applicant with the submission itself.
        [received] = OutboundEmail.objects.filter(tournament=public_tournament)
        assert Purpose.APPLICATION_RECEIVED in received.types
        assert [m.to for m in mail.outbox] == [[user.email]]

    def test_saving_again_replaces_the_draft(self, tournament):
        user = UserFactory()
        save_draft(tournament, user, {"first_name": "Grace"})
        save_draft(tournament, user, {"first_name": "Ada"})
        assert draft_for(tournament, user).data == {"first_name": "Ada"}
        assert ApplicationDraft.objects.filter(tournament=tournament, user=user).count() == 1

    def test_someone_who_already_applied_saves_no_draft(self, public_tournament):
        person = make_applicant(tournament=public_tournament)
        url = reverse("tournament:volunteer_form", kwargs={"slug": public_tournament.slug})
        _client(person.user).post(url, {"save_draft": "1", "first_name": "Changed"})
        assert draft_for(public_tournament, person.user) is None
        person.refresh_from_db()
        assert person.first_name != "Changed"


@pytest.mark.django_db
class TestTimedReminder:
    def test_a_draft_is_reminded_after_the_set_days_and_not_again_within_them(self, tournament):
        tournament.draft_reminder_days = 3
        tournament.save(update_fields=["draft_reminder_days"])
        now = timezone.now()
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
        assert sorted(_reminded(tournament)) == sorted(
            [old.user.email, old.user.email, fresh.user.email]
        )

    def test_no_reminder_days_means_no_timed_reminder(self, tournament):
        assert tournament.draft_reminder_days is None
        now = timezone.now()
        _draft(tournament, now, idle_days=30)
        assert remind_due_drafts(tournament, now) == 0
        assert _reminded(tournament) == []

    def test_no_draft_is_reminded_once_the_applications_closed(self, tournament, host):
        now = timezone.now()
        today = timezone.localdate(now, timezone=tournament_tz(tournament))
        tournament.draft_reminder_days = 3
        tournament.volunteer_applications_close_on = today - datetime.timedelta(days=1)
        tournament.save(update_fields=["draft_reminder_days", "volunteer_applications_close_on"])
        _draft(tournament, now, idle_days=10)
        assert remind_due_drafts(tournament, now) == 0
        assert remind_drafts(tournament, by=host) == 0
        assert _reminded(tournament) == []

        # The closing day itself still counts as open.
        tournament.volunteer_applications_close_on = today
        tournament.save(update_fields=["volunteer_applications_close_on"])
        assert remind_due_drafts(tournament, now) == 1

    def test_someone_who_has_applied_since_is_left_alone(self, tournament, host):
        tournament.draft_reminder_days = 3
        tournament.save(update_fields=["draft_reminder_days"])
        now = timezone.now()
        draft = _draft(tournament, now, idle_days=10)
        make_applicant(tournament=tournament, user=draft.user)
        assert remind_due_drafts(tournament, now) == 0
        assert remind_drafts(tournament, by=host) == 0
        assert _reminded(tournament) == []


@pytest.mark.django_db
class TestReminderButton:
    def _url(self, tournament):
        return reverse("tournament:applications_remind_drafts", kwargs={"slug": tournament.slug})

    def test_it_reminds_every_draft_at_once_but_once_a_day(self, tournament, host_client):
        now = timezone.now()
        drafts = [_draft(tournament, now, idle_days=0), _draft(tournament, now, idle_days=9)]
        host_client.post(self._url(tournament))
        host_client.post(self._url(tournament))
        assert sorted(_reminded(tournament)) == sorted(draft.user.email for draft in drafts)
        for draft in drafts:
            draft.refresh_from_db()
            assert draft.last_reminded_at is not None

    def test_one_draft_is_reminded_alone_and_the_draft_keeps_who_asked(
        self, tournament, host, host_client
    ):
        now = timezone.now()
        one, other = _draft(tournament, now, idle_days=5), _draft(tournament, now, idle_days=5)
        saved = one.updated_at
        response = host_client.post(self._url(tournament), {"draft": one.pk})
        assert response["Location"] == reverse(
            "tournament:applications_drafts", kwargs={"slug": tournament.slug}
        )
        assert _reminded(tournament) == [one.user.email]
        one.refresh_from_db()
        other.refresh_from_db()
        assert (one.last_reminded_by, other.last_reminded_at) == (host, None)
        assert one.last_reminded_at is not None
        assert one.updated_at == saved  # "last saved" stays the volunteer's own

    @pytest.mark.parametrize("draft", ["x", "²"])  # "²" is a digit to str.isdigit(), not to int()
    def test_a_draft_named_by_no_number_is_refused(self, tournament, host_client, draft):
        _draft(tournament, timezone.now(), idle_days=0)
        assert host_client.post(self._url(tournament), {"draft": draft}).status_code == 400
        assert _reminded(tournament) == []

    def test_a_volunteer_manager_of_one_league_may_press_it(self, tournament):
        draft = _draft(tournament, timezone.now(), idle_days=0)
        committee = _client(make_caller("soccer.committee", tournament))
        committee.post(self._url(tournament))
        assert _reminded(tournament) == [draft.user.email]
