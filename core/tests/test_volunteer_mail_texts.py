"""The volunteer application mails (``core.mail.volunteer_texts``): the saved texts, which text an
acceptance sends, and the mail record."""

import datetime

import pytest
from django.test import Client
from django.urls import reverse

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import (
    Purpose,
    ensure_volunteer_texts,
    queue,
    volunteer_mail,
)
from core.models import Tournament
from core.roles import ROLES, Cap, Sport
from core.roles import Role as RoleDef
from core.tests.factories import (
    MailTemplateFactory,
    UserFactory,
)
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission

VOLUNTEER_PURPOSES = {
    Purpose.APPLICATION_RECEIVED,
    Purpose.ACCEPTED,
    Purpose.REJECTED,
    Purpose.WAITLISTED,
    Purpose.ROLE_ASSIGNED,
    Purpose.PENDING_APPROVALS,
    Purpose.DRAFT_REMINDER,
    Purpose.NEW_COMMENT,
    Purpose.NOTICE_CHANGED,
    Purpose.CVENT_REGISTERED,
    Purpose.ACCOMMODATION_CONFIRMED,
    Purpose.BED_WAITLISTED,
    Purpose.INFO_NEEDED,
    Purpose.WITHDRAWN,
    Purpose.CVENT_INVITED,
    Purpose.REGISTRATION_REMINDER,
    Purpose.ACCOMMODATION_FORM,
    Purpose.ACCOMMODATION_REMINDER,
    Purpose.CHECKIN_TOMORROW,
    Purpose.CHECKIN_MISSING,
}


@pytest.mark.django_db
class TestSavedTexts:
    def test_an_archived_tournament_gets_the_default_without_saving_it(self, tournament):
        with unlogged_writes("the test archives the tournament without its side effects"):
            Tournament.objects.filter(pk=tournament.pk).update(
                is_archived=True, archived_at=datetime.datetime.now(datetime.UTC)
            )
        tournament.refresh_from_db()
        text = ensure_volunteer_texts(tournament)[Purpose.ACCEPTED]
        assert text.pk is None
        assert text.subject
        assert not MailTemplate.objects.filter(
            tournament=tournament, purpose__in=VOLUNTEER_PURPOSES
        ).exists()

    def test_only_organizers_and_volunteer_managers_change_a_volunteer_text(
        self, tournament, host_client, monkeypatch
    ):
        mailer_role = RoleDef(
            "soccer.test_mailer",
            Sport.SOCCER,
            "Mailer",
            "Test only: manages mail templates and nothing else.",
            frozenset({Cap.MAIL_TEMPLATES_MANAGE}),
        )
        monkeypatch.setitem(ROLES, mailer_role.key, mailer_role)
        mailer = UserFactory()
        give_permission(mailer, tournament, mailer_role.key)
        client = Client()
        client.force_login(mailer)
        text = ensure_volunteer_texts(tournament)[Purpose.ACCEPTED]
        own = MailTemplateFactory(
            tournament=tournament, name="Own", subject="Before", owner=Sport.SOCCER
        )

        def edit(who, template):
            url = reverse(
                "tournament:mail_template_edit",
                kwargs={"slug": tournament.slug, "pk": template.pk},
            )
            text = {"subject": "Changed", "html_body": "<p>New</p>"}
            who.post(url, {"name": template.name, "topic": template.topic, **text})
            template.refresh_from_db()
            return template.subject

        assert edit(client, own) == "Changed"  # a committee edits its own
        assert edit(client, text) != "Changed"
        assert edit(host_client, text) == "Changed"


@pytest.mark.django_db
class TestMailRecord:
    def test_a_mail_with_nobody_to_go_to_is_not_queued(self, tournament):
        row = volunteer_mail(tournament, Purpose.ACCEPTED, reader=UserFactory.build(email=""))
        assert queue(row) is False
        assert not OutboundEmail.objects.filter(tournament=tournament).exists()
