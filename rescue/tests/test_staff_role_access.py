"""Rescue pages under the hardcoded staff roles (committee, judge, reviewer)."""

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
from rescue.tests.factories import RescueMapFactory, RescueRunFactory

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


def test_committee_sees_every_map_including_drafts(client, stage):
    ready = RescueMapFactory(stage=stage, name="Ready one", is_finished=True)
    draft = RescueMapFactory(stage=stage, name="Secret draft", is_finished=False)
    _login(client, stage, "rescue.committee")

    listing = client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage)))
    assert listing.status_code == 200
    assert "Ready one" in listing.content.decode()
    assert "Secret draft" in listing.content.decode()

    assert client.get(_editor_url(stage, ready)).status_code == 200
    assert client.get(_editor_url(stage, draft)).status_code == 200


def test_committee_edits_runs_but_judge_is_refused(client, stage):
    run = RescueRunFactory(stage=stage)
    url = reverse("rescue:stage_run_edit", kwargs={**_kwargs(stage), "run_pk": run.pk})

    _login(client, stage, "rescue.committee")
    assert client.get(url).status_code == 200

    _login(client, stage, "rescue.judge")
    assert client.get(url).status_code == 403


def test_soccer_committee_cannot_open_rescue_maps(client, stage):
    _login(client, stage, "soccer.committee")
    assert client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage))).status_code == 403


def test_committee_run_edit_form_offers_every_schedule_field_and_map(client, stage):
    finished = RescueMapFactory(stage=stage, is_finished=True)
    draft = RescueMapFactory(stage=stage, is_finished=False)
    run = RescueRunFactory(stage=stage, map=finished)
    form = RescueRunForm(instance=run, stage=stage)
    assert set(form.fields["map"].queryset) == {finished, draft}
    assert {"field", "map"} <= set(form.fields)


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


def test_judge_has_no_rescue_pages(client, stage):
    run = RescueRunFactory(stage=stage)
    RescueMapFactory(stage=stage, is_finished=True)
    _login(client, stage, "rescue.judge")
    slug = stage.league.tournament.slug
    kwargs = _kwargs(stage)

    assert client.get(reverse("rescue:stage_maps", kwargs=kwargs)).status_code == 403
    assert client.get(reverse("rescue:fields", kwargs={"slug": slug})).status_code == 403
    assert client.get(reverse("rescue:stage_runs", kwargs=kwargs)).status_code == 403
    assert client.get(reverse("rescue:stage_schedule", kwargs=kwargs)).status_code == 403
    edit = reverse("rescue:stage_run_edit", kwargs={**kwargs, "run_pk": run.pk})
    assert client.get(edit).status_code == 403


def test_stage_map_count_includes_drafts_for_committee(client, stage):
    RescueMapFactory(stage=stage, is_finished=True)
    RescueMapFactory(stage=stage, is_finished=False)
    _login(client, stage, "rescue.committee")
    response = client.get(reverse("rescue:stage", kwargs=_kwargs(stage)))
    assert response.context["map_count"] == 2


@pytest.mark.parametrize("kind", ["line", "maze", "simulation"])
def test_judge_cannot_open_judge_screens(client, stage, kind):
    run = RescueRunFactory(stage=stage)
    _login(client, stage, "rescue.judge")
    url = reverse(f"rescue:stage_run_judge_{kind}", kwargs={**_kwargs(stage), "run_pk": run.pk})
    assert client.get(url).status_code == 403


@pytest.mark.parametrize(
    ("url_name", "method"),
    [
        ("soccer:stage_progress", "get"),
        ("soccer:advance_preview", "get"),
        ("soccer:advance_confirm", "post"),
        ("tournament:stage_next_round", "get"),
        ("tournament:stage_next_round", "post"),
        ("tournament:stage_next_round_confirm", "get"),
    ],
)
def test_soccer_only_stage_pages_404_on_rescue_stage(client, stage, url_name, method):
    _login(client, stage, "rescue.committee")
    response = getattr(client, method)(reverse(url_name, kwargs=_kwargs(stage)))
    assert response.status_code == 404
