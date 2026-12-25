"""The volunteer application mails (``core.mail.volunteer_texts``): the saved texts, which text an
acceptance sends, and the mail record."""

import datetime

import pytest
from django.test import Client
from django.urls import reverse

from core.mail import volunteer_texts
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.texts import VOLUNTEER_DEFAULTS, ensure_texts
from core.mail.volunteer_texts import (
    Purpose,
    acceptance_mails,
    notify_grant,
    queue,
    send_now,
    volunteer_mail,
    volunteer_mail_log,
)
from core.models import JoinLink, Tournament
from core.notifications.outbox import drain
from core.roles import ROLES, Cap, Sport
from core.roles import Role as RoleDef
from core.tests.factories import (
    LeagueFactory,
    MailTemplateFactory,
    RoleFactory,
    UserFactory,
    make_applicant,
)
from core.tests.volunteer_form_helpers import TICK
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission

VOLUNTEER_PURPOSES = {
    Purpose.APPLICATION_RECEIVED,
    Purpose.ACCEPTED,
    Purpose.REJECTED,
    Purpose.ROLE_ASSIGNED,
    Purpose.APPROVAL_WAITING,
    Purpose.PENDING_APPROVALS,
    Purpose.DRAFT_REMINDER,
    Purpose.NEW_COMMENT,
    Purpose.NOTICE_CHANGED,
    Purpose.CVENT_REGISTERED,
    Purpose.ACCOMMODATION_CONFIRMED,
}


def _set_text(tournament, purpose, subject, html):
    text = ensure_texts(tournament, VOLUNTEER_DEFAULTS)[purpose]
    text.subject, text.html_body = subject, html
    text.save()
    return text


@pytest.mark.django_db
class TestSavedTexts:
    @pytest.mark.sweep
    def test_each_purpose_gets_one_saved_text(self, tournament):
        texts = ensure_texts(tournament, VOLUNTEER_DEFAULTS)
        assert set(texts) == VOLUNTEER_PURPOSES
        ensure_texts(tournament, VOLUNTEER_DEFAULTS)
        saved = MailTemplate.objects.filter(tournament=tournament, purpose__in=VOLUNTEER_PURPOSES)
        assert saved.count() == len(VOLUNTEER_PURPOSES)

    def test_an_archived_tournament_gets_the_default_without_saving_it(self, tournament):
        with unlogged_writes("the test archives the tournament without its side effects"):
            Tournament.objects.filter(pk=tournament.pk).update(
                is_archived=True, archived_at=datetime.datetime.now(datetime.UTC)
            )
        tournament.refresh_from_db()
        text = ensure_texts(tournament, VOLUNTEER_DEFAULTS)[Purpose.ACCEPTED]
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
        text = ensure_texts(tournament, VOLUNTEER_DEFAULTS)[Purpose.ACCEPTED]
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
    @pytest.mark.sweep
    def test_it_uses_the_saved_text_and_escapes_the_name(self, tournament):
        _set_text(
            tournament,
            Purpose.ACCEPTED,
            "Welcome ${first_name} to ${tournament_name}",
            "<p>Hello ${first_name}</p>",
        )
        person = make_applicant(tournament=tournament, first_name="<b>Eve</b>")
        (mail,) = acceptance_mails(person, [])
        assert mail.subject == f"Welcome <b>Eve</b> to {tournament.name}"
        assert mail.html_body == "<p>Hello &lt;b&gt;Eve&lt;/b&gt;</p>"
        assert mail.to_email == person.user.email
        assert Purpose.ACCEPTED in mail.types

    @pytest.mark.parametrize("offered", [True, False])
    def test_a_plain_referee_grant_counts_as_acceptance_only_if_offered(self, tournament, offered):
        role = RoleFactory(tournament=tournament, is_referee=True)
        person = make_applicant(tournament=tournament, referee=offered)
        (mail,) = acceptance_mails(person, [role])
        assert (Purpose.ACCEPTED if offered else Purpose.ROLE_ASSIGNED) in mail.types

    @pytest.mark.sweep
    def test_a_role_with_its_own_text_sends_that_text(self, tournament):
        _set_text(tournament, Purpose.ROLE_ASSIGNED, "Your roles", "<p>Roles</p>")
        own = MailTemplateFactory(
            tournament=tournament,
            name="Referee welcome",
            subject="You referee ${league_name}",
            html_body="<p>Bring a whistle</p>",
        )
        league = LeagueFactory(tournament=tournament, name="Lightweight")
        referee = RoleFactory(
            tournament=tournament, league=league, is_referee=True, acceptance_template=own
        )
        helper, runner = RoleFactory(tournament=tournament), RoleFactory(tournament=tournament)
        person = make_applicant(tournament=tournament)

        only_own = acceptance_mails(person, [referee])
        assert [mail.subject for mail in only_own] == ["You referee Lightweight"]

        # Roles without a text of their own share one mail of the default text.
        mixed = acceptance_mails(person, [referee, helper, runner])
        assert sorted(mail.subject for mail in mixed) == ["You referee Lightweight", "Your roles"]

    @pytest.mark.sweep
    def test_the_default_texts_name_the_roles_and_link_the_page_to_open(self, tournament, settings):
        settings.PUBLIC_BASE_URL = site = "https://scores.example.test"
        helper = RoleFactory(tournament=tournament, name="Helper")
        runner = RoleFactory(tournament=tournament, name="Runner")
        person = make_applicant(tournament=tournament)

        (accepted,) = acceptance_mails(person, [])
        form = reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})
        assert f"{site}{form}" in accepted.html_body

        (given,) = acceptance_mails(person, [helper, runner])
        dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        assert "Helper and Runner" in given.html_body
        assert f"{site}{dashboard}" in given.html_body


