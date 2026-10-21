"""Rescue pages under the hardcoded staff roles (field builder, map designer, judge)."""

import pytest
from django.urls import reverse

from core.models import League, StaffGrant
from core.roles import REVIEWER_ROLE
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.documents import RescueDocumentReviewer, sync_reviewer_rows
from rescue.forms import RescueRunForm
from rescue.tests.factories import RescueFieldFactory, RescueMapFactory, RescueRunFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def stage():
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )


def _login(client, stage, role):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=stage.league.tournament, role=role)
    client.force_login(user)


def _kwargs(stage):
    return {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}


def _editor_url(stage, map_):
    return reverse("rescue:stage_map_editor", kwargs={**_kwargs(stage), "map_pk": map_.pk})


def test_field_builder_reads_finished_maps_only(client, stage):
    ready = RescueMapFactory(stage=stage, name="Ready one", is_finished=True)
    draft = RescueMapFactory(stage=stage, name="Secret draft", is_finished=False)
    _login(client, stage, "rescue.field_builder")

    listing = client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage)))
    assert listing.status_code == 200
    assert "Ready one" in listing.content.decode()
    assert "Secret draft" not in listing.content.decode()

    assert client.get(_editor_url(stage, ready)).status_code == 200
    assert client.get(_editor_url(stage, draft)).status_code == 404
    assert client.post(_editor_url(stage, ready), {}).status_code == 403


def test_map_designer_opens_drafts(client, stage):
    draft = RescueMapFactory(stage=stage, is_finished=False)
    _login(client, stage, "rescue.map_designer")
    assert client.get(_editor_url(stage, draft)).status_code == 200


def test_judge_scores_but_field_builder_does_not(client, stage):
    run = RescueRunFactory(stage=stage)
    url = reverse("rescue:stage_run_edit", kwargs={**_kwargs(stage), "run_pk": run.pk})

    _login(client, stage, "rescue.judge")
    assert client.get(url).status_code == 200

    _login(client, stage, "rescue.field_builder")
    assert client.get(url).status_code == 403


def test_soccer_committee_cannot_open_rescue_maps(client, stage):
    _login(client, stage, "soccer.committee")
    assert client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage))).status_code == 403


def test_judge_run_edit_cannot_reschedule_or_use_draft_maps(client, stage):
    draft = RescueMapFactory(stage=stage, name="Secret draft", is_finished=False)
    run = RescueRunFactory(stage=stage)
    original = (run.team_id, run.round_id, run.field_id, run.map_id)
    other_field = RescueFieldFactory(tournament=stage.league.tournament)
    _login(client, stage, "rescue.judge")
    url = reverse("rescue:stage_run_edit", kwargs={**_kwargs(stage), "run_pk": run.pk})

    page = client.get(url)
    assert page.status_code == 200
    assert set(page.context["form"].fields) == {
        "normalization_group",
        "status",
        "score",
        "time_seconds",
        "adjustment",
        "comment",
    }
    assert "Secret draft" not in page.content.decode()

    response = client.post(
        url,
        {
            "version": page.context["run_version"],
            "field": other_field.pk,
            "map": draft.pk,
            "status": "scored",
            "score": "12",
            "normalization_group": "",
            "time_seconds": "30",
            "adjustment": "0",
        },
    )
    assert response.status_code == 302
    run.refresh_from_db()
    assert (run.team_id, run.round_id, run.field_id, run.map_id) == original
    assert run.score == 12


def test_run_edit_map_choices_hide_drafts_without_view_drafts(stage):
    finished = RescueMapFactory(stage=stage, is_finished=True)
    draft = RescueMapFactory(stage=stage, is_finished=False)
    run = RescueRunFactory(stage=stage, map=finished)
    hidden = RescueRunForm(instance=run, stage=stage, can_view_draft_maps=False)
    assert list(hidden.fields["map"].queryset) == [finished]
    shown = RescueRunForm(instance=run, stage=stage)
    assert set(shown.fields["map"].queryset) == {finished, draft}


def test_schedule_page_hides_draft_map_names_from_judges(client, stage):
    RescueMapFactory(stage=stage, name="Ready one", is_finished=True)
    RescueMapFactory(stage=stage, name="Secret draft", is_finished=False)
    _login(client, stage, "rescue.judge")
    response = client.get(reverse("rescue:stage_schedule", kwargs=_kwargs(stage)))
    assert response.status_code == 200
    assert response.context["map_names"] == ["Ready one"]
    assert "Secret draft" not in response.content.decode()


def test_reviewer_rows_mirror_grants_and_revoke_only_mirrored(stage):
    tournament = stage.league.tournament
    mirrored, manual = UserFactory(), UserFactory()
    other = LeagueFactory(tournament=tournament, abbrev="RM", league_type=League.Type.RESCUE)
    RescueDocumentReviewer.objects.create(user=manual, league=stage.league)

    sync_reviewer_rows(tournament)  # no grants: nothing happens
    assert not RescueDocumentReviewer.objects.filter(user=mirrored).exists()

    for user in (mirrored, manual):
        StaffGrant.objects.create(user=user, tournament=tournament, role=REVIEWER_ROLE)
    sync_reviewer_rows(tournament)
    sync_reviewer_rows(tournament)  # idempotent
    assert RescueDocumentReviewer.objects.filter(user=mirrored, via_grant=True).count() == 2
    assert RescueDocumentReviewer.objects.get(user=manual, league=stage.league).via_grant is False
    assert RescueDocumentReviewer.objects.get(user=manual, league=other).via_grant is True

    for user in (mirrored, manual):
        grant = StaffGrant.objects.get(user=user, tournament=tournament, role=REVIEWER_ROLE)
        grant.delete()
        sync_reviewer_rows(tournament, revoked=grant)
    assert not RescueDocumentReviewer.objects.filter(user=mirrored).exists()
    assert list(RescueDocumentReviewer.objects.filter(user=manual)) == [
        RescueDocumentReviewer.objects.get(user=manual, league=stage.league)
    ]


def test_reviewers_page_never_removes_grant_covered_reviewers(client, stage):
    tournament = stage.league.tournament
    covered = UserFactory()
    StaffGrant.objects.create(user=covered, tournament=tournament, role=REVIEWER_ROLE)
    sync_reviewer_rows(tournament)
    _login(client, stage, "rescue.committee")
    url = reverse(
        "rescue:document_reviewers",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev},
    )

    html = client.get(url).content.decode()
    assert "via Users &amp; roles" in html
    assert f'id="reviewer-{covered.pk}"' in html
    box = html[html.index(f'id="reviewer-{covered.pk}"') :].split(">")[0]
    assert "checked" in box and "disabled" in box

    assert client.post(url, {}).status_code == 302
    assert RescueDocumentReviewer.objects.filter(user=covered, league=stage.league).exists()


def test_judge_has_no_map_or_field_pages(client, stage):
    RescueMapFactory(stage=stage, is_finished=True)
    _login(client, stage, "rescue.judge")
    slug = stage.league.tournament.slug

    assert client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage))).status_code == 403
    assert client.get(reverse("rescue:fields", kwargs={"slug": slug})).status_code == 403
    assert client.get(reverse("rescue:stage_runs", kwargs=_kwargs(stage))).status_code == 200


def test_stage_map_count_hides_drafts_from_field_builders(client, stage):
    RescueMapFactory(stage=stage, is_finished=True)
    RescueMapFactory(stage=stage, is_finished=False)
    _login(client, stage, "rescue.field_builder")
    response = client.get(reverse("rescue:stage", kwargs=_kwargs(stage)))
    assert response.context["map_count"] == 1
