"""Archived tournaments are read-only: every tournament-scoped write answers 423 Locked."""

import pytest
from auditlog.models import LogEntry
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from core.models import Tournament
from core.tests.factories import TeamFactory
from rescue.tests.factories import RescueTeamProfileFactory
from soccer.tests.factories import MatchFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

# Views that set ``allow_when_archived`` (see ``RoleRequiredMixin``): a POST that
# writes nothing (the jump-to-match lookup) and the archive toggle itself, whose
# POST writes ``is_archived`` but must stay reachable so a host can unarchive.
EXEMPT = {"soccer:dashboard_jump_to_match", "tournament:archive"}


def _walk(patterns, namespace="", converters=None):
    for entry in patterns:
        found = {**(converters or {}), **entry.pattern.converters}
        if isinstance(entry, URLResolver):
            ns = f"{namespace}{entry.namespace}:" if entry.namespace else namespace
            yield from _walk(entry.url_patterns, ns, found)
        elif isinstance(entry, URLPattern) and entry.name:
            yield f"{namespace}{entry.name}", entry.callback, found


def _tournament_post_routes():
    """``(url_name, kwarg names)`` for every /t/<slug>/ route whose view accepts POST."""
    routes = []
    for name, callback, converters in _walk(get_resolver().url_patterns):
        view = getattr(callback, "view_class", None)
        if "slug" not in converters or view is None:
            continue
        if hasattr(view, "post") and "post" in view.http_method_names:
            routes.append((name, tuple(sorted(converters))))
    return sorted(routes)


POST_ROUTES = _tournament_post_routes()
LOCKED_ROUTES = [route for route in POST_ROUTES if route[0] not in EXEMPT]


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


@pytest.fixture
def portal(league):
    """A rescue team-portal profile: its token is the role check for portal writes."""
    return RescueTeamProfileFactory(team=TeamFactory(league=league))


def _archive(tournament):
    tournament.is_archived = True
    tournament.save()


def _url(name, kwarg_names, tournament, match, portal):
    # Object ids are dummies on purpose: the lock must fire before any lookup but the
    # tournament (and the match, whose referees get their own access check, and the
    # team portal token, which is the portal's role check).
    values = {
        "slug": tournament.slug,
        "abbrev": match.stage.league.abbrev,
        "code": match.code,
        "team_pk": portal.team_id,
        "token": portal.access_token,
    }
    return reverse(name, kwargs={k: values.get(k, 999999) for k in kwarg_names})


def test_route_discovery_sees_the_write_surface():
    names = {name for name, _ in POST_ROUTES}
    assert {
        "tournament:team_create",
        "soccer:match_result_json",
        "tournament:delete",
        "rescue:stage_ranking",  # PublicOrMemberMixin, role checked inside the view
        "rescue:team_survey",  # TeamPortalMixin, token-gated
    } <= names
    assert names >= EXEMPT


@pytest.mark.parametrize("role", ["host", "superuser"])
@pytest.mark.parametrize(("name", "kwarg_names"), LOCKED_ROUTES)
def test_archived_tournament_refuses_every_write(
    client_for, tournament, match, portal, role, name, kwarg_names
):
    _archive(tournament)
    response = client_for(role).post(_url(name, kwarg_names, tournament, match, portal))
    assert response.status_code == 423, name
    assert b"archived" in response.content


@pytest.mark.parametrize(("name", "kwarg_names"), LOCKED_ROUTES)
def test_live_tournament_is_not_locked(client_for, tournament, match, portal, name, kwarg_names):
    response = client_for("host").post(_url(name, kwarg_names, tournament, match, portal))
    assert response.status_code != 423, name


def test_lock_runs_after_the_role_check(client_for, tournament, match):
    _archive(tournament)
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    assert_access(client_for, url, method="post", anon=404, viewer=403, scorer=403, host=423)


def test_unsupported_method_is_still_405(client_for, tournament, stage):
    # Nothing could be written, so the lock must not mask Django's method check.
    _archive(tournament)
    url = reverse(
        "soccer:stage_progress", kwargs={"slug": tournament.slug, "abbrev": "IR", "pk": stage.pk}
    )
    assert client_for("host").post(url).status_code == 405


def test_portal_lock_links_back_to_the_portal(client, tournament, portal):
    _archive(tournament)
    kwargs = {"slug": tournament.slug, "team_pk": portal.team_id, "token": portal.access_token}
    response = client.post(reverse("rescue:team_document", kwargs=kwargs))
    assert response.status_code == 423
    assert reverse("rescue:team_portal_home", kwargs=kwargs).encode() in response.content


def test_reads_still_work_when_archived(host_client, tournament, league):
    _archive(tournament)
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    assert host_client.get(url).status_code == 200


