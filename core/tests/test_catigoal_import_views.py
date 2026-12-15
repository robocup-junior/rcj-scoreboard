"""CatiGoal web import (preview -> confirm), its form, and the tournament refresh button."""

import pytest
from django.urls import reverse

from core.forms.catigoal import CatigoalImportForm
from core.models import Field, League, RegionAdmin, TeamEvent, Tournament
from core.tests.factories import TournamentFactory, UserFactory
from core.views.catigoal_import import SESSION_KEY
from soccer.catigoal.client import CatigoalError
from soccer.models import Match
from soccer.tests.catigoal_fixtures import fake_fetch, raw_feed

pytestmark = pytest.mark.django_db

TRIMMED_MATCHES = len(raw_feed("RCJE26").matches_payload["matches"])
PREVIEW_URL = "/tournaments/import-catigoal/"
CONFIRM_URL = "/tournaments/import-catigoal/confirm/"
FETCH = "core.views.catigoal_import.fetch_feed"


@pytest.fixture(autouse=True)
def patched_fetch(monkeypatch):
    monkeypatch.setattr(FETCH, fake_fetch)


@pytest.fixture
def region(client):
    """Region "germany", administered by the logged-in ``client`` user."""
    user = UserFactory()
    RegionAdmin.objects.create(user=user, region="germany")
    client.force_login(user)
    return "germany"


def _form(region, slug="RCJE26", **extra):
    data = {"slug": slug, "region": region, "points_win": 3, "points_draw": 1, "points_loss": 0}
    return {**data, "default_country": "", "timezone": "", **extra}


def _import(client, region, **extra):
    client.post(PREVIEW_URL, _form(region, **extra))
    client.post(CONFIRM_URL)
    return Tournament.objects.get(external_ref__catigoal__slug="RCJE26")


def _stash(client, **fields):
    session = client.session
    session[SESSION_KEY] = {
        "raw_slug": "RCJE26",
        "region_slug": "germany",
        "timezone": "",
        "default_country": "",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "is_public": False,
        "replace_imported": False,
        **fields,
    }
    session.save()


def _refresh_url(tournament):
    return reverse("tournament:catigoal_refresh", kwargs={"slug": tournament.slug})


def _flashed(response):
    return [m.message for m in response.context["messages"]]


def _completed(tournament):
    return Match.objects.filter(
        stage__league__tournament=tournament, is_bye=False, status=Match.Status.COMPLETED
    )


class TestForm:
    def test_region_choices_are_scoped_to_administered_regions(self):
        user = UserFactory()
        RegionAdmin.objects.create(user=user, region="germany")
        choices = CatigoalImportForm(user=user).fields["region"].choices
        assert choices == [("", "---------"), ("germany", "Germany")]
        data = {"slug": "RCJI25", "points_win": 3, "points_draw": 1, "points_loss": 0}
        assert "region" in CatigoalImportForm(data={**data, "region": "austria"}, user=user).errors
        form = CatigoalImportForm(
            data={**data, "region": "germany", "default_country": "BR"}, user=user
        )
        assert form.is_valid(), form.errors
        assert (form.cleaned_data["slug"], form.cleaned_data["default_country"]) == ("RCJI25", "BR")

    def test_region_picker_carries_timezone_suggestions(self, client):
        user = UserFactory(is_superuser=True, is_staff=True)
        client.force_login(user)
        response = client.get(PREVIEW_URL)
        assert response.context["form"].region_timezones["Europe/Berlin"] == ["germany"]
        assert b"js/tournament_create.js" in response.content
        assert b'id="region-timezones"' in response.content
        body = response.content.decode()
        assert '<select name="region"' not in body and '<select name="timezone"' not in body
        assert 'type="radio" name="region" value="germany"' in body
        assert 'type="radio" name="timezone" value=""' in body  # optional: keeps a "none" row

    def test_access_and_page(self, client):
        resp = client.get(PREVIEW_URL)
        assert resp.status_code == 302 and "login" in resp.url
        client.force_login(UserFactory())
        assert client.get(PREVIEW_URL).status_code == 403
        user = UserFactory()
        RegionAdmin.objects.create(user=user, region="usa")
        client.force_login(user)
        page = client.get(PREVIEW_URL).content.decode()
        assert "CatiGoal" in page and "anyone can view" in page


