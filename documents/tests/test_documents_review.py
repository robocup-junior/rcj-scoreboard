"""The soccer review flow, the level picker and reviewer conflicts."""

import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import Person, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.conflicts import conflict_reasons
from documents.models import (
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    Submission,
)
from documents.tests.factories import (
    SubmissionFactory,
    SubmissionFileFactory,
    seed_item,
    set_mentor,
)
from soccer.models import RefereeTeamConflict
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    config, _ = seed_item(league, "tdp")
    team = TeamFactory(league=league, name="Alpha")
    document = SubmissionFactory(
        team=team,
        document=config,
        answers={"electrical": "<p>x</p>"},
        submitted_at=timezone.now(),
    )
    reviewer = UserFactory()
    give_permission(reviewer, tournament, "soccer.reviewer")

    row = Reviewer.objects.get(user=reviewer, league=league)
    for block in ReviewBlock.objects.filter(document=config):
        ReviewAssignment.objects.create(review_block=block, reviewer=row)
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=tournament, role="host")
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "team": team,
        "document": document,
        "reviewer": reviewer,
        "host": host,
    }


world = module_world(build_world)


def _url(world, page, **extra):
    return reverse(
        f"documents:review_{page}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            **extra,
        },
    )


def _mine(client, world):
    """The My reviews page of the signed-in reviewer."""
    return client.get(reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug}))


def _scores(world, value=None):
    """A valid level for every question: the top level, or ``value`` where it is one."""
    scores = {}
    for block in world["config"].review_blocks.all():
        for q in block.questions.all():
            points = [level["points"] for level in q.levels]
            scores[str(q.id)] = value if value in points else max(points)
    return scores


def _save(client, world, qid, value):
    return client.post(
        _url(world, "save", team_pk=world["team"].pk),
        json.dumps({"kind": "score", "key": str(qid), "value": value}),
        content_type="application/json",
    )


def test_a_team_contact_cannot_review_and_a_confirmed_conflict_lists_the_team_again(client, world):
    team, reviewer = world["team"], world["reviewer"]
    other = TeamFactory(league=world["league"], name="Bravo")
    submission = Submission.objects.create(
        team=other, document=world["config"], submitted_at=timezone.now()
    )
    submission.record_version()
    stored = SubmissionFileFactory(submission=world["document"], question_id="q")
    world["document"].record_version()
    file_url = _url(world, "file", team_pk=team.pk, question_id=stored.question_id)
    client.force_login(reviewer)
    served = client.get(file_url)
    assert served.status_code == 200
    for closer in served._resource_closers:  # not ``close()``: it closes the test's connection
        closer()

    set_mentor(team, reviewer.email)

    html = _mine(client, world).content.decode()
    assert "Bravo" in html and "Alpha" not in html, "an all-teams assignment leaves it out"
    assert client.get(_url(world, "team", team_pk=team.pk)).status_code == 403
    assert _save(client, world, next(iter(_scores(world))), 1).status_code == 403
    refused = client.get(file_url)
    assert refused.status_code == 403
    assert "You have a conflict of interest with this team" in refused.content.decode()

    row = Reviewer.objects.get(user=reviewer, league=world["league"])
    block = world["config"].review_blocks.first()
    ReviewAssignment.objects.create(
        review_block=block, reviewer=row, team=team, conflict_confirmed=True
    )
    link = _url(world, "team", team_pk=team.pk)
    html = _mine(client, world).content.decode()
    assert "Alpha" in html and link in html and "Conflict of interest" not in html
    client.force_login(world["host"])
    assert client.get(link).status_code == 403  # organizers who do not review read the Open view


