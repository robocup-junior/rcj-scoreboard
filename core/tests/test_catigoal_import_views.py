import pytest
from django.urls import reverse

from core.models import RegionAdmin, Tournament
from core.tests.factories import RegionFactory, TournamentFactory, UserFactory
from soccer.catigoal.client import RawFeed
from soccer.models import Match
from soccer.tests.catigoal_fixtures import load_payload

PREVIEW_URL = "/tournaments/import-catigoal/"
CONFIRM_URL = "/tournaments/import-catigoal/confirm/"


def _refresh_url(slug):
    return reverse("tournament:catigoal_refresh", kwargs={"slug": slug})


def _import_rcje26(client, region):
    """Drive the preview->confirm flow to land an imported RCJE26 tournament."""
    client.post(
        PREVIEW_URL,
        data={
            "slug": "RCJE26",
            "region": region.pk,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "default_country": "",
            "timezone": "",
        },
    )
    client.post(CONFIRM_URL)
    return Tournament.objects.get(slug="rcje26")


@pytest.fixture
def patched_fetch(monkeypatch):
    def fake_fetch(slug, **kwargs):
        return RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=load_payload(slug, "matches"),
            leagues_payload=load_payload(slug, "leagues"),
        )

    monkeypatch.setattr("core.views.catigoal_import.fetch_feed", fake_fetch)


def _region_admin(client, slug="europe"):
    u = UserFactory()
    r = RegionFactory(slug=slug)
    RegionAdmin.objects.create(user=u, region=r)
    client.force_login(u)
    return u, r


@pytest.mark.django_db
def test_anon_redirected_to_login(client):
    resp = client.get(PREVIEW_URL)
    assert resp.status_code == 302
    assert "login" in resp.url


@pytest.mark.django_db
def test_authenticated_non_region_admin_forbidden(client):
    client.force_login(UserFactory())
    assert client.get(PREVIEW_URL).status_code == 403


@pytest.mark.django_db
def test_region_admin_sees_form(client):
    _region_admin(client)
    resp = client.get(PREVIEW_URL)
    assert resp.status_code == 200
    assert b"CatiGoal" in resp.content


@pytest.mark.django_db
def test_import_form_explains_is_public(client):
    # Issue #103: the "is public" choice carries help text on the form.
    _region_admin(client)
    resp = client.get(PREVIEW_URL)
    assert b"anyone can view" in resp.content


@pytest.mark.django_db
def test_preview_then_confirm_creates_tournament(client, patched_fetch):
    _u, r = _region_admin(client)
    resp = client.post(
        PREVIEW_URL,
        data={
            "slug": "RCJE26",
            "region": r.pk,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "default_country": "",
            "timezone": "",
        },
    )
    assert resp.status_code == 200
    assert b"Confirm import" in resp.content
    assert "catigoal_import" in client.session

    resp2 = client.post(CONFIRM_URL)
    assert resp2.status_code == 302
    t = Tournament.objects.get(slug="rcje26")
    assert Match.objects.filter(stage__league__tournament=t).count() == 140
    assert "catigoal_import" not in client.session


@pytest.mark.django_db
def test_preview_then_confirm_imports_scores(client, patched_fetch):
    # Ticking "Import scores" flows through preview -> stash -> confirm and
    # commits completed results, not empty fixtures.
    _u, r = _region_admin(client)
    resp = client.post(
        PREVIEW_URL,
        data={
            "slug": "RCJE26",
            "region": r.pk,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "default_country": "",
            "timezone": "",
            "import_scores": "on",
        },
    )
    assert resp.status_code == 200
    assert b"Importing results" in resp.content
    assert client.session["catigoal_import"]["import_scores"] is True

    assert client.post(CONFIRM_URL).status_code == 302
    t = Tournament.objects.get(slug="rcje26")
    assert Match.objects.filter(
        stage__league__tournament=t, is_bye=False, status=Match.Status.COMPLETED
    ).exists()


@pytest.mark.django_db
def test_preview_requires_default_country_for_rcji25(client, patched_fetch):
    _u, r = _region_admin(client)
    resp = client.post(
        PREVIEW_URL,
        data={
            "slug": "RCJI25",
            "region": r.pk,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "default_country": "",
            "timezone": "",
        },
    )
    assert resp.status_code == 200
    assert b"no resolvable country" in resp.content
    assert "catigoal_import" not in client.session


@pytest.mark.django_db
def test_confirm_without_session_redirects(client):
    _region_admin(client)
    resp = client.post(CONFIRM_URL)
    assert resp.status_code == 302  # back to the form with an error message


@pytest.mark.django_db
def test_confirm_rechecks_region_permission(client):
    # User administers "other" (so the dispatch mixin passes) but the stash
    # targets "europe" — confirm must re-verify and refuse (no IDOR via stash).
    from core.views.catigoal_import import SESSION_KEY

    u = UserFactory()
    RegionFactory(slug="europe")
    other = RegionFactory(slug="other")
    RegionAdmin.objects.create(user=u, region=other)
    client.force_login(u)
    s = client.session
    s[SESSION_KEY] = {
        "raw_slug": "RCJE26",
        "region_slug": "europe",
        "timezone": "",
        "default_country": "",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "is_public": False,
        "replace_imported": False,
    }
    s.save()
    assert client.post(CONFIRM_URL).status_code == 403