class TestPreviewConfirm:
    def test_preview_then_confirm_imports(self, client, region):
        resp = client.post(PREVIEW_URL, _form(region))
        page = resp.content.decode()
        assert resp.status_code == 200 and "Confirm import" in page
        assert "Importing results" not in page
        assert client.session[SESSION_KEY]["import_scores"] is False
        assert "<strong>Replaces:</strong>" in page
        assert "nothing that already exists here" in page
        assert "what CatiGoal publishes now" in page and "new rows added" in page

        resp = client.post(CONFIRM_URL, follow=True)
        assert resp.redirect_chain
        t = Tournament.objects.get(slug="rcje26")
        assert Match.objects.filter(stage__league__tournament=t).count() == TRIMMED_MATCHES
        assert not _completed(t).exists()
        assert SESSION_KEY not in client.session
        assert TestInterviewNotice.NOTICE not in _flashed(resp)

    def test_scores_are_imported_when_asked_and_a_refresh_remembers_it(self, client, region):
        resp = client.post(PREVIEW_URL, _form(region, import_scores="on"))
        assert "Importing results" in resp.content.decode()
        assert client.session[SESSION_KEY]["import_scores"] is True
        assert client.post(CONFIRM_URL).status_code == 302
        t = Tournament.objects.get(slug="rcje26")
        assert _completed(t).exists()
        assert t.external_ref["catigoal"]["import_scores"] is True
        _completed(t).update(status=Match.Status.SCHEDULED)
        client.post(_refresh_url(t))
        assert _completed(t).exists()

    def test_replace_confirm_text_names_updated_rows(self):
        from soccer.catigoal.plan import Action, Plan, PlannedTeam
        from soccer.catigoal.presenter import replace_confirm_text

        plan = Plan(
            teams=[
                PlannedTeam(Action.UPDATE, 1, "Team A", "U19", "DE", False, ""),
                PlannedTeam(Action.UPDATE, 2, "Team B", "U19", "DE", False, ""),
                PlannedTeam(Action.CREATE, 3, "Team C", "U19", "DE", False, ""),
            ]
        )
        text = replace_confirm_text(plan)
        assert text["replaces"].startswith("2 teams (Team A, Team B)")
        assert "overwritten" in text["replaces"]
        assert text["by"] == "what CatiGoal publishes now, and 1 new row added"

    def test_preview_requires_default_country_when_unresolvable(self, client, region):
        resp = client.post(PREVIEW_URL, _form(region, slug="RCJI25"))
        assert resp.status_code == 400
        assert "no resolvable country" in resp.content.decode()
        assert SESSION_KEY not in client.session

    def test_local_matches_hide_confirm_and_block_merge(self, client, region):
        t = _import(client, region)
        local = Match.objects.filter(stage__league__tournament=t).first()
        local.external_ref = {}
        local.save()
        resp = client.post(PREVIEW_URL, _form(region))
        assert "Confirm import" not in resp.content.decode()
        assert client.post(CONFIRM_URL).status_code == 302
        assert Match.objects.filter(stage__league__tournament=t).count() == TRIMMED_MATCHES

    def test_confirm_rechecks_region_permission(self, client):
        user = UserFactory()
        RegionAdmin.objects.create(user=user, region="austria")
        client.force_login(user)
        _stash(client)  # a stash for a region the user does not administer
        resp = client.post(CONFIRM_URL)
        assert resp.status_code == 403
        body = resp.content.decode()
        assert "Only region admins of Germany and site admins can import there." in body
        assert "ask a site admin to make your account a region admin" in body
        assert "ask an organizer of the tournament" not in body

    def test_confirm_without_session_restarts(self, client, region):
        resp = client.post(CONFIRM_URL)
        assert resp.url == PREVIEW_URL

    def test_confirm_regates_missing_timezone(self, client, region):
        _stash(client, raw_slug="RCJE2025", default_country="IT")
        assert client.post(CONFIRM_URL).url == PREVIEW_URL
        assert not Tournament.objects.exists()

    @pytest.mark.parametrize("problem", ["stale_tab", "slug_taken", "fetch_error"])
    def test_confirm_problems_restart_without_writing(self, client, region, monkeypatch, problem):
        client.post(PREVIEW_URL, _form(region))
        preview_slug = "RCJI25" if problem == "stale_tab" else "RCJE26"
        if problem == "slug_taken":
            TournamentFactory(slug="rcje26")
        if problem == "fetch_error":
            monkeypatch.setattr(FETCH, _fail_fetch)
        resp = client.post(CONFIRM_URL, {"preview_slug": preview_slug})
        assert resp.url == PREVIEW_URL
        assert not Tournament.objects.filter(external_ref__catigoal__slug="RCJE26").exists()

    def test_confirm_reports_a_field_restricted_after_the_preview(
        self, client, region, monkeypatch
    ):
        t = _import(client, region)
        match = Match.objects.get(stage__league__tournament=t, sequence=1)
        pitch = Field.objects.get(tournament=t, name="Field 5 (1vs1 Standard Kit)")

        def move_first(payload):
            row = next(r for r in payload["matches"] if r["number"] == 1)
            row.update(pitch=pitch.name, last_published="2099-01-01T10:00:00")

        changed = raw_feed("RCJE26", edit_matches=move_first)
        monkeypatch.setattr(FETCH, lambda slug, **kwargs: changed)
        preview = client.post(PREVIEW_URL, _form(region)).content.decode()
        assert "imported without a field" not in preview
        # Restricted after the preview: confirm's own plan unsets the field.
        pitch.leagues.set(
            [League.objects.filter(tournament=t).exclude(pk=match.stage.league_id)[0]]
        )
        resp = client.post(CONFIRM_URL, follow=True)
        flashed = [m.message for m in resp.context["messages"]]
        assert any("Match 1 " in m and "imported without a field" in m for m in flashed)
        match.refresh_from_db()
        assert match.field_id is None


