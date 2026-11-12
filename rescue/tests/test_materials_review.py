"""#402 PR6: the soccer review flow, the level picker and reviewer conflicts."""

import re

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.conflicts import active_rules, conflict_reasons
from rescue.documents import (
    DocumentReviewer,
    TeamDocument,
    sync_reviewer_rows,
)
from rescue.materials import ensure_material
from rescue.portal import get_or_create_team_profile
from rescue.review import DocumentReview, ReviewAssignment, sync_review_blocks
from soccer.models import RefereeTeamConflict
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    config, _ = ensure_material(league, "tdp")
    team = TeamFactory(league=league, name="Alpha")
    profile = get_or_create_team_profile(team)
    document = TeamDocument.objects.create(
        profile=profile, config=config, answers={"electrical": "<p>x</p>"}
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


def _url(world, page, **extra):
    return reverse(
        f"materials:review_{page}",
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
    assert "level-picker" in html and "Proficient" in html and "Bonus item" in html
    scores = _scores(world, 3)
    # A value that is not one of the levels is refused, with the levels named.
    bad = client.post(
        _url(world, "team", team_pk=world["team"].pk),
        {**scores, "action": "draft"} | {next(iter(scores)): 2},
    )
    assert bad.status_code == 400 and "Pick one of the levels" in bad.content.decode()
    ok = client.post(_url(world, "team", team_pk=world["team"].pk), {**scores, "action": "submit"})
    assert ok.status_code == 302
    review = DocumentReview.objects.get(document=world["document"])
    assert review.submitted_at is not None
    assert sorted(set(review.scores.values())) == [1, 3]  # bonus items 0/1, the rest 0/1/3/5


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
        reverse("materials:reviewers", kwargs={"slug": world["tournament"].slug}),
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
    row = DocumentReviewer.objects.get(user=reviewer, league=world["league"])
    data = {"action": "add", "review_block": block.pk, "reviewer": row.pk, "team": team.pk}
    page = client.post(_url(world, "assignments"), data, follow=True)
    assert "conflict of interest" in page.content.decode()
    assert not ReviewAssignment.objects.exists()
    client.post(_url(world, "assignments"), {**data, "confirm_conflict": "1"})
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
    profile = get_or_create_team_profile(other)
    TeamDocument.objects.create(profile=profile, config=world["config"])
    world["team"].contacts.create(email=world["reviewer"].email, kind="mentor")
    client.force_login(world["reviewer"])
    html = client.get(_url(world, "queue")).content.decode()
    assert "Bravo" in html and "Alpha" not in html


def test_rescue_documents_have_no_conflict_rules(client):
    from rescue.tests.factories import RescueReviewBlockFactory, RescueTeamDocumentFactory

    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, abbrev="RES", league_type="rescue")
    block = RescueReviewBlockFactory(league=league)
    document = RescueTeamDocumentFactory(
        profile=get_or_create_team_profile(TeamFactory(league=league)), config=block.config
    )
    reviewer = UserFactory()
    StaffGrant.objects.create(user=reviewer, tournament=tournament, role="rescue.reviewer")
    sync_reviewer_rows(tournament)
    document.profile.team.contacts.create(email=reviewer.email, kind="mentor")
    client.force_login(reviewer)
    url = reverse(
        "rescue:document_review_team",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": document.profile.team_id,
        },
    )
    assert client.get(url).status_code == 200


def test_my_materials_reviews_lists_the_materials(client, world):
    client.force_login(world["reviewer"])
    page = client.get(reverse("materials:my_reviews", kwargs={"slug": world["tournament"].slug}))
    assert page.status_code == 200 and "Team description paper" in page.content.decode()
    outsider = UserFactory()
    client.force_login(outsider)
    assert (
        client.get(
            reverse("materials:my_reviews", kwargs={"slug": world["tournament"].slug})
        ).status_code
        == 404
    )


def test_reloading_the_template_restores_the_rubric(client, world):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    sync_review_blocks(world["league"], [], config=world["config"])
    assert not world["config"].review_blocks.exists()
    url = reverse(
        "materials:config",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
        },
    )
    assert client.post(url, {"action": "load_template"}).status_code == 302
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
        TeamDocument.objects.create(
            profile=get_or_create_team_profile(team), config=world["config"]
        )
    assert count() == few