@pytest.mark.django_db
def test_non_catigoal_matches_block_confirm_and_hide_button(client, patched_fetch):
    # Import once, then make one match look "local" (no CatiGoal key). The merge
    # guard must hide the preview Confirm button AND block confirm, writing nothing.
    _u, r = _region_admin(client)
    form = {
        "slug": "RCJE26",
        "region": r.pk,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "default_country": "",
        "timezone": "",
    }
    client.post(PREVIEW_URL, data=form)
    client.post(CONFIRM_URL)

    t = Tournament.objects.get(slug="rcje26")
    m = Match.objects.filter(stage__league__tournament=t).first()
    m.external_ref = {}
    m.save()
    n_before = Match.objects.filter(stage__league__tournament=t).count()

    resp = client.post(PREVIEW_URL, data=form)
    assert resp.status_code == 200
    assert b"Confirm import" not in resp.content  # needs_replace_ack hides it

    resp2 = client.post(CONFIRM_URL)
    assert resp2.status_code == 302  # blocked, redirected with an error
    assert Match.objects.filter(stage__league__tournament=t).count() == n_before


@pytest.mark.django_db
def test_confirm_reapplies_timezone_guard(client, patched_fetch):
    # A stash for a feed with no timezone (RCJE2025) and no override must be
    # re-gated at confirm, not committed (the feed is re-fetched there).
    from core.views.catigoal_import import SESSION_KEY

    _u, _r = _region_admin(client)
    s = client.session
    s[SESSION_KEY] = {
        "raw_slug": "RCJE2025",
        "region_slug": "europe",
        "timezone": "",
        "default_country": "IT",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "is_public": False,
        "replace_imported": False,
    }
    s.save()
    resp = client.post(CONFIRM_URL)
    assert resp.status_code == 302
    assert not Tournament.objects.filter(slug="rcje2025").exists()


@pytest.mark.django_db
def test_confirm_redirects_to_renamed_slug(client, patched_fetch):
    # After a local rename, the committer resolves by CatiGoal identity; the
    # success redirect must target the persisted slug, not the raw code.
    _u, r = _region_admin(client)
    form = {
        "slug": "RCJE26",
        "region": r.pk,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "default_country": "",
        "timezone": "",
    }
    client.post(PREVIEW_URL, data=form)
    client.post(CONFIRM_URL)
    t = Tournament.objects.get(slug="rcje26")
    t.slug = "vienna-2026"
    t.save()
    client.post(PREVIEW_URL, data=form)
    resp = client.post(CONFIRM_URL)
    assert resp.status_code == 302
    assert "vienna-2026" in resp.url
    assert "rcje26" not in resp.url


@pytest.mark.django_db
def test_confirm_rejects_stale_preview_slug(client, patched_fetch):
    # Stash is for RCJE26; confirming from a stale tab that posts a different
    # preview_slug must be rejected (no wrong-tournament import).
    _u, r = _region_admin(client)
    form = {
        "slug": "RCJE26",
        "region": r.pk,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "default_country": "",
        "timezone": "",
    }
    client.post(PREVIEW_URL, data=form)
    resp = client.post(CONFIRM_URL, data={"preview_slug": "RCJI25"})
    assert resp.status_code == 302
    assert not Tournament.objects.filter(slug="rcje26").exists()


@pytest.mark.django_db
def test_confirm_import_conflict_flashes_and_redirects(client, patched_fetch):
    # A foreign tournament grabs the slug between preview and confirm ->
    # ImportConflict -> flash + redirect, nothing committed.
    from core.tests.factories import TournamentFactory

    _u, r = _region_admin(client)
    form = {
        "slug": "RCJE26",
        "region": r.pk,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "default_country": "",
        "timezone": "",
    }
    client.post(PREVIEW_URL, data=form)
    TournamentFactory(slug="rcje26")  # foreign, no CatiGoal identity
    resp = client.post(CONFIRM_URL, data={"preview_slug": "RCJE26"})
    assert resp.status_code == 302
    assert not Tournament.objects.filter(external_ref__catigoal__slug="RCJE26").exists()


@pytest.mark.django_db
def test_confirm_fetch_error_flashes_and_redirects(client, patched_fetch, monkeypatch):
    from soccer.catigoal.client import CatigoalError

    _u, r = _region_admin(client)
    form = {
        "slug": "RCJE26",
        "region": r.pk,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "default_country": "",
        "timezone": "",
    }
    client.post(PREVIEW_URL, data=form)  # stash set with the working fetch

    def boom(*args, **kwargs):
        raise CatigoalError("upstream down")

    monkeypatch.setattr("core.views.catigoal_import.fetch_feed", boom)
    resp = client.post(CONFIRM_URL, data={"preview_slug": "RCJE26"})
    assert resp.status_code == 302
    assert not Tournament.objects.filter(slug="rcje26").exists()