def _fail_fetch(slug, **kwargs):
    raise CatigoalError("upstream down")


class TestInterviewNotice:
    """C-PUB-3: interviews arrive as internal drafts, and the import says so."""

    NOTICE = "Imported interviews are internal. Check them, then publish them by hand."

    def test_an_import_with_interviews_shows_the_info_message(self, client, region, monkeypatch):
        feed = raw_feed("RCJI25")
        monkeypatch.setattr(FETCH, lambda slug, **kwargs: feed)
        client.post(PREVIEW_URL, _form(region, slug="RCJI25", default_country="BR"))
        resp = client.post(CONFIRM_URL, follow=True)
        assert self.NOTICE in _flashed(resp)
        assert TeamEvent.objects.filter(kind="interview").exists()

    def test_the_import_lists_the_rooms_its_entries_added(self, client, region, monkeypatch):
        feed = raw_feed("RCJI25")
        monkeypatch.setattr(FETCH, lambda slug, **kwargs: feed)
        client.post(PREVIEW_URL, _form(region, slug="RCJI25", default_country="BR"))
        resp = client.post(CONFIRM_URL, follow=True)
        rooms = list(
            Field.objects.filter(group=Field.Group.ROOM)
            .order_by("pk")
            .values_list("name", flat=True)
        )
        assert rooms
        noun = "location" if len(rooms) == 1 else "locations"
        assert any(
            f"Added {len(rooms)} new {noun}: {', '.join(rooms)}." in m for m in _flashed(resp)
        )


class TestRefresh:
    def test_refresh_is_idempotent_and_picks_up_changes(self, client, region, monkeypatch):
        t = _import(client, region)
        dashboard = reverse("tournament:dashboard", kwargs={"slug": t.slug})
        page = client.get(dashboard).content.decode()
        assert "Refresh from CatiGoal" in page and _refresh_url(t) in page

        assert client.post(_refresh_url(t)).url == dashboard
        assert Match.objects.filter(stage__league__tournament=t).count() == TRIMMED_MATCHES

        def republish_first(payload):
            row = next(r for r in payload["matches"] if r["number"] == 1)
            row.update(start="2099-01-01T09:00:00", last_published="2099-01-01T10:00:00")

        changed = raw_feed("RCJE26", edit_matches=republish_first)
        monkeypatch.setattr(FETCH, lambda slug, **kwargs: changed)
        assert client.post(_refresh_url(t)).status_code == 302
        match = Match.objects.get(stage__league__tournament=t, sequence=1)
        assert match.scheduled_start.year == 2099

    def test_refresh_reports_a_field_the_league_may_not_use(self, client, region, monkeypatch):
        t = _import(client, region)
        match = Match.objects.get(stage__league__tournament=t, sequence=1)
        pitch = Field.objects.get(tournament=t, name="Field 5 (1vs1 Standard Kit)")
        pitch.leagues.set(
            [League.objects.filter(tournament=t).exclude(pk=match.stage.league_id)[0]]
        )

        def move_first(payload):
            row = next(r for r in payload["matches"] if r["number"] == 1)
            row.update(pitch=pitch.name, last_published="2099-01-01T10:00:00")

        changed = raw_feed("RCJE26", edit_matches=move_first)
        monkeypatch.setattr(FETCH, lambda slug, **kwargs: changed)
        resp = client.post(_refresh_url(t), follow=True)
        flashed = [m.message for m in resp.context["messages"]]
        assert any("Match 1 " in m and "imported without a field" in m for m in flashed)
        match.refresh_from_db()
        assert match.field_id is None

    def test_refresh_of_a_hand_built_tournament_is_refused(self, client, region):
        t = TournamentFactory(region=region)
        dashboard = reverse("tournament:dashboard", kwargs={"slug": t.slug})
        assert "Refresh from CatiGoal" not in client.get(dashboard).content.decode()
        assert client.post(_refresh_url(t)).url == dashboard
