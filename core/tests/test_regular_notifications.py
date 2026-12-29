"""The timed work of ``generate_regular_notifications``: holds that ran out, and the once-a-day
digest of applications waiting for a decision."""

import datetime
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose
from core.management.commands import generate_regular_notifications as command
from core.models import RoleAssignment
from core.people.approval import plan, record
from core.people.approval_models import ApplicationDecision, ApprovalMode, Side
from core.people.approvers import waiting_summary
from core.people.models import Person
from core.people.service import referee_role
from core.tests.factories import (
    MailTemplateFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
)
from tests.helpers import make_caller

A = ApplicationDecision.Action
S = Person.Status
LOCAL, INTL = Side.LOCAL.value, Side.INTERNATIONAL.value


@pytest.fixture
def international(tournament):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    return tournament


def _held(tournament, *, hours_left, roles, by=None, **fields):
    """An application (``make_applicant(**fields)``) that ``by``'s local approval holds with
    ``roles`` picked, its hold ending in ``hours_left`` hours."""
    person = make_applicant(tournament=tournament, **fields)
    move = plan(
        person,
        A.APPROVE,
        mode=ApprovalMode.INTERNATIONAL,
        sides=frozenset({LOCAL}),
        now=timezone.now() + datetime.timedelta(hours=hours_left - 48),
        hold_hours=48,
    )
    record(person, move, actor=by or UserFactory(), roles=roles)
    return person


def _mails(tournament, purpose):
    rows = OutboundEmail.objects.filter(tournament=tournament).order_by("id")
    return [row for row in rows if purpose in row.types]


def _run():
    call_command("generate_regular_notifications")


@pytest.mark.django_db
class TestHoldExpiry:
    def test_expiry_sends_the_referee_briefing_to_an_applicant_who_offered(self, international):
        role = referee_role(international)
        role.acceptance_template = MailTemplateFactory(
            tournament=international, subject="Referee briefing"
        )
        role.save(update_fields=["acceptance_template"])
        person = _held(international, hours_left=-1, roles=[role])
        _run()
        (mail,) = OutboundEmail.objects.filter(tournament=international, to_email=person.email)
        assert mail.subject == "Referee briefing"
        assert Purpose.ROLE_ASSIGNED in mail.types

    def test_a_hold_nobody_decided_never_runs_out(self, international):
        undecided = make_applicant(
            tournament=international,
            status=S.HELD,
            held_side=LOCAL,
            hold_until=timezone.now() - datetime.timedelta(hours=1),
        )
        no_roles = _held(international, hours_left=-1, roles=[])
        _run()
        for person in (undecided, no_roles):
            person.refresh_from_db()
            assert person.status == S.HELD
            assert not person.application_decisions.filter(action=A.HOLD_EXPIRED).exists()
        assert not RoleAssignment.objects.filter(person__tournament=international).exists()
        assert not OutboundEmail.objects.filter(
            tournament=international, to_email__in=[undecided.email, no_roles.email]
        ).exists()

    def test_a_tournament_that_fails_is_logged_and_the_next_one_still_runs(
        self, international, monkeypatch, caplog
    ):
        broken = _held(international, hours_left=-1, roles=[RoleFactory(tournament=international)])
        other = TournamentFactory(approval_mode=ApprovalMode.INTERNATIONAL)
        expired = _held(other, hours_left=-1, roles=[RoleFactory(tournament=other)])
        real = command.expire_holds

        def expire(tournament, now):
            if tournament.pk == international.pk:
                raise RuntimeError("broken data")
            return real(tournament, now)

        monkeypatch.setattr(command, "expire_holds", expire)
        err = StringIO()
        call_command("generate_regular_notifications", stderr=err)  # ends normally
        # Run now on the Sending messages page shows this as a problem.
        assert err.getvalue().strip() == (
            f"Failed for tournament(s) {international.pk}; see the server log."
        )
        broken.refresh_from_db()
        expired.refresh_from_db()
        assert (broken.status, expired.status) == (S.HELD, S.APPROVED)
        assert [mail.to_email for mail in _mails(other, Purpose.ROLE_ASSIGNED)] == [expired.email]
        [record] = [r for r in caplog.records if r.name == command.__name__]
        assert (
            record.getMessage()
            == f"Timed work failed for tournament {international.pk}: hold expiries"
        )
        assert record.exc_info

    def test_unconfirmed_applications_that_fail_to_go_do_not_stop_the_timed_work(
        self, international, monkeypatch
    ):
        expired = _held(international, hours_left=-1, roles=[RoleFactory(tournament=international)])

        def fail(now):
            raise RuntimeError("broken data")

        monkeypatch.setattr(command, "delete_expired", fail)
        err = StringIO()
        call_command("generate_regular_notifications", stderr=err)
        expired.refresh_from_db()
        assert expired.status == S.APPROVED
        assert "unconfirmed applications" in err.getvalue()

    def test_a_step_that_fails_keeps_the_expiries_and_the_next_step_runs(
        self, international, monkeypatch
    ):
        expired = _held(international, hours_left=-1, roles=[RoleFactory(tournament=international)])

        def fail(tournament, now):
            raise RuntimeError("broken data")

        ran = []
        after = ("draft reminders", lambda tournament, now: ran.append(tournament.pk))
        monkeypatch.setattr(command, "STEPS", (command.STEPS[0], ("approval digest", fail), after))
        err = StringIO()
        call_command("generate_regular_notifications", stderr=err)
        expired.refresh_from_db()
        assert expired.status == S.APPROVED
        assert [m.to_email for m in _mails(international, Purpose.ROLE_ASSIGNED)] == [expired.email]
        assert str(international.pk) in err.getvalue()
        assert international.pk in ran