# ---------------------------------------------------------------------------
# Refresh-from-CatiGoal button (TournamentCatigoalRefreshView)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_refresh_resyncs_imported_tournament(client, patched_fetch):
    _u, r = _region_admin(client)
    t = _import_rcje26(client, r)
    n_matches = Match.objects.filter(stage__league__tournament=t).count()
    assert n_matches == 140

    resp = client.post(_refresh_url(t.slug))
    assert resp.status_code == 302
    assert resp.url == f"/t/{t.slug}/"
    # Idempotent: an unchanged feed adds nothing and removes nothing.
    assert Match.objects.filter(stage__league__tournament=t).count() == n_matches


@pytest.mark.django_db
def test_refresh_picks_up_changed_feed_rows(client, patched_fetch, monkeypatch):
    # A re-published row (advanced last_published) is synced by the refresh.
    import copy

    _u, r = _region_admin(client)
    t = _import_rcje26(client, r)
    m = Match.objects.get(stage__league__tournament=t, sequence=1)
    old_start = m.scheduled_start

    payload = copy.deepcopy(load_payload("RCJE26", "matches"))
    for row in payload["matches"]:
        if row["number"] == 1:
            row["start"] = "2099-01-01T09:00:00"
            row["last_published"] = "2099-01-01T10:00:00"

    def changed_fetch(slug, **kwargs):
        return RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=payload,
            leagues_payload=load_payload("RCJE26", "leagues"),
        )

    monkeypatch.setattr("core.views.catigoal_import.fetch_feed", changed_fetch)
    resp = client.post(_refresh_url(t.slug))
    assert resp.status_code == 302
    m.refresh_from_db()
    assert m.scheduled_start != old_start and m.scheduled_start.year == 2099


@pytest.mark.django_db
def test_refresh_remembers_import_scores_setting(client, patched_fetch):
    # Importing WITH scores persists the choice; a later refresh keeps marking
    # results completed without re-specifying it.
    _u, r = _region_admin(client)
    client.post(
        PREVIEW_URL,
        data={
            "slug": "RCJE26",
            "region": r.pk,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "default_country": "",
            "timezone": "",
            "import_scores": "on",
        },
    )
    client.post(CONFIRM_URL)
    t = Tournament.objects.get(slug="rcje26")
    assert t.external_ref["catigoal"]["import_scores"] is True

    resp = client.post(_refresh_url(t.slug))
    assert resp.status_code == 302
    assert Match.objects.filter(
        stage__league__tournament=t, is_bye=False, status=Match.Status.COMPLETED
    ).exists()


@pytest.mark.django_db
def test_refresh_non_catigoal_tournament_errors(client):
    u = UserFactory()
    r = RegionFactory(slug="europe")
    RegionAdmin.objects.create(user=u, region=r)
    client.force_login(u)
    t = TournamentFactory(region=r)  # no CatiGoal external_ref

    resp = client.post(_refresh_url(t.slug))
    assert resp.status_code == 302  # redirected back to dashboard with an error
    assert resp.url == f"/t/{t.slug}/"


@pytest.mark.django_db
def test_refresh_forbidden_for_non_host(client, patched_fetch):
    # Import as a region admin, then a different (public-visible) tournament is
    # refreshed by an unrelated authenticated user -> denied (403/404).
    admin = UserFactory()
    r = RegionFactory(slug="europe")
    RegionAdmin.objects.create(user=admin, region=r)
    client.force_login(admin)
    t = _import_rcje26(client, r)
    t.is_public = True
    t.save(update_fields=["is_public"])

    other = client.__class__()
    other.force_login(UserFactory())
    resp = other.post(_refresh_url(t.slug))
    assert resp.status_code in (403, 404)


@pytest.mark.django_db
def test_refresh_requires_login(client):
    # Public so the visibility gate passes and the auth gate (login redirect)
    # is what an anonymous caller actually hits. A private tournament would
    # 404 instead (leak-free design), which doesn't test the auth path.
    t = TournamentFactory(is_public=True)
    resp = client.post(_refresh_url(t.slug))
    assert resp.status_code == 302
    assert "login" in resp.url


@pytest.mark.django_db
def test_dashboard_shows_refresh_button_for_imported(client, patched_fetch):
    _u, r = _region_admin(client)
    t = _import_rcje26(client, r)
    resp = client.get(f"/t/{t.slug}/")
    assert resp.status_code == 200
    assert b"Refresh from CatiGoal" in resp.content
    assert _refresh_url(t.slug).encode() in resp.content


@pytest.mark.django_db
def test_dashboard_hides_refresh_button_for_non_catigoal(client):
    u = UserFactory()
    r = RegionFactory(slug="europe")
    RegionAdmin.objects.create(user=u, region=r)
    client.force_login(u)
    t = TournamentFactory(region=r)  # not a CatiGoal import
    resp = client.get(f"/t/{t.slug}/")
    assert resp.status_code == 200
    assert b"Refresh from CatiGoal" not in resp.content
