"""#402 PR6: the soccer review flow, the level picker and reviewer conflicts."""

import copy

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.conflicts import active_rules, conflict_reasons
from documents.models import Review, ReviewAssignment, Reviewer, Submission, sync_reviewer_rows
from documents.review import sync_review_blocks
from documents.tests.factories import seed_item
from soccer.models import RefereeTeamConflict
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    config, _ = seed_item(league, "tdp")
    team = TeamFactory(league=league, name="Alpha")
    profile = team.portal
    document = Submission.objects.create(
        portal=profile, document=config, answers={"electrical": "<p>x</p>"}
    )
    reviewer = UserFactory()
    StaffGrant.objects.create(user=reviewer, tournament=tournament, role="soccer.reviewer")
    sync_reviewer_rows(tournament)
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "team": team,
        "document": document,
        "reviewer": reviewer,
    }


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
            "item": world["config"].pk,
            **extra,
        },
    )


def _scores(world, value=None):
    """A valid level for every question: the top level, or ``value`` where it is one."""
    scores = {}
    for block in world["config"].review_blocks.all():
        for q in block.questions.all():
            points = [level["points"] for level in q.levels]
            scores[str(q.id)] = value if value in points else max(points)
    return scores


def test_a_soccer_reviewer_scores_with_the_level_picker(client, world):
    client.force_login(world["reviewer"])
    assert client.get(_url(world, "queue")).status_code == 200
    page = client.get(_url(world, "team", team_pk=world["team"].pk))
    assert page.status_code == 200
    html = page.content.decode()
    assert "level-picker" in html and "Proficient" in html
    scores = _scores(world, 3)
    # A value that is not one of the levels is refused, with the levels named.
    bad = client.post(
        _url(world, "team", team_pk=world["team"].pk),
        {**scores, "action": "draft"} | {next(iter(scores)): 2},
    )
    assert bad.status_code == 400 and "Pick one of the levels" in bad.content.decode()
    ok = client.post(_url(world, "team", team_pk=world["team"].pk), {**scores, "action": "submit"})
    assert ok.status_code == 302
    review = Review.objects.get(submission=world["document"])
    assert review.submitted_at is not None
    assert sorted(set(review.scores.values())) == [
        1,
        3,
    ]  # the two former bonus items 0/1, the rest 0/1/3/5


def test_a_contact_of_the_team_cannot_review_it(client, world):
    world["team"].contacts.create(email=world["reviewer"].email, kind="mentor")
    client.force_login(world["reviewer"])
    queue = client.get(_url(world, "queue")).content.decode()
    assert "Alpha" not in queue
    assert client.get(_url(world, "team", team_pk=world["team"].pk)).status_code == 403
    assert (
        client.post(_url(world, "team", team_pk=world["team"].pk), _scores(world, 1)).status_code
        == 403
    )


def test_recorded_organization_and_region_conflicts(world):
    referee = RefereeFactory(
        tournament=world["tournament"],
        user=world["reviewer"],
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


def test_each_rule_is_configurable_per_tournament(world):
    world["team"].contacts.create(email=world["reviewer"].email, kind="mentor")
    assert conflict_reasons(world["reviewer"], world["league"])
    tournament = world["tournament"]
    tournament.materials_conflicts_off = ["contacts"]
    tournament.save()
    assert "contacts" not in active_rules(tournament)
    assert conflict_reasons(world["reviewer"], world["league"]) == {}


def test_the_reviewers_tab_saves_the_conflict_rules(client, world):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    response = client.post(
        reverse("documents:reviewers", kwargs={"slug": world["tournament"].slug}),
        {"rules": ["contacts", "recorded"]},
    )
    assert response.status_code == 302
    world["tournament"].refresh_from_db()
    assert world["tournament"].materials_conflicts_off == ["organization", "region"]


def test_naming_a_conflicted_reviewer_warns_and_a_confirmation_is_logged(client, world):
    team, reviewer = world["team"], world["reviewer"]
    team.contacts.create(email=reviewer.email, kind="mentor")
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    block = world["config"].review_blocks.first()
    row = Reviewer.objects.get(user=reviewer, league=world["league"])
    data = {
        "action": "add",
        "document": world["config"].pk,
        "review_block": block.pk,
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


def test_an_all_teams_assignment_leaves_conflicted_teams_out(client, world):
    other = TeamFactory(league=world["league"], name="Bravo")
    profile = other.portal
    Submission.objects.create(portal=profile, document=world["config"])
    world["team"].contacts.create(email=world["reviewer"].email, kind="mentor")
    client.force_login(world["reviewer"])
    html = client.get(_url(world, "queue")).content.decode()
    assert "Bravo" in html and "Alpha" not in html


def test_rescue_documents_have_the_conflict_rules_too(client):
    from documents.tests.factories import ReviewBlockFactory, SubmissionFactory

    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="RES", league_type="rescue")
    block = ReviewBlockFactory(league=league)
    document = SubmissionFactory(portal=TeamFactory(league=league).portal, document=block.document)
    reviewer = UserFactory()
    StaffGrant.objects.create(user=reviewer, tournament=tournament, role="rescue.reviewer")
    sync_reviewer_rows(tournament)
    document.portal.team.contacts.create(email=reviewer.email, kind="mentor")
    client.force_login(reviewer)
    url = reverse(
        "documents:review_team",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "item": block.document_id,
            "team_pk": document.portal.team_id,
        },
    )
    # The reviewer is a contact of the team: the same conflict-of-interest refusal as in Soccer.
    assert client.get(url).status_code == 403