def test_naming_a_conflicted_reviewer_warns_and_a_confirmation_is_logged_and_lifts_it(
    client, world
):
    from documents.conflicts import is_conflicted

    team, reviewer = world["team"], world["reviewer"]
    ReviewAssignment.objects.all().delete()
    LogEntry.objects.filter(content_type__model="reviewassignment").delete()
    set_mentor(team, reviewer.email)
    client.force_login(world["host"])
    row = Reviewer.objects.get(user=reviewer, league=world["league"])
    data = {
        "action": "add",
        "document": world["config"].pk,
        "reviewer": row.pk,
        "team": team.pk,
    }
    url = reverse("documents:reviewers", kwargs={"slug": world["tournament"].slug})
    page = client.post(url, data, follow=True)
    assert "conflict of interest" in page.content.decode()
    assert not ReviewAssignment.objects.exists()
    client.post(url, {**data, "confirm_conflict": "1"})
    assignment = ReviewAssignment.objects.get()
    assert assignment.conflict_confirmed
    entry = LogEntry.objects.filter(
        content_type__model="reviewassignment", action=LogEntry.Action.CREATE
    ).get()
    assert entry.additional_data["conflict_confirmed"] == {"reviewer": reviewer.email}
    # The host's confirmation lifts the conflict for that team only.
    client.force_login(reviewer)
    assert client.get(_url(world, "team", team_pk=team.pk)).status_code == 200

    # Ticking the confirmation on an assignment made before the conflict appeared lifts it too.
    other = TeamFactory(league=world["league"], name="Bravo")
    client.force_login(world["host"])
    data = {**data, "team": other.pk}
    client.post(url, data)
    set_mentor(other, reviewer.email)
    assert is_conflicted(reviewer, world["config"], other)

    client.post(url, {**data, "confirm_conflict": "1"})

    assert not ReviewAssignment.objects.filter(conflict_confirmed=False).exists()
    assert is_conflicted(reviewer, world["config"], other) == []
    entry = LogEntry.objects.filter(
        content_type__model="reviewassignment", action=LogEntry.Action.UPDATE
    ).first()
    assert entry.additional_data["conflict_confirmed"] == {"reviewer": reviewer.email}


def test_recorded_organization_and_region_conflicts(world):
    referee = RefereeFactory(
        tournament=world["tournament"],
        person=Person.objects.get(tournament=world["tournament"], user=world["reviewer"]),
        organizations=["Springfield High"],
        regions=["usa"],
    )
    team = world["team"]
    assert conflict_reasons(world["reviewer"], world["league"]) == {}
    RefereeTeamConflict.objects.create(referee=referee, team=team)
    team.organizations = ["springfield high"]
    team.regions = ["usa", "japan"]
    team.save()
    reasons = conflict_reasons(world["reviewer"], world["league"])[team.pk]
    assert len(reasons) == 3  # recorded, organization, region


def test_bad_levels_are_refused():
    from documents.rubric import validate_review_blocks_payload

    def block(**q):
        return [
            {
                "client_key": "b",
                "title": "B",
                "questions": [
                    {"client_key": "q", "title": "Q", "scale_least": 1, "scale_most": 6, **q}
                ],
            }
        ]

    assert validate_review_blocks_payload(block(levels=[{"label": "A", "points": 1}])) == []
    assert validate_review_blocks_payload(block(levels=None)) == []
    assert validate_review_blocks_payload(block(levels="x"))
    assert validate_review_blocks_payload(block(levels=[{"label": "A"}]))
    dup = [{"label": "A", "points": 1}, {"label": "B", "points": 1}]
    assert validate_review_blocks_payload(block(levels=dup))
    # A range ends on a whole number at or above its start, and ranges never overlap.
    good = [{"label": "Low", "points": 0, "to": 2}, {"label": "High", "points": 3, "to": 6}]
    assert validate_review_blocks_payload(block(levels=good)) == []
    assert validate_review_blocks_payload(block(levels=[{"label": "A", "points": 3, "to": 2}]))
    assert validate_review_blocks_payload(block(levels=[{"label": "A", "points": 1, "to": 1.5}]))
    overlap = [{"label": "A", "points": 0, "to": 3}, {"label": "B", "points": 2}]
    assert validate_review_blocks_payload(block(levels=overlap))


@pytest.mark.parametrize(
    ("levels", "allowed", "top"),
    [
        # No "to": a level runs up to the next one; the last is its own points.
        (
            [{"label": "D", "points": 0}, {"label": "S", "points": 1}, {"label": "E", "points": 3}],
            [0, 1, 2, 3],
            3,
        ),
        # Ranges with gaps offer only their own numbers; the top is the last range's end.
        (
            [{"label": "None", "points": 0, "to": 0}, {"label": "Band", "points": 3, "to": 6}],
            [0, 3, 4, 5, 6],
            6,
        ),
        (None, [1, 2, 3, 4, 5, 6], 6),
    ],
)
def test_level_ranges_set_the_scores_a_reviewer_can_give_and_the_maximum(levels, allowed, top):
    from decimal import Decimal

    from documents.scoring import allowed_scores, question_top

    question = {"levels": levels, "scale_least": 1, "scale_most": 6}
    assert allowed_scores(question) == allowed
    assert question_top(question) == Decimal(top)
