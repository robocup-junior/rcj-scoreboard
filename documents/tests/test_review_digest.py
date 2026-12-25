"""The daily review digest: one message per reviewer at 23:59 tournament time, only for teams that
changed that day, planned by the notifier pass (its own planner, no notification opt-in)."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail
from core.notifications.passes import PLANNERS, run_pass
from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import ReviewBlock
from documents.review_digest import digest_day, plan_review_digest, preview_review_digest
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db

TZ = ZoneInfo("Asia/Kolkata")  # UTC+5:30, no daylight saving: local 23:59 is 18:29 UTC
DAY = date(2026, 3, 14)
BASE = "https://scoreboard.example.test"


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


NOW = at(DAY, 23, 59)


@pytest.fixture(autouse=True)
def _base_url():
    with override_settings(PUBLIC_BASE_URL=BASE):
        yield


class World:
    """A league with two documents (TDP, Poster), each with a rubric question, and reviewers
    covering every section (nobody is assigned)."""

    def __init__(self):
        self.tournament = TournamentFactory(timezone="Asia/Kolkata")
        self.league = make_rescue_league(self.tournament)
        self.documents = {}
        for name in ("TDP", "Poster"):
            document = DocumentFactory(league=self.league, name=name, requirement="required")
            block = ReviewBlockFactory(document=document)
            ReviewQuestionFactory(review_block=block)
            self.documents[name] = document
        self.reviewers = []

    def reviewer(self):
        reviewer = ReviewerFactory(league=self.league)
        for block in ReviewBlock.objects.filter(document__league=self.league):
            ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
        self.reviewers.append(reviewer.user)
        return reviewer.user

    def changed(self, user, team_name, document, when, *, submitted=False, reviewed="old"):
        """``user`` reviewed the team's first version; a newer one reopened it at ``when``
        (``reviewed="new"``: the reviewer has since submitted against the newest)."""
        team = TeamFactory(league=self.league, name=team_name)
        submission = SubmissionFactory(
            team=team, document=self.documents[document], submitted_at=when - timedelta(days=3)
        )
        old = submission.submitted_version()
        new = submission.record_version(at=when)
        return ReviewFactory(
            submission=submission,
            reviewer=user,
            scores={"1": 3},
            reviewed_version=old if reviewed == "old" else new,
            submitted_at=when + timedelta(minutes=1) if submitted else None,
            changed_at=when,
        )

    def digests(self):
        return OutboundEmail.objects.filter(kind=OutboundEmail.Kind.REVIEW_DIGEST)


world = module_world(World)


@pytest.mark.sweep
def test_digest_day_is_the_local_date_of_the_latest_2359():
    assert digest_day(at(DAY, 23, 59), TZ) == DAY
    assert digest_day(at(DAY, 23, 58), TZ) == DAY - timedelta(days=1)
    assert digest_day(at(DAY, 14, 5), TZ) == DAY - timedelta(days=1)
    assert digest_day(at(DAY + timedelta(days=1), 0, 0), TZ) == DAY
    # The same instant is the next local day in a zone further east, and 23:59 has not come yet.
    instant = at(DAY, 23, 59).astimezone(ZoneInfo("UTC"))
    assert digest_day(instant, ZoneInfo("Pacific/Auckland")) == DAY
    assert digest_day(instant, ZoneInfo("America/New_York")) == DAY - timedelta(days=1)


@pytest.mark.sweep
def test_digest_one_email_per_reviewer_listing_team_document_time_and_link(world):
    busy, other = world.reviewer(), world.reviewer()
    world.changed(busy, "Alpha", "TDP", at(DAY, 14, 5))
    world.changed(busy, "Bravo", "Poster", at(DAY, 9, 30))
    world.changed(other, "Charlie", "TDP", at(DAY, 20, 0))

    assert plan_review_digest(NOW) == 2

    rows = {row.to_email: row for row in world.digests()}
    assert set(rows) == {busy.email, other.email}
    row = rows[busy.email]
    assert row.status == OutboundEmail.Status.QUEUED and row.send_after == NOW
    assert row.tournament == world.tournament
    assert row.dedupe_key == f"review-digest:{world.tournament.pk}:{busy.pk}:{DAY}"
    assert row.payload["lines"] == ["Bravo · Poster · 09:30 IST", "Alpha · TDP · 14:05 IST"]
    assert row.payload["link_path"] == reverse(
        "documents:my_reviews", kwargs={"slug": world.tournament.slug}
    )
    assert "Sat 14 Mar" in row.payload["heading"]
    assert row.subject
    assert rows[other.email].payload["lines"] == ["Charlie · TDP · 20:00 IST"]


@pytest.mark.sweep
def test_digest_is_in_the_reviewers_language(world):
    world.tournament.other_languages = ["de"]
    world.tournament.save(update_fields=["other_languages"])
    reviewer = world.reviewer()
    reviewer.language = "de"
    reviewer.save(update_fields=["language"])
    world.changed(reviewer, "Alpha", "TDP", at(DAY, 14, 5))
    assert plan_review_digest(NOW) == 1
    row = world.digests().get()
    assert row.subject.startswith("1 Dokument, das Du prüfst, wurde geändert")
    assert "Sa 14. Mär" in row.payload["heading"]


@pytest.mark.sweep
def test_dry_run_preview_lists_the_digests_without_queueing_and_skips_queued_ones(world):
    busy = world.reviewer()
    world.changed(busy, "Alpha", "TDP", at(DAY, 14, 5))

    rows, error = preview_review_digest(NOW)

    assert error == ""
    assert [(r.to_email, r.payload["lines"]) for r in rows] == [
        (busy.email, ["Alpha · TDP · 14:05 IST"])
    ]
    assert not world.digests().exists()
    assert plan_review_digest(NOW) == 1
    assert preview_review_digest(NOW) == ([], "")


def test_digest_is_in_the_tournament_zone_not_utc(world):
    user = world.reviewer()
    # 20:00 UTC on the 13th is 01:30 on the 14th in Kolkata: a change of the 14th, not the 13th.
    when = datetime(2026, 3, 13, 20, 0, tzinfo=ZoneInfo("UTC"))
    world.changed(user, "Alpha", "TDP", when)

    assert plan_review_digest(NOW) == 1
    assert world.digests().get().payload["lines"] == ["Alpha · TDP · 01:30 IST"]


def test_no_email_when_nothing_changed_since_the_last_digest(world):
    user = world.reviewer()
    ReviewFactory(
        submission=SubmissionFactory(
            team=TeamFactory(league=world.league, name="Bravo"),
            document=world.documents["TDP"],
            submitted_at=timezone.now(),
        ),
        reviewer=user,
    )  # a review the team never changed
    assert plan_review_digest(NOW) == 0
    assert not world.digests().exists()

    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5))
    assert plan_review_digest(NOW) == 1

    assert plan_review_digest(at(DAY + timedelta(days=1), 23, 59)) == 0  # nothing new since
    assert world.digests().count() == 1


@pytest.mark.sweep
def test_before_2359_nothing_planned(world):
    user = world.reviewer()
    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5))

    assert plan_review_digest(at(DAY, 23, 58)) == 0
    assert not world.digests().exists()
    assert plan_review_digest(at(DAY, 23, 59)) == 1


@pytest.mark.sweep
def test_second_pass_same_day_adds_nothing(world):
    world.changed(world.reviewer(), "Alpha", "TDP", at(DAY, 14, 5))

    assert plan_review_digest(NOW) == 1
    assert plan_review_digest(NOW + timedelta(seconds=30)) == 0
    assert plan_review_digest(at(DAY + timedelta(days=1), 0, 30)) == 0  # still the 14th's 23:59
    assert world.digests().count() == 1


@pytest.mark.sweep
def test_next_day_changes_get_next_digest(world):
    user = world.reviewer()
    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5))
    assert plan_review_digest(NOW) == 1
    world.changed(user, "Bravo", "Poster", at(DAY + timedelta(days=1), 11, 0))

    tomorrow = at(DAY + timedelta(days=1), 23, 59)
    assert plan_review_digest(tomorrow) == 1

    keys = set(world.digests().values_list("dedupe_key", flat=True))
    assert keys == {
        f"review-digest:{world.tournament.pk}:{user.pk}:{DAY}",
        f"review-digest:{world.tournament.pk}:{user.pk}:{DAY + timedelta(days=1)}",
    }
    newest = world.digests().order_by("-id").first()
    assert newest.payload["lines"] == ["Bravo · Poster · 11:00 IST"]  # not yesterday's Alpha again


@pytest.mark.sweep
@pytest.mark.parametrize("pass_comes_first", [True, False])
def test_a_change_just_after_2359_lands_in_the_next_digest(world, pass_comes_first):
    user = world.reviewer()
    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5))
    after = NOW + timedelta(seconds=30)  # 23:59:30
    if pass_comes_first:
        assert plan_review_digest(NOW) == 1
        world.changed(user, "Bravo", "Poster", after)
    else:
        world.changed(user, "Bravo", "Poster", after)
        assert plan_review_digest(after + timedelta(seconds=15)) == 1
    assert world.digests().get().payload["lines"] == ["Alpha · TDP · 14:05 IST"]

    assert plan_review_digest(at(DAY + timedelta(days=1), 23, 59)) == 1

    newest = world.digests().order_by("-id").first()
    assert newest.payload["lines"] == ["Bravo · Poster · Sat 14 Mar 23:59 IST"]
    assert plan_review_digest(at(DAY + timedelta(days=2), 23, 59)) == 0  # told exactly once


@pytest.mark.sweep
def test_a_late_pass_sends_only_up_to_the_latest_2359_and_a_retry_moves_nothing(world):
    user = world.reviewer()
    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5))
    world.changed(user, "Bravo", "Poster", at(DAY + timedelta(days=1), 0, 30))

    assert plan_review_digest(at(DAY + timedelta(days=1), 2, 0)) == 1  # the pass was down

    row = world.digests().get()
    assert row.payload["lines"] == ["Alpha · TDP · 14:05 IST"]  # 00:30 is after the 14th's 23:59
    # A failed send is retried later: the row's send_after moves, the window it covered does not.
    row.send_after = at(DAY + timedelta(days=1), 6, 0)
    row.save(update_fields=["send_after"])
    assert plan_review_digest(at(DAY + timedelta(days=1), 23, 59)) == 1
    assert world.digests().order_by("-id").first().payload["lines"] == [
        "Bravo · Poster · 00:30 IST"
    ]


@pytest.mark.sweep
def test_changes_of_days_without_a_digest_are_listed_once_with_their_date(world):
    user = world.reviewer()
    world.changed(user, "Alpha", "TDP", at(DAY - timedelta(days=2), 14, 5))  # Thu 12 Mar
    world.changed(user, "Bravo", "Poster", at(DAY, 9, 30))

    assert plan_review_digest(NOW) == 1

    assert world.digests().get().payload["lines"] == [
        "Alpha · TDP · Thu 12 Mar 14:05 IST",
        "Bravo · Poster · 09:30 IST",
    ]
    assert plan_review_digest(at(DAY + timedelta(days=1), 23, 59)) == 0


@pytest.mark.sweep
def test_change_reverted_by_reviewer_resubmit_not_listed(world):
    user = world.reviewer()
    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5), reviewed="new", submitted=True)
    world.changed(user, "Bravo", "Poster", at(DAY, 15, 0))

    assert plan_review_digest(NOW) == 1
    assert world.digests().get().payload["lines"] == ["Bravo · Poster · 15:00 IST"]


@pytest.mark.sweep
def test_only_resubmitted_alone_means_no_email(world):
    world.changed(world.reviewer(), "Alpha", "TDP", at(DAY, 14, 5), reviewed="new", submitted=True)

    assert plan_review_digest(NOW) == 0


@pytest.mark.sweep
def test_conflict_declared_and_revoked_reviewers_get_nothing(world):
    declared, revoked = world.reviewer(), world.reviewer()
    review = world.changed(declared, "Alpha", "TDP", at(DAY, 14, 5))
    review.conflict_declared_at = at(DAY, 15, 0)
    review.save()
    world.changed(revoked, "Bravo", "TDP", at(DAY, 14, 5))
    revoked.reviewer_grants.all().delete()

    assert plan_review_digest(NOW) == 0


@pytest.mark.sweep
def test_archived_tournament_skipped(world):
    world.changed(world.reviewer(), "Alpha", "TDP", at(DAY, 14, 5))
    world.tournament.is_archived = True
    world.tournament.save(update_fields=["is_archived"])

    assert plan_review_digest(NOW) == 0
    assert not world.digests().exists()


@pytest.mark.sweep
def test_other_tournaments_do_not_leak_into_the_digest(world):
    user = world.reviewer()
    elsewhere = World()
    other_row = ReviewerFactory(league=elsewhere.league, user=user)
    for block in ReviewBlock.objects.filter(document__league=elsewhere.league):
        ReviewAssignmentFactory(review_block=block, reviewer=other_row)
    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5))
    elsewhere.changed(user, "Zulu", "TDP", at(DAY, 16, 0))

    assert plan_review_digest(NOW) == 2
    lines = {row.tournament_id: row.payload["lines"] for row in world.digests()}
    assert lines == {
        world.tournament.pk: ["Alpha · TDP · 14:05 IST"],
        elsewhere.tournament.pk: ["Zulu · TDP · 16:00 IST"],
    }


@pytest.mark.sweep
def test_the_digest_is_a_registered_planner_with_a_preview():
    assert any(
        p.plan is plan_review_digest and p.preview is preview_review_digest for p in PLANNERS
    )


@pytest.mark.sweep
@pytest.mark.parametrize("switch", [None, False])
def test_digest_sent_by_run_pass(world, switch):
    """Reviewers have not opted in to anything: the notification switch does not matter."""
    if switch is not None:
        NotificationSettings.objects.create(tournament=world.tournament, enabled=switch)
    reviewer = world.reviewer()
    world.changed(reviewer, "Alpha", "TDP", at(DAY, 14, 5))

    result = run_pass(NOW)

    assert result.drain.sent == 1 and not result.error
    (message,) = mail.outbox
    assert message.to == [reviewer.email]
    assert "Alpha · TDP · 14:05 IST" in message.body
    row = world.digests().get()
    assert row.status == OutboundEmail.Status.SENT
    path = reverse("documents:my_reviews", kwargs={"slug": world.tournament.slug})
    assert list(row.click_map.values()) == [f"{BASE}{path}"]
    assert f"/mail/click/{row.tracking_token}/" in message.body
    assert run_pass(NOW + timedelta(minutes=5)).drain.sent == 0  # one per reviewer and day
    assert len(mail.outbox) == 1


@pytest.mark.sweep
def test_a_reviewer_without_an_address_is_skipped(world):
    user = world.reviewer()
    world.changed(user, "Alpha", "TDP", at(DAY, 14, 5))
    user.email = ""
    user.save(update_fields=["email"])

    assert plan_review_digest(NOW) == 0