def test_archived_write_changes_nothing(host_client, tournament, league):
    _archive(tournament)
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    response = host_client.post(url, {"name": "Late Entry", "country": "SK"})
    assert response.status_code == 423
    assert b"read-only" in response.content
    assert not league.teams.filter(name="Late Entry").exists()


def test_live_write_goes_through(host_client, tournament, league):
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    response = host_client.post(url, {"name": "On Time", "country": "SK"})
    assert response.status_code == 302
    assert league.teams.filter(name="On Time").exists()


def test_json_callers_get_a_json_lock(scorer_client, tournament, match):
    _archive(tournament)
    url = reverse("soccer:match_result_json", kwargs={"slug": tournament.slug, "code": match.code})
    response = scorer_client.post(
        url,
        data={"home_goals": 1, "away_goals": 0, "version": match.version},
        content_type="application/json",
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}
    match.refresh_from_db()
    assert match.status == match.Status.SCHEDULED


def test_jump_to_match_still_works_when_archived(scorer_client, tournament, match):
    _archive(tournament)
    url = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})
    response = scorer_client.post(url, {"code": match.code})
    assert response.status_code == 302
    assert response.url == reverse(
        "soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code}
    )


class TestArchiveAction:
    def _url(self, tournament):
        return reverse("tournament:archive", kwargs={"slug": tournament.slug})

    def test_host_only(self, client_for, tournament):
        url = self._url(tournament)
        assert_access(client_for, url, anon=404, viewer=403, scorer=403, host=200, region_admin=200)
        assert_access(client_for, url, method="post", data={"archive": "1"}, scorer=403)
        tournament.refresh_from_db()
        assert tournament.is_archived is False

    def test_confirm_page_offers_the_right_direction(self, host_client, tournament):
        assert b'name="archive" value="1"' in host_client.get(self._url(tournament)).content
        _archive(tournament)
        body = host_client.get(self._url(tournament)).content
        assert b"Unarchive " in body
        assert b'name="archive" value="0"' in body

    def test_archive_then_unarchive_is_audit_logged(self, host_client, host, tournament):
        response = host_client.post(self._url(tournament), {"archive": "1"})
        assert response.url == reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        tournament.refresh_from_db()
        assert tournament.is_archived is True
        assert tournament.archived_at is not None

        host_client.post(self._url(tournament), {"archive": "0"})
        tournament.refresh_from_db()
        assert (tournament.is_archived, tournament.archived_at) == (False, None)

        entries = LogEntry.objects.get_for_object(tournament).filter(action=LogEntry.Action.UPDATE)
        toggles = [e.changes_dict["is_archived"] for e in entries.order_by("timestamp", "pk")]
        assert toggles == [["False", "True"], ["True", "False"]]
        assert {e.actor for e in entries} == {host}

    def test_stale_submit_does_not_flip_back(self, host_client, tournament):
        _archive(tournament)
        stamp = Tournament.objects.get(pk=tournament.pk).archived_at
        # A second tab still showing "Archive" must not unarchive (or re-stamp) it.
        host_client.post(self._url(tournament), {"archive": "1"})
        tournament.refresh_from_db()
        assert (tournament.is_archived, tournament.archived_at) == (True, stamp)

    def test_missing_direction_is_rejected(self, host_client, tournament):
        _archive(tournament)
        assert host_client.post(self._url(tournament)).status_code == 400
        tournament.refresh_from_db()
        assert tournament.is_archived is True


class TestBanner:
    def test_archived_pages_carry_a_banner(self, host_client, tournament, league):
        _archive(tournament)
        for url in (
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug}),
            reverse("tournament:team_list", kwargs={"slug": tournament.slug, "abbrev": "IR"}),
        ):
            body = host_client.get(url).content
            assert b'id="archived-banner"' in body, url

    def test_live_pages_have_no_banner(self, host_client, tournament):
        body = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        assert b'id="archived-banner"' not in body.content

    @pytest.mark.parametrize(("role", "shown"), [("host", True), ("scorer", False)])
    def test_dashboard_links_the_archive_action(self, client_for, tournament, role, shown):
        body = client_for(role).get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        archive_url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
        assert (archive_url.encode() in body.content) is shown

    @pytest.mark.parametrize(("role", "shown"), [("host", True), ("scorer", False)])
    def test_unarchive_link_in_banner_for_hosts_only(
        self, client_for, tournament, league, role, shown
    ):
        _archive(tournament)
        # The team list has no dashboard Archive button, so only the banner can link it.
        url = reverse("tournament:team_list", kwargs={"slug": tournament.slug, "abbrev": "IR"})
        archive_url = reverse("tournament:archive", kwargs={"slug": tournament.slug}).encode()
        body = client_for(role).get(url).content
        assert b'id="archived-banner"' in body
        assert (archive_url in body) is shown
