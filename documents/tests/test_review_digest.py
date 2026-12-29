"""The daily review digest: one message per reviewer at 23:59 tournament time, only for teams that
changed that day, planned by the notifier pass (its own planner, no notification opt-in)."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.test import override_settings
from django.utils import timezone

from core.models import OutboundEmail
from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import ReviewBlock
from documents.review_digest import plan_review_digest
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