def test_a_rubric_edit_changes_only_that_league_in_that_tournament():
    """#16: the template in the repo is a starting point; each league of each event has its
    own rubric rows and scoring, so editing one never changes another."""
    from rescue.materials import ensure_material, rubric_payload
    from rescue.review import ReviewQuestion, sync_review_blocks
    from soccer.materials import load_template

    first = LeagueFactory(tournament=TournamentFactory(), abbrev="SIR", league_type="soccer")
    second = LeagueFactory(tournament=TournamentFactory(), abbrev="SIR", league_type="soccer")
    sibling = LeagueFactory(tournament=first.tournament, abbrev="SV", league_type="soccer")
    configs = [ensure_material(lg, "tdp")[0] for lg in (first, second, sibling)]
    edited, *others = configs

    payload = rubric_payload(load_template("tdp"))
    payload[0]["title"] = "Our own title"
    payload[0]["questions"][0]["title"] = "Our own question"
    sync_review_blocks(first, payload, config=edited)
    edited.scoring = {**edited.scoring, "max_points": 99}
    edited.save()

    assert edited.review_blocks.first().title == "Our own title"
    for config in others:
        config.refresh_from_db()
        assert config.review_blocks.first().title != "Our own title"
        assert not ReviewQuestion.objects.filter(
            review_block__config=config, title="Our own question"
        ).exists()
        assert config.scoring["max_points"] != 99
    # The levels stay with the edited rows too (the builder does not post them).
    assert ReviewQuestion.objects.get(title="Our own question").levels
    # And the template itself is untouched: a fresh load is the published text.
    assert load_template("tdp")["blocks"][0]["title"] != "Our own title"


# --- C-MAT-2: levels and bonus in the visual rubric builder ---------------------------------


def test_the_rubric_builder_is_seeded_with_levels_and_bonus(client, world):
    import json
    import re

    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    page = client.get(_url(world, "config")).content.decode()
    assert "data-rubric-levels" in page and "data-question-bonus" in page
    seed = json.loads(re.search(r'id="review-blocks-data"[^>]*>(.*?)</script>', page, re.S)[1])
    questions = [q for b in seed for q in b["questions"]]
    assert any(q["bonus"] for q in questions)
    assert all(q["levels"] for q in questions)


def test_saving_the_builder_payload_edits_level_points_and_bonus(client, world):
    import json

    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    page = client.get(_url(world, "config")).content.decode()
    import re

    payload = json.loads(re.search(r'id="review-blocks-data"[^>]*>(.*?)</script>', page, re.S)[1])
    plain, bonus = payload[0]["questions"][0], payload[-1]["questions"][-1]
    assert bonus["bonus"] and not plain["bonus"]
    plain["levels"][-1]["points"] = 4  # 0/1/3/5 -> 0/1/3/4
    plain["bonus"] = True  # becomes a bonus point
    plain["levels"] = [{"label": "No", "points": 0}, {"label": "Yes", "points": 1}]
    bonus["bonus"] = False
    bonus["levels"] = [{"label": "Low", "points": 0}, {"label": "High", "points": 2}]
    response = client.post(
        _url(world, "config"), {"blocks_json": json.dumps(payload), "blocks_editor": "visual"}
    )
    assert response.status_code == 302
    from rescue.review import ReviewQuestion

    saved = ReviewQuestion.objects.get(client_key=plain["client_key"])
    assert saved.bonus and [lv["points"] for lv in saved.levels] == [0, 1]
    other = ReviewQuestion.objects.get(client_key=bonus["client_key"])
    assert not other.bonus and [lv["points"] for lv in other.levels] == [0, 2]


def test_bad_levels_are_refused():
    from rescue.review import validate_review_blocks_payload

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
    assert validate_review_blocks_payload(block(levels=None, bonus=False)) == []
    assert validate_review_blocks_payload(block(levels="x"))
    assert validate_review_blocks_payload(block(levels=[{"label": "A"}]))
    dup = [{"label": "A", "points": 1}, {"label": "B", "points": 1}]
    assert validate_review_blocks_payload(block(levels=dup))
    assert validate_review_blocks_payload(block(bonus="yes"))


def _host_assignment(client, world, *, confirm=False):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    reviewer = DocumentReviewer.objects.get(user=world["reviewer"], league=world["league"])
    data = {
        "action": "add",
        "review_block": world["config"].review_blocks.first().pk,
        "reviewer": reviewer.pk,
        "team": world["team"].pk,
    }
    if confirm:
        data["confirm_conflict"] = "1"
    return host, client.post(_url(world, "assignments"), data)


