"""The soccer review flow, the level picker and reviewer conflicts."""

import copy
import json
from urllib.parse import quote

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import Person, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.conflicts import conflict_reasons
from documents.models import (
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewQuestion,
    Submission,
)
from documents.rubric import sync_review_blocks
from documents.tests.factories import (
    SubmissionFactory,
    SubmissionFileFactory,
    post_review_submit,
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


def _settings_url(world):
    return reverse(
        "documents:settings",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
        },
    )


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


def _save_all(client, world, scores):
    for qid, value in scores.items():
        assert _save(client, world, qid, value).status_code == 200


def _submit(client, world):
    return post_review_submit(
        client, _url(world, "submit", team_pk=world["team"].pk), world["document"]
    )


def test_a_soccer_reviewer_scores_with_the_level_picker_and_a_submitted_review_is_locked(
    client, world
):
    client.force_login(world["reviewer"])
    assert _mine(client, world).status_code == 200
    page = client.get(_url(world, "team", team_pk=world["team"].pk))
    assert page.status_code == 200
    assert "Proficient" in page.content.decode()
    scores = _scores(world, 3)
    first, last = next(iter(scores)), list(scores)[-1]
    top = _scores(world)[first]
    saved = _save(client, world, first, top)
    assert saved.status_code == 200 and saved.json()["saved"] is True, "each click is a draft"
    review = Review.objects.get(submission=world["document"])
    assert review.scores == {first: top} and review.submitted_at is None
    # A value that is not one of the levels is refused, with the levels named.
    bad = _save(client, world, first, 99)
    assert bad.status_code == 400 and "Score must be between" in bad.json()["error"]
    review.refresh_from_db()
    assert review.scores == {first: top}

    # Level ranges with a gap offer only their own numbers.
    question = ReviewQuestion.objects.get(pk=last)
    levels = question.levels
    question.levels = [
        {"label": "None", "points": 0, "to": 0},
        {"label": "Band", "points": 3, "to": 6},
    ]
    question.save(update_fields=["levels"])
    assert _save(client, world, last, 2).status_code == 400
    assert _save(client, world, last, 5).status_code == 200
    review.refresh_from_db()
    assert review.scores[last] == 5
    question.levels = levels
    question.save(update_fields=["levels"])

    _save_all(client, world, scores)
    ok = _submit(client, world)
    assert ok.status_code == 200
    review.refresh_from_db()
    assert review.submitted_at is not None
    assert sorted(set(review.scores.values())) == [
        1,
        3,
    ]  # the two former bonus items 0/1, the rest 0/1/3/5
    submitted_at = review.submitted_at
    assert _save(client, world, first, 1).status_code == 409
    assert _submit(client, world).status_code == 409
    review.refresh_from_db()
    assert review.scores == {k: int(v) for k, v in scores.items()}
    assert review.submitted_at == submitted_at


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


def test_my_reviews_the_hub_and_the_sidebar_send_each_role_where_it_belongs(client, world):
    slug = world["tournament"].slug
    mine = reverse("documents:my_reviews", kwargs={"slug": slug})
    dashboard = reverse("tournament:dashboard", kwargs={"slug": slug})
    client.force_login(world["reviewer"])
    page = client.get(mine)
    assert page.status_code == 200 and "Team description paper" in page.content.decode()
    assert "My reviews" in client.get(dashboard).content.decode()
    client.force_login(UserFactory())
    assert client.get(mine).status_code == 404

    host = world["host"]
    client.force_login(host)
    html = client.get(reverse("documents:hub", kwargs={"slug": slug})).content
    status = reverse("documents:submissions", kwargs={"slug": slug})
    link = f"{status}?league={world['league'].pk}&amp;item={quote(world['config'].name)}"
    assert link in html.decode()
    assert "My reviews" not in client.get(dashboard).content.decode()
    Reviewer.objects.create(user=host, league=world["league"])
    assert "My reviews" in client.get(dashboard).content.decode()


def test_the_rubric_builder_is_seeded_with_levels_and_saves_edited_level_points(client, world):
    import re

    client.force_login(world["host"])
    page = client.get(_settings_url(world)).content.decode()
    assert "data-rubric-levels" in page and "data-question-bonus" not in page
    payload = json.loads(re.search(r'id="review-blocks-data"[^>]*>(.*?)</script>', page, re.S)[1])
    questions = [q for b in payload for q in b["questions"]]
    assert all(q["levels"] and "bonus" not in q for q in questions)
    assert "Max 22 points" in page  # the sum of every question's highest level

    plain = payload[0]["questions"][0]
    plain["levels"][-1]["points"] = 4  # 0/1/3/5 -> 0/1/3/4
    config = world["config"]
    response = client.post(
        _settings_url(world),
        {
            "name": config.name,
            "requirement": config.requirement,
            "late_policy": "accept_late",
            "late_penalty_percent": "0",
            "blocks_json": json.dumps(config.blocks),
            "rubric_json": json.dumps(payload),
            "rubric_editor": "visual",
        },
    )
    assert response.status_code == 302
    saved = ReviewQuestion.objects.get(client_key=plain["client_key"])
    assert [lv["points"] for lv in saved.levels] == [0, 1, 3, 4]
    assert "Max 21 points" in client.get(_settings_url(world)).content.decode()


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


def test_rescue_documents_have_the_conflict_rules_too(client):
    from documents.tests.factories import ReviewBlockFactory, SubmissionFactory

    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="RES", league_type="rescue")
    block = ReviewBlockFactory(league=league)
    document = SubmissionFactory(team=TeamFactory(league=league), document=block.document)
    reviewer = UserFactory()
    give_permission(reviewer, tournament, "rescue.reviewer")

    set_mentor(document.team, reviewer.email)
    client.force_login(reviewer)
    url = reverse(
        "documents:review_team",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": block.document_id,
            "team_pk": document.team_id,
        },
    )
    # The reviewer is the team's mentor: the same conflict-of-interest refusal as in Soccer.
    assert client.get(url).status_code == 403


def test_a_rubric_edit_changes_only_that_league_in_that_tournament():
    """#16: the template in the repo is a starting point; each league of each event has its
    own rubric rows and scoring, so editing one never changes another."""
    from documents.models import ReviewQuestion
    from documents.tests.factories import seed_item, tournament_type

    first = LeagueFactory(tournament=TournamentFactory(), abbrev="SIR", league_type="soccer")
    second = LeagueFactory(tournament=TournamentFactory(), abbrev="SIR", league_type="soccer")
    sibling = LeagueFactory(tournament=first.tournament, abbrev="SV", league_type="soccer")
    configs = [seed_item(lg, "tdp")[0] for lg in (first, second, sibling)]
    edited, *others = configs

    payload = copy.deepcopy(tournament_type(first.tournament, "tdp").rubric)
    payload[0]["title"] = "Our own title"
    payload[0]["questions"][0]["title"] = "Our own question"
    sync_review_blocks(edited, payload)

    assert edited.review_blocks.first().title == "Our own title"
    for config in others:
        config.refresh_from_db()
        assert config.review_blocks.first().title != "Our own title"
        assert not ReviewQuestion.objects.filter(
            review_block__document=config, title="Our own question"
        ).exists()
    # The levels stay with the edited rows too (the builder does not post them).
    assert ReviewQuestion.objects.get(title="Our own question").levels
    # And the type itself is untouched.
    assert tournament_type(first.tournament, "tdp").rubric[0]["title"] != "Our own title"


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