@pytest.mark.django_db
class TestMailRecord:
    @pytest.mark.sweep
    def test_a_queued_mail_is_sent_by_the_notifier_once_and_then_logged(self, tournament, settings):
        person = make_applicant(tournament=tournament)

        def mail():
            return volunteer_mail(
                tournament, Purpose.ACCEPTED, to=person.email, applicant=person, dedupe_key="k:1"
            )

        row = mail()
        assert queue(row) is True
        assert queue(mail()) is False  # the same event queues no second mail
        # The record has it from the start: queued, then sent.
        assert [m.status for m in volunteer_mail_log(tournament)] == [OutboundEmail.Status.QUEUED]

        settings.PUBLIC_BASE_URL = "https://scores.example.test"
        drain()
        assert [(m.pk, m.status) for m in volunteer_mail_log(tournament)] == [
            (row.pk, OutboundEmail.Status.SENT)
        ]

    @pytest.mark.sweep
    def test_a_notifier_pass_during_a_send_at_once_does_not_send_it_again(
        self, tournament, settings, monkeypatch, mailoutbox
    ):
        settings.PUBLIC_BASE_URL = "https://scores.example.test"
        person = make_applicant(tournament=tournament)
        send = volunteer_texts.send_outbound_email

        def notifier_runs_first(row):
            drain()
            send(row)

        monkeypatch.setattr(volunteer_texts, "send_outbound_email", notifier_runs_first)
        row = volunteer_mail(tournament, Purpose.ACCEPTED, to=person.email, applicant=person)
        assert send_now(row) is True
        assert len(mailoutbox) == 1

    @pytest.mark.sweep
    def test_a_request_through_a_join_link_gets_the_application_received_text(
        self, client, tournament, mailoutbox
    ):
        code = JoinLink.create_for(tournament, label="Helpers Saturday").code
        joiner = UserFactory()
        client.force_login(joiner)
        client.post(
            reverse("core:join_code", args=[code]), {"first_name": "G", "last_name": "H", **TICK}
        )
        # The same text as an application from the volunteer form, sent at once.
        [received] = OutboundEmail.objects.filter(tournament=tournament)
        assert Purpose.APPLICATION_RECEIVED in received.types
        assert [m.to for m in mailoutbox] == [[joiner.email]]

    @pytest.mark.sweep
    def test_the_record_lists_the_mail_to_applicants_and_none_to_approvers(self, tournament):
        person = make_applicant(tournament=tournament)
        for purpose in VOLUNTEER_PURPOSES:
            queue(volunteer_mail(tournament, purpose, to=person.email, applicant=person))
        to_approvers = {Purpose.APPROVAL_WAITING, Purpose.PENDING_APPROVALS, Purpose.NEW_COMMENT}
        logged = {kind for row in volunteer_mail_log(tournament) for kind in row.types[1:]}
        assert logged == {purpose.value for purpose in VOLUNTEER_PURPOSES - to_approvers}

    def test_a_role_mail_waits_for_the_grant_to_commit(
        self, tournament, mailoutbox, django_capture_on_commit_callbacks
    ):
        person, role = make_applicant(tournament=tournament), RoleFactory(tournament=tournament)
        with django_capture_on_commit_callbacks(execute=True):
            notify_grant(person, tournament, [role])
            assert mailoutbox == []  # a slow mail server holds up no write, a rollback mails nobody
        assert [m.to for m in mailoutbox] == [[person.user.email]]

    def test_a_mail_with_nobody_to_go_to_is_not_queued(self, tournament):
        row = volunteer_mail(tournament, Purpose.ACCEPTED, to="")
        assert queue(row) is False
        assert not OutboundEmail.objects.filter(tournament=tournament).exists()