def test_my_materials_reviews_lists_the_materials(client, world):
    client.force_login(world["reviewer"])
    page = client.get(reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug}))
    assert page.status_code == 200 and "Team description paper" in page.content.decode()
    outsider = UserFactory()
    client.force_login(outsider)
    assert (
        client.get(
            reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug})
        ).status_code
        == 404
    )


def test_updating_from_the_template_restores_the_rubric(client, world):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    sync_review_blocks(world["league"], [], config=world["config"])
    assert not world["config"].review_blocks.exists()
    url = reverse(
        "documents:settings",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
        },
    )
    assert client.post(url, {"action": "update_from_template", "part": "rubric"}).status_code == 302
    questions = [q for b in world["config"].review_blocks.all() for q in b.questions.all()]
    assert len(questions) == 6 and all(q.levels for q in questions)


def test_the_queue_query_count_is_flat_in_the_number_of_teams(client, world):
    client.force_login(world["reviewer"])

    def count():
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(_url(world, "queue")).status_code == 200
        return len(ctx)

    client.get(_url(world, "queue"))  # warm caches
    few = count()
    for i in range(30):
        team = TeamFactory(league=world["league"], name=f"T{i}")
        Submission.objects.create(portal=team.portal, document=world["config"])
    assert count() == few


def test_a_rubric_edit_changes_only_that_league_in_that_tournament():
    """#16: the template in the repo is a starting point; each league of each event has its
    own rubric rows and scoring, so editing one never changes another."""
    from documents.models import ReviewQuestion
    from documents.review import sync_review_blocks
    from documents.tests.factories import seed_item, tournament_type

    first = LeagueFactory(tournament=TournamentFactory(), abbrev="SIR", league_type="soccer")
    second = LeagueFactory(tournament=TournamentFactory(), abbrev="SIR", league_type="soccer")
    sibling = LeagueFactory(tournament=first.tournament, abbrev="SV", league_type="soccer")
    configs = [seed_item(lg, "tdp")[0] for lg in (first, second, sibling)]
    edited, *others = configs

    payload = copy.deepcopy(tournament_type(first.tournament, "tdp").rubric)
    payload[0]["title"] = "Our own title"
    payload[0]["questions"][0]["title"] = "Our own question"
    sync_review_blocks(first, payload, config=edited)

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


# --- C-MAT-2: levels in the visual rubric builder -------------------------------------------


def test_the_rubric_builder_is_seeded_with_levels_and_has_no_bonus(client, world):
    import json
    import re

    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    page = client.get(_settings_url(world)).content.decode()
    assert "data-rubric-levels" in page and "data-question-bonus" not in page
    seed = json.loads(re.search(r'id="review-blocks-data"[^>]*>(.*?)</script>', page, re.S)[1])
    questions = [q for b in seed for q in b["questions"]]
    assert all(q["levels"] and "bonus" not in q for q in questions)
    assert "Max 22 points" in page  # the sum of every question's highest level


def test_saving_the_builder_payload_edits_level_points(client, world):
    import json

    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    page = client.get(_settings_url(world)).content.decode()
    import re

    payload = json.loads(re.search(r'id="review-blocks-data"[^>]*>(.*?)</script>', page, re.S)[1])
    plain = payload[0]["questions"][0]
    plain["levels"][-1]["points"] = 4  # 0/1/3/5 -> 0/1/3/4
    config = world["config"]
    response = client.post(
        _settings_url(world),
        {
            "name": config.name,
            "requirement": config.requirement,
            "hand_in": config.hand_in,
            "formats": ", ".join(config.file_formats),
            "late_policy": "accept_late",
            "late_penalty_percent": "0",
            "blocks_json": json.dumps(config.blocks),
            "rubric_json": json.dumps(payload),
            "rubric_editor": "visual",
        },
    )
    assert response.status_code == 302
    from documents.models import ReviewQuestion

    saved = ReviewQuestion.objects.get(client_key=plain["client_key"])
    assert [lv["points"] for lv in saved.levels] == [0, 1, 3, 4]
    assert "Max 21 points" in client.get(_settings_url(world)).content.decode()


def test_bad_levels_are_refused():
    from documents.review import validate_review_blocks_payload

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