@pytest.mark.django_db
class TestPendingDigest:
    def test_a_held_application_is_listed_for_the_side_that_has_to_confirm(
        self, international, host
    ):
        soccer = make_caller("soccer.committee", international)
        person = make_applicant(tournament=international)
        move = plan(
            person,
            A.APPROVE,
            mode=ApprovalMode.INTERNATIONAL,
            sides=frozenset({LOCAL}),
            now=timezone.now(),
            hold_hours=48,
        )
        record(person, move, actor=host)
        _run()
        digests = _mails(international, Purpose.PENDING_APPROVALS)
        assert [mail.to_email for mail in digests] == [soccer.email]

    def test_the_digest_counts_what_waits_and_names_nobody(self, international, host, settings):
        settings.PUBLIC_BASE_URL = "https://scores.example.test"
        now = timezone.now()
        names = [("Ottilie", "Brandauer"), ("Kasimir", "Wendeborn"), ("Ludmila", "Ravensbrook")]
        for (first, last), days in zip(names, (4, 1, 0), strict=True):
            make_applicant(
                tournament=international,
                first_name=first,
                last_name=last,
                applied_at=now - datetime.timedelta(days=days, hours=2),
            )
        _run()
        [mail] = _mails(international, Purpose.PENDING_APPROVALS)
        assert mail.to_email == host.email
        assert (
            "3 applications are waiting for your approval. The oldest has waited 4 days."
            in mail.html_body
        )
        dashboard = reverse("tournament:dashboard", kwargs={"slug": international.slug})
        assert f'href="https://scores.example.test{dashboard}"' in mail.html_body
        text = mail.subject + mail.html_body
        assert [name for pair in names for name in pair if name in text] == []

    @pytest.mark.parametrize(
        ("count", "waited", "said"),
        [
            (1, {"hours": 5}, "1 application is waiting for your approval. It has waited 5 hours."),
            (
                2,
                {"minutes": 20},
                "2 applications are waiting for your approval. "
                "The oldest has waited less than an hour.",
            ),
        ],
    )
    def test_the_count_and_the_wait_read_as_sentences(self, count, waited, said):
        assert waiting_summary(count, datetime.timedelta(**waited)) == said
