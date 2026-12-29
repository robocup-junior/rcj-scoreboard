"""The volunteer application mails (``core.mail.volunteer_texts``): the saved texts, which text an
acceptance sends, and the mail record."""

import datetime

import pytest
from django.test import Client
from django.urls import reverse

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import (
    Purpose,
    acceptance_mails,
    ensure_volunteer_texts,
    queue,
    volunteer_mail,
)
from core.models import Tournament
from core.roles import ROLES, Cap, Sport
from core.roles import Role as RoleDef
from core.tests.factories import (
    MailTemplateFactory,
    RoleFactory,
    UserFactory,
    make_applicant,
)
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission

VOLUNTEER_PURPOSES = {
    Purpose.APPLICATION_RECEIVED,
    Purpose.ACCEPTED,
    Purpose.REJECTED,
    Purpose.WAITLISTED,
    Purpose.ROLE_ASSIGNED,
    Purpose.APPROVAL_WAITING,
    Purpose.PENDING_APPROVALS,
    Purpose.DRAFT_REMINDER,
    Purpose.NEW_COMMENT,
    Purpose.NOTICE_CHANGED,
    Purpose.CVENT_REGISTERED,
    Purpose.ACCOMMODATION_CONFIRMED,
    Purpose.BED_WAITLISTED,
    Purpose.BED_DECLINED,
    Purpose.VISA_LETTER,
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
        own = MailTemplateFactory(tournament=tournament, name="Own", subject="Before")

        def edit(who, template):
            url = reverse(
                "tournament:mail_template_edit",
                kwargs={"slug": tournament.slug, "pk": template.pk},
            )
            who.post(url, {"name": template.name, "subject": "Changed", "html_body": "<p>New</p>"})
            template.refresh_from_db()
            return template.subject

        assert edit(client, own) == "Changed"  # a template manager edits ordinary templates
        assert edit(client, text) != "Changed"
        assert edit(host_client, text) == "Changed"


@pytest.mark.django_db
class TestAcceptanceMail:
    @pytest.mark.parametrize("offered", [True, False])
    def test_a_plain_referee_grant_counts_as_acceptance_only_if_offered(self, tournament, offered):
        role = RoleFactory(tournament=tournament, is_referee=True)
        person = make_applicant(tournament=tournament, referee=offered)
        (mail,) = acceptance_mails(person, [role])
        assert (Purpose.ACCEPTED if offered else Purpose.ROLE_ASSIGNED) in mail.types


@pytest.mark.django_db
class TestMailRecord:
    def test_a_mail_with_nobody_to_go_to_is_not_queued(self, tournament):
        row = volunteer_mail(tournament, Purpose.ACCEPTED, reader=UserFactory.build(email=""))
        assert queue(row) is False
        assert not OutboundEmail.objects.filter(tournament=tournament).exists()
