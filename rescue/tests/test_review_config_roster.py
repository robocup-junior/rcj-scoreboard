"""Tests for the review-rubric config builder (RescueReviewConfigView) and
the referee-extended reviewer roster (RescueDocumentReviewerListView), both
in rescue/review.py.

Scope: view-layer behaviour only (GET seeding, POST validation/persistence,
role gating, and the roster's Referee-model coupling). Model-level
validate_review_blocks_payload/sync_review_blocks coverage lives in
rescue/tests/test_review.py; this file exercises them only through the
views that call them.
"""

import html
import json
from decimal import Decimal

import pytest
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import (
    RegionAdminFactory,
    TournamentFactory,
    UserFactory,
)
from rescue.models import RescueDocumentReviewer, RescueReviewBlock
from rescue.tests.factories import (
    RescueDocumentReviewerFactory,
    RescueReviewBlockFactory,
    RescueReviewQuestionFactory,
)
from rescue.tests.test_views import _member, _rescue_league, _staff
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _review_config_url(tournament, league):
    return reverse(
        "rescue:document_review_config",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def _reviewers_url(tournament, league):
    return reverse(
        "rescue:document_reviewers", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )


def _valid_payload():
    return [
        {
            "client_key": "b1",
            "title": "Presentation",
            "weight": 2,
            "questions": [
                {
                    "client_key": "q1",
                    "title": "Clarity",
                    "description": "<p>How clear was it?</p>",
                    "scale_least": 1,
                    "scale_most": 6,
                    "required": True,
                }
            ],
        }
    ]


# ---------------------------------------------------------------------------
# RescueReviewConfigView: GET seeding
# ---------------------------------------------------------------------------


def test_review_config_get_seeds_context_from_existing_blocks_and_questions(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    block = RescueReviewBlockFactory(
        league=league, client_key="b1", title="Block One", weight=Decimal("2.50")
    )
    RescueReviewQuestionFactory(
        review_block=block,
        client_key="q1",
        title="Q1",
        description="desc",
        scale_least=1,
        scale_most=6,
        required=True,
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 200
    assert resp.context["seed"] == [
        {
            "client_key": "b1",
            "title": "Block One",
            "weight": 2.5,
            "questions": [
                {
                    "client_key": "q1",
                    "title": "Q1",
                    "description": "desc",
                    "scale_least": 1,
                    "scale_most": 6,
                    "required": True,
                }
            ],
        }
    ]
    assert resp.context["errors"] == []


def test_review_config_get_seed_empty_when_no_blocks_exist(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 200
    assert resp.context["seed"] == []


# ---------------------------------------------------------------------------
# RescueReviewConfigView: POST
# ---------------------------------------------------------------------------


def test_review_config_post_valid_json_saves_and_redirects(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _review_config_url(tournament, league), {"blocks_json": json.dumps(_valid_payload())}
    )
    assert resp.status_code in (302, 303)
    assert resp["Location"] == _review_config_url(tournament, league)

    block = RescueReviewBlock.objects.get(league=league, client_key="b1")
    assert block.title == "Presentation"
    assert block.weight == Decimal("2")
    question = block.questions.get(client_key="q1")
    assert question.title == "Clarity"
    assert question.scale_least == 1
    assert question.scale_most == 6


def test_review_config_post_valid_json_removes_blocks_missing_from_payload(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueReviewBlockFactory(league=league, client_key="stale", title="Stale block")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _review_config_url(tournament, league), {"blocks_json": json.dumps(_valid_payload())}
    )
    assert resp.status_code in (302, 303)
    assert not RescueReviewBlock.objects.filter(league=league, client_key="stale").exists()
    assert RescueReviewBlock.objects.filter(league=league, client_key="b1").exists()


def test_review_config_post_invalid_json_rerenders_with_invalid_json_error(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_review_config_url(tournament, league), {"blocks_json": "{not valid json"})
    assert resp.status_code == 400
    errors = resp.context["errors"]
    assert any("Invalid JSON" in error for error in errors)
    assert b"data-error-summary" in resp.content
    assert not RescueReviewBlock.objects.filter(league=league).exists()


def test_review_config_post_invalid_shape_rerenders_with_validation_errors(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    payload = [{"title": "Missing client_key", "questions": []}]
    resp = client.post(_review_config_url(tournament, league), {"blocks_json": json.dumps(payload)})
    assert resp.status_code == 400
    errors = resp.context["errors"]
    assert errors
    assert any("client_key" in error for error in errors)
    assert not RescueReviewBlock.objects.filter(league=league).exists()


def _saved_review_block(league):
    block = RescueReviewBlockFactory(league=league, client_key="saved", title="Saved block")
    RescueReviewQuestionFactory(review_block=block, client_key="sq", title="Saved question")


def test_review_config_failed_save_reseeds_builder_with_submitted_blocks(client):
    """A failed save keeps the host's unsaved edits in the builder instead
    of reseeding it from the saved rows (same idea as the document config)."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _saved_review_block(league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    payload = _valid_payload()
    payload.append({"client_key": "b2", "title": "", "weight": 1, "questions": []})

    resp = client.post(_review_config_url(tournament, league), {"blocks_json": json.dumps(payload)})

    assert resp.status_code == 400
    assert resp.context["seed"] == payload
    assert b"data-start-json" not in resp.content


@pytest.mark.parametrize(
    "blocks_json",
    ["[", "{}", "[null]", '[{"client_key": "b", "title": "B", "questions": "x"}]'],
    ids=["unparseable", "not-a-list", "null-block", "questions-not-a-list"],
)
def test_review_config_failed_save_builder_cannot_load_reopens_raw_json(client, blocks_json):
    """JSON the builder cannot load keeps the saved seed and reopens the
    submitted text in the raw editor, so saving again does not write ``[]``."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _saved_review_block(league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_review_config_url(tournament, league), {"blocks_json": blocks_json})

    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    assert b"data-start-json" in resp.content
    textarea = resp.content.decode().split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]
    assert html.unescape(textarea) == "\n" + blocks_json


def test_review_config_failed_raw_editor_save_stays_in_raw_editor(client):
    """The builder keeps only the keys it models, so a failed save from the
    raw editor reopens there with the exact text."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    _saved_review_block(league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    payload = _valid_payload()
    payload[0]["title"] = ""
    payload[0]["note"] = "only in raw JSON"
    blocks_json = json.dumps(payload, indent=2)

    resp = client.post(
        _review_config_url(tournament, league),
        {"blocks_json": blocks_json, "blocks_editor": "json"},
    )

    assert resp.status_code == 400
    assert [block["client_key"] for block in resp.context["seed"]] == ["saved"]
    assert b"data-start-json" in resp.content
    textarea = resp.content.decode().split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]
    assert html.unescape(textarea) == "\n" + blocks_json


def test_review_config_judge_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_staff(tournament, "rescue.judge"))

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 403


def test_review_config_judge_forbidden_post(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_staff(tournament, "rescue.judge"))

    resp = client.post(
        _review_config_url(tournament, league), {"blocks_json": json.dumps(_valid_payload())}
    )
    assert resp.status_code == 403
    assert not RescueReviewBlock.objects.filter(league=league).exists()


def test_review_config_anonymous_get_denied(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)

    resp = client.get(_review_config_url(tournament, league))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# RescueDocumentReviewerListView: referee coupling
# ---------------------------------------------------------------------------


def test_reviewer_roster_referee_with_eligibility_and_account_appears_with_referee_label(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    referee_user = UserFactory()
    referee = RefereeFactory(tournament=tournament, user=referee_user)
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    client.force_login(host_user)

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 200
    roster_by_user = {row["user"]: row for row in resp.context["roster"]}

    referee_row = roster_by_user[referee_user]
    assert "Referee" in referee_row["role_label"]
    assert referee_row["reviewer"] is None


def test_reviewer_roster_referee_can_be_toggled_to_reviewer(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    referee_user = UserFactory()
    referee = RefereeFactory(tournament=tournament, user=referee_user)
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    client.force_login(host_user)

    resp = client.post(_reviewers_url(tournament, league), {"reviewer": [str(referee_user.pk)]})
    assert resp.status_code in (302, 303)
    assert RescueDocumentReviewer.objects.filter(user=referee_user, league=league).exists()


def test_reviewer_roster_adds_no_deactivated_account_but_still_removes_one(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    gone = UserFactory(is_active=False)
    RefereeFactory(tournament=tournament, user=gone)
    gone_reviewer = UserFactory(is_active=False)
    RefereeFactory(tournament=tournament, user=gone_reviewer)
    RescueDocumentReviewerFactory(league=league, user=gone_reviewer)
    client.force_login(host_user)

    client.post(_reviewers_url(tournament, league), {"reviewer": [str(gone.pk)]})

    assert not RescueDocumentReviewer.objects.filter(league=league).exists()


def test_reviewer_roster_offers_inherited_admins_and_rescue_role_holders(client):
    """The creator is often a region admin with no membership row (#247)."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    region_admin = RegionAdminFactory(region=tournament.region).user
    judge = UserFactory()
    StaffGrant.objects.create(user=judge, tournament=tournament, role="rescue.judge")
    soccer_keeper = UserFactory()
    StaffGrant.objects.create(user=soccer_keeper, tournament=tournament, role="soccer.scorekeeper")
    client.force_login(host_user)

    roster = client.get(_reviewers_url(tournament, league)).context["roster"]
    labels = {row["user"]: row["role_label"] for row in roster}
    assert labels[region_admin] == "Region admin"
    assert labels[judge] == "Rescue judge"
    assert soccer_keeper not in labels

    client.post(_reviewers_url(tournament, league), {"reviewer": [str(region_admin.pk)]})
    assert RescueDocumentReviewer.objects.filter(user=region_admin, league=league).exists()


def test_reviewer_roster_includes_referee_without_any_league_eligibility(client):
    """The roster's referee pool is every ``Referee`` with a linked account
    in the tournament -- eligibility no longer gates it at all, not merely
    loosened to "eligible for some league"."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    referee_user = UserFactory()
    RefereeFactory(tournament=tournament, user=referee_user)  # no eligibility rows at all
    client.force_login(host_user)

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 200
    roster_by_user = {row["user"]: row for row in resp.context["roster"]}
    referee_row = roster_by_user[referee_user]
    assert "Referee" in referee_row["role_label"]


def test_reviewer_roster_referee_without_account_listed_as_unlinked_not_in_roster(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    referee = RefereeFactory(tournament=tournament, user=None)
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    client.force_login(host_user)

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 200
    assert list(resp.context["unlinked_referees"]) == [referee]
    # Only the logged-in host's own membership row shows up in the roster --
    # the userless referee must not contribute a row there.
    assert len(resp.context["roster"]) == 1
    assert resp.context["roster"][0]["user"] == host_user


def test_reviewer_roster_combines_staff_and_referee_roles_for_same_user(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    combined_user = _staff(tournament, "rescue.judge")
    referee = RefereeFactory(tournament=tournament, user=combined_user)
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    client.force_login(host_user)

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 200
    matching_rows = [row for row in resp.context["roster"] if row["user"] == combined_user]
    assert len(matching_rows) == 1
    role_label = matching_rows[0]["role_label"]
    assert "Referee" in role_label
    assert "Rescue judge" in role_label


# ---------------------------------------------------------------------------
# RescueDocumentReviewerListView: checkbox-sync POST semantics
# ---------------------------------------------------------------------------


def test_reviewer_roster_checkbox_sync_updates_exact_set_in_one_post(client):
    """POSTing one ``reviewer`` list diff-syncs the whole league roster in a
    single request: a newly checked candidate is granted, a previously
    granted candidate omitted from the list is revoked, a previously
    granted candidate that's still checked is left untouched (same row,
    not deleted+recreated), and a pk outside the candidate pool entirely
    is silently ignored -- no per-candidate round trip required."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)

    # Referee-with-account candidate, granted beforehand, omitted from this
    # POST's checked list -> must be revoked.
    referee_user = UserFactory()
    RefereeFactory(tournament=tournament, user=referee_user)
    referee_grant = RescueDocumentReviewerFactory(league=league, user=referee_user)

    # Already-granted external reviewer (no membership, no referee row),
    # checked again in this POST -> must be left alone (same row).
    external_user = UserFactory()
    external_grant = RescueDocumentReviewerFactory(league=league, user=external_user)

    # Not a candidate at all -- must be ignored even though it's checked.
    outsider = UserFactory()

    client.force_login(host_user)
    resp = client.post(
        _reviewers_url(tournament, league),
        {"reviewer": [str(host_user.pk), str(external_user.pk), str(outsider.pk)]},
    )
    assert resp.status_code in (302, 303)

    granted_user_ids = set(
        RescueDocumentReviewer.objects.filter(league=league).values_list("user_id", flat=True)
    )
    assert granted_user_ids == {host_user.id, external_user.id}
    assert not RescueDocumentReviewer.objects.filter(pk=referee_grant.pk).exists()
    assert RescueDocumentReviewer.objects.filter(pk=external_grant.pk).exists()
    assert not RescueDocumentReviewer.objects.filter(user=outsider, league=league).exists()
