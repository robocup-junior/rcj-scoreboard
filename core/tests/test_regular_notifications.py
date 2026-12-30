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
from core.people.approval_models import ApplicationDecision, ApprovalMode
from core.people.approvers import waiting_summary
from core.people.models import Person
from core.tests.factories import (
    TournamentFactory,
    make_applicant,
)

A = ApplicationDecision.Action
S = Person.Status


@pytest.fixture
def international(tournament):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    return tournament


def _mails(tournament, purpose):
    rows = OutboundEmail.objects.filter(tournament=tournament).order_by("id")
    return [row for row in rows if purpose in row.types]


def _run():
    call_command("generate_regular_notifications")


@pytest.mark.django_db
class TestTimedWork:
    def test_a_tournament_that_fails_is_logged_and_the_next_one_still_runs(
        self, international, monkeypatch, caplog
    ):
        other = TournamentFactory()
        ran = []

        def step(tournament, now):
            if tournament.pk == international.pk:
                raise RuntimeError("broken data")
            ran.append(tournament.pk)

        monkeypatch.setattr(command, "STEPS", (("bed changes", step),))
        err = StringIO()
        call_command("generate_regular_notifications", stderr=err)  # ends normally
        # Run now on the Sending messages page shows this as a problem.
        assert err.getvalue().strip() == (
            f"Failed for tournament(s) {international.pk}; see the server log."
        )
        assert other.pk in ran
        [record] = [r for r in caplog.records if r.name == command.__name__]
        assert (
            record.getMessage()
            == f"Timed work failed for tournament {international.pk}: bed changes"
        )
        assert record.exc_info

    def test_unconfirmed_applications_that_fail_to_go_do_not_stop_the_timed_work(
        self, international, monkeypatch
    ):
        ran = []

        def fail(now):
            raise RuntimeError("broken data")

        monkeypatch.setattr(command, "delete_expired", fail)
        monkeypatch.setattr(command, "STEPS", (("probe", lambda t, now: ran.append(t.pk)),))
        err = StringIO()
        call_command("generate_regular_notifications", stderr=err)
        assert international.pk in ran
        assert "unconfirmed applications" in err.getvalue()

    def test_a_step_that_fails_keeps_the_step_before_it_and_the_next_step_runs(
        self, international, monkeypatch
    ):
        def rename(tournament, now):
            tournament.name = "Saved by the first step"
            tournament.save(update_fields=["name"])

        def fail(tournament, now):
            raise RuntimeError("broken data")

        ran = []
        after = ("draft reminders", lambda tournament, now: ran.append(tournament.pk))
        steps = (("bed changes", rename), ("approval digest", fail), after)
        monkeypatch.setattr(command, "STEPS", steps)
        err = StringIO()
        call_command("generate_regular_notifications", stderr=err)
        international.refresh_from_db()
        assert international.name == "Saved by the first step"
        assert str(international.pk) in err.getvalue()
        assert international.pk in ran


@pytest.mark.django_db
class TestPendingDigest:
    def test_the_digest_counts_what_waits_and_names_nobody(self, international, host, settings):
        settings.PUBLIC_BASE_URL = "https://scores.example.test"
        now = timezone.now()
        names = [("Ottilie", "Brandauer"), ("Kasimir", "Wendeborn"), ("Ludmila", "Ravensbrook")]
        for (first, last), days in zip(names, (4, 1, 0), strict=True):
            make_applicant(
                tournament=international,
                first_name=first,
                last_name=last,
                general_volunteer=True,
                applied_at=now - datetime.timedelta(days=days, hours=2),
            )
        _run()
        [mail] = _mails(international, Purpose.PENDING_APPROVALS)
        assert mail.to_email == host.email
        assert (
            "3 volunteer applications are waiting for your decision. The oldest has waited 4 days."
            in mail.html_body
        )
        dashboard = reverse("tournament:dashboard", kwargs={"slug": international.slug})
        assert f"https://scores.example.test{dashboard}" in mail.html_body
        text = mail.subject + mail.html_body
        assert [name for pair in names for name in pair if name in text] == []

    @pytest.mark.parametrize(
        ("count", "waited", "said"),
        [
            (
                1,
                {"hours": 5},
                "1 volunteer application is waiting for your decision. It has waited 5 hours.",
            ),
            (
                2,
                {"minutes": 20},
                "2 volunteer applications are waiting for your decision. "
                "The oldest has waited less than an hour.",
            ),
        ],
    )
    def test_the_count_and_the_wait_read_as_sentences(self, count, waited, said):
        assert waiting_summary(count, datetime.timedelta(**waited)) == said