def test_confirmed_conflict_assignment_remains_in_queue_with_review_action(client, world):
    world["team"].contacts.create(email=world["reviewer"].email, kind="mentor")
    other = TeamFactory(league=world["league"], name="Unconfirmed Bravo")
    other.contacts.create(email=world["reviewer"].email, kind="mentor")
    TeamDocument.objects.create(profile=get_or_create_team_profile(other), config=world["config"])
    _host_assignment(client, world, confirm=True)
    assert ReviewAssignment.objects.get().conflict_confirmed
    client.force_login(world["reviewer"])
    team_url = _url(world, "team", team_pk=world["team"].pk)
    assert client.get(team_url).status_code == 200
    response = client.get(_url(world, "queue"))
    assert response.status_code == 200
    assert world["team"].name in response.content.decode()
    assert f'href="{team_url}"' in response.content.decode()
    assert other.name not in response.content.decode()


def test_confirming_existing_assignment_persists_and_audits_only_the_change(client, world):
    _host_assignment(client, world)
    assignment = ReviewAssignment.objects.get()
    assert not assignment.conflict_confirmed
    world["team"].contacts.create(email=world["reviewer"].email, kind="mentor")
    client.force_login(world["reviewer"])
    assert client.get(_url(world, "team", team_pk=world["team"].pk)).status_code == 403
    _host_assignment(client, world)
    assignment.refresh_from_db()
    assert not assignment.conflict_confirmed
    host, response = _host_assignment(client, world, confirm=True)
    assert response.status_code == 302
    assignment.refresh_from_db()
    assert assignment.conflict_confirmed
    entries = LogEntry.objects.filter(
        content_type__model="reviewassignment",
        object_pk=str(assignment.pk),
        action=LogEntry.Action.UPDATE,
    )
    entry = entries.get()
    assert entry.actor == host
    assert entry.changes_dict["conflict_confirmed"] == ["False", "True"]
    assert entry.additional_data["conflict_confirmed"] == {"reviewer": world["reviewer"].email}
    _host_assignment(client, world, confirm=True)
    assert entries.count() == 1
    assert ReviewAssignment.objects.count() == 1
    client.force_login(world["reviewer"])
    assert client.get(_url(world, "team", team_pk=world["team"].pk)).status_code == 200


def _float_level_question(world):
    question = world["config"].review_blocks.first().questions.first()
    question.levels = [{**level, "points": float(level["points"])} for level in question.levels]
    question.save(update_fields=["levels"])
    return question


def test_rendered_integral_float_level_can_be_submitted(client, world):
    question = _float_level_question(world)
    client.force_login(world["reviewer"])
    url = _url(world, "team", team_pk=world["team"].pk)
    html = client.get(url).content.decode()
    values = re.findall(rf'name="{question.pk}" value="([^"]*)"', html)
    rendered = next(value for value in values if value and float(value) == 3)
    response = client.post(
        url, {**_scores(world, 3), str(question.pk): rendered, "action": "submit"}
    )
    assert response.status_code == 302
    assert rendered == "3"
    assert DocumentReview.objects.get(document=world["document"]).scores[str(question.pk)] == 3


def test_saved_integer_score_is_checked_for_integral_float_level(client, world):
    question = _float_level_question(world)
    DocumentReview.objects.create(
        document=world["document"], reviewer=world["reviewer"], scores={str(question.pk): 3}
    )
    client.force_login(world["reviewer"])
    html = client.get(_url(world, "team", team_pk=world["team"].pk)).content.decode()
    assert re.search(rf'name="{question.pk}" value="3" checked', html)


def test_level_picker_shows_seeded_criteria_and_escapes_custom_plain_text(client, world):
    question = world["config"].review_blocks.first().questions.first()
    criteria = [level["description"] for level in question.levels]
    client.force_login(world["reviewer"])
    url = _url(world, "team", team_pk=world["team"].pk)
    html = client.get(url).content.decode()
    for description in criteria:
        assert description in html
    question.levels[0]["description"] = '<script>alert("criteria")</script>\nRead the diagram.'
    question.save(update_fields=["levels"])
    html = client.get(url).content.decode()
    assert '<script>alert("criteria")</script>' not in html
    assert "&lt;script&gt;" in html and "Read the diagram." in html
