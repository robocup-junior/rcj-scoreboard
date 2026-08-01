"""Integration tests for the tournament CRUD views (#10)."""

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.test import Client
from django.urls import reverse

from core.models import Tournament, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    RegionFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# TournamentDashboardView  (/t/<slug>/)
# ---------------------------------------------------------------------------


class TestHomeView:
    def test_anonymous_sees_landing(self):
        response = Client().get("/")
        assert response.status_code == 200
        assert b"Sign in" in response.content

    def test_authenticated_sees_their_visible_tournaments(self):
        user = UserFactory()
        mine = TournamentFactory(is_public=False, name="Private One")
        TournamentMembershipFactory(user=user, tournament=mine, role="host")
        public_other = TournamentFactory(is_public=True, name="Public One")
        TournamentFactory(is_public=False, name="Hidden")  # not visible
        client = Client()
        client.force_login(user)

        response = client.get("/")
        assert response.status_code == 200
        assert mine.name.encode() in response.content
        assert public_other.name.encode() in response.content
        assert b"Hidden" not in response.content

    def test_region_admin_sees_create_button(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)
        response = client.get("/")
        assert response.status_code == 200
        # Pin the href to the create URL rather than button copy so
        # the test survives redesigns. The button currently reads
        # "+ New tournament"; the href is the stable contract.
        create_url = reverse("core:tournament_create")
        assert create_url.encode() in response.content

    def test_non_admin_user_does_not_see_create_button(self):
        user = UserFactory()
        client = Client()
        client.force_login(user)
        response = client.get("/")
        assert response.status_code == 200
        create_url = reverse("core:tournament_create")
        assert create_url.encode() not in response.content


class TestTournamentDashboardView:
    def test_public_anon_sees_dashboard(self):
        t = TournamentFactory(is_public=True, name="Open Cup")
        response = Client().get(f"/t/{t.slug}/")
        assert response.status_code == 200
        assert b"Open Cup" in response.content

    def test_private_anon_gets_404(self):
        t = TournamentFactory(is_public=False)
        response = Client().get(f"/t/{t.slug}/")
        assert response.status_code == 404

    def test_private_non_member_gets_404(self):
        t = TournamentFactory(is_public=False)
        client = Client()
        client.force_login(UserFactory())
        response = client.get(f"/t/{t.slug}/")
        assert response.status_code == 404

    def test_private_host_sees_dashboard_with_admin_actions(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/")
        assert response.status_code == 200
        assert f"/t/{t.slug}/edit/".encode() in response.content
        assert f"/t/{t.slug}/delete/".encode() in response.content

    def test_public_authenticated_non_member_sees_dashboard_without_admin_actions(self):
        t = TournamentFactory(is_public=True)
        client = Client()
        client.force_login(UserFactory())
        response = client.get(f"/t/{t.slug}/")
        assert response.status_code == 200
        # Non-host authenticated user gets dashboard without admin buttons.
        # Match on the href to be specific (the word "Edit" could appear
        # elsewhere later); the edit URL contains "/edit/".
        assert f"/t/{t.slug}/edit/".encode() not in response.content
        assert f"/t/{t.slug}/delete/".encode() not in response.content

    def test_nonexistent_slug_gets_404(self):
        response = Client().get("/t/does-not-exist/")
        assert response.status_code == 404

    def test_navbar_logout_is_post_form_not_get_link(self):
        """Navbar button must render as a POST form. Regression guard:
        logout_view is POST-only (magic-link flow), so a GET <a> tag
        would 405 and leave the user signed in — real bug introduced
        by the original base.html in Task 3 and fixed in Round 4.
        """
        t = TournamentFactory(is_public=True)
        user = UserFactory()
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/")
        assert response.status_code == 200
        # The logout control is a form POSTing to /accounts/logout/,
        # not an <a href="/accounts/logout/"> link.
        assert b'action="/accounts/logout/"' in response.content
        assert b'method="post"' in response.content


# ---------------------------------------------------------------------------
# TournamentCreateView  (/tournaments/new/)
# ---------------------------------------------------------------------------


class TestTournamentCreateView:
    def _post_payload(self, region, **overrides):
        payload = {
            "name": "My Tournament",
            "slug": "my-tournament",
            "region": region.pk,
            "start_date": "2026-06-01",
            "end_date": "2026-06-03",
            "timezone": "Europe/Bratislava",
            "description": "",
        }
        payload.update(overrides)
        return payload

    def test_anonymous_is_redirected_to_login(self):
        response = Client().get("/tournaments/new/")
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_authenticated_non_region_admin_gets_403(self):
        client = Client()
        client.force_login(UserFactory())
        response = client.get("/tournaments/new/")
        assert response.status_code == 403

    def test_region_admin_can_load_the_form(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)
        response = client.get("/tournaments/new/")
        assert response.status_code == 200

    def test_region_admin_creates_tournament_and_becomes_host(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)

        response = client.post("/tournaments/new/", self._post_payload(region))
        assert response.status_code == 302
        assert response["Location"] == "/t/my-tournament/"

        t = Tournament.objects.get(slug="my-tournament")
        assert t.region == region
        assert TournamentMembership.objects.filter(user=user, tournament=t, role="host").exists()

    def test_create_audit_entry_records_acting_user(self):
        """AuditlogMiddleware must thread request.user into the CREATE
        entry. If the middleware is ever removed or re-ordered, this
        assertion fails loudly — complements the delete-actor check.
        """
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)

        client.post("/tournaments/new/", self._post_payload(region))

        t = Tournament.objects.get(slug="my-tournament")
        # Filter by get_for_object (ContentType-aware) so the unrelated
        # ScheduleTemplate auto-create entry, which shares the pk
        # namespace but lives under a different ContentType, is not
        # counted.
        create_entries = LogEntry.objects.get_for_object(t).filter(
            action=LogEntry.Action.CREATE,
        )
        assert create_entries.count() == 1
        assert create_entries.first().actor == user

    def test_region_admin_cannot_create_in_foreign_region(self):
        user = UserFactory()
        own = RegionFactory()
        foreign = RegionFactory()
        RegionAdminFactory(user=user, region=own)
        client = Client()
        client.force_login(user)

        response = client.post("/tournaments/new/", self._post_payload(foreign))
        # Form re-renders with a region-choice validation error; no row
        # was created.
        assert response.status_code == 200
        assert Tournament.objects.filter(slug="my-tournament").count() == 0

    def test_site_admin_creates_without_host_membership_row(self):
        admin = UserFactory(is_superuser=True, is_staff=True)
        region = RegionFactory()
        client = Client()
        client.force_login(admin)

        response = client.post("/tournaments/new/", self._post_payload(region))
        assert response.status_code == 302

        t = Tournament.objects.get(slug="my-tournament")
        # Site admins already have can_edit via is_superuser; avoid
        # adding noise to the audit trail with a redundant membership.
        assert not TournamentMembership.objects.filter(user=admin, tournament=t).exists()

    def test_invalid_slug_re_renders_form(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)

        payload = self._post_payload(region, slug="Invalid Slug!")
        response = client.post("/tournaments/new/", payload)
        assert response.status_code == 200
        assert Tournament.objects.filter(name="My Tournament").count() == 0

    def test_duplicate_slug_re_renders_form(self):
        existing = TournamentFactory(slug="my-tournament")
        user = UserFactory()
        RegionAdminFactory(user=user, region=existing.region)
        client = Client()
        client.force_login(user)

        response = client.post("/tournaments/new/", self._post_payload(existing.region))
        assert response.status_code == 200
        assert Tournament.objects.filter(slug="my-tournament").count() == 1

    def test_concurrent_slug_race_re_renders_form_not_500(self, monkeypatch):
        """Simulate the race where two creates both pass validate_unique.

        Normal duplicate slugs are caught by ModelForm.validate_unique
        during _post_clean, before form_valid runs. But two concurrent
        creates can BOTH pass validation (neither sees the other's row
        yet) and race to the DB; the loser hits the UNIQUE constraint
        at save time. Simulate the loser's path by monkeypatching
        form.save to raise IntegrityError directly, and assert the
        view re-renders the form with a slug error instead of 500.
        """
        from django.db import IntegrityError

        from core.forms import TournamentCreateForm

        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        client = Client()
        client.force_login(user)

        def raise_integrity_error(self, commit=True):
            raise IntegrityError("simulated concurrent-create UNIQUE violation")

        monkeypatch.setattr(TournamentCreateForm, "save", raise_integrity_error)

        response = client.post("/tournaments/new/", self._post_payload(region))
        assert response.status_code == 200
        assert b"slug" in response.content.lower()
        assert Tournament.objects.filter(slug="my-tournament").count() == 0


# ---------------------------------------------------------------------------
# TournamentUpdateView  (/t/<slug>/edit/)
# ---------------------------------------------------------------------------


class TestTournamentUpdateView:
    def _payload(self, tournament, **overrides):
        payload = {
            "name": tournament.name,
            "slug": tournament.slug,
            "start_date": tournament.start_date.isoformat(),
            "end_date": tournament.end_date.isoformat(),
            "timezone": tournament.timezone,
            "has_third_place_match": tournament.has_third_place_match,
            "is_public": tournament.is_public,
            "description": tournament.description,
        }
        payload.update(overrides)
        return payload

    def test_private_anon_gets_404(self):
        t = TournamentFactory(is_public=False)
        response = Client().get(f"/t/{t.slug}/edit/")
        assert response.status_code == 404

    def test_private_non_member_gets_404(self):
        t = TournamentFactory(is_public=False)
        client = Client()
        client.force_login(UserFactory())
        response = client.get(f"/t/{t.slug}/edit/")
        assert response.status_code == 404

    def test_editor_gets_403(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/edit/")
        assert response.status_code == 403

    def test_host_can_load_the_form(self):
        t = TournamentFactory(is_public=False, name="Pre-rename")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/edit/")
        assert response.status_code == 200
        assert b"Pre-rename" in response.content
        assert b'name="points_win"' not in response.content
        assert b'name="points_draw"' not in response.content
        assert b'name="points_loss"' not in response.content

    def test_host_can_save_changes(self):
        t = TournamentFactory(is_public=False, name="Pre-rename")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/t/{t.slug}/edit/",
            self._payload(t, name="Post-rename", is_public=True),
        )
        assert response.status_code == 302
        assert response["Location"] == f"/t/{t.slug}/"
        t.refresh_from_db()
        assert t.name == "Post-rename"
        assert t.is_public is True

    def test_crafted_region_post_does_not_transfer_tournament(self):
        """Region is intentionally NOT an editable field on the update form
        (cross-region transfers are a site-admin Django-admin operation).
        A crafted POST that includes a region= value must be ignored, not
        silently accepted.
        """
        original_region = RegionFactory()
        foreign_region = RegionFactory()
        t = TournamentFactory(is_public=False, region=original_region)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        payload = self._payload(t)
        payload["region"] = foreign_region.pk  # crafted — not in Meta.fields
        response = client.post(f"/t/{t.slug}/edit/", payload)

        assert response.status_code == 302
        t.refresh_from_db()
        # region is unchanged: the tampered POST value is ignored because
        # TournamentUpdateForm.Meta.fields omits 'region'.
        assert t.region == original_region

    def test_invalid_dates_re_render_form(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        # end_date before start_date is rejected by Tournament.clean().
        response = client.post(
            f"/t/{t.slug}/edit/",
            self._payload(
                t,
                start_date="2026-06-03",
                end_date="2026-06-01",
            ),
        )
        assert response.status_code == 200
        t.refresh_from_db()
        # start_date didn't change.
        assert t.start_date.isoformat() != "2026-06-03"

    def test_update_audit_entry_records_acting_user(self):
        """Same AuditlogMiddleware guarantee as the create/delete tests,
        but for UPDATE. Covers the missing leg of the three-action
        actor-attribution matrix.
        """
        t = TournamentFactory(is_public=False, name="Before")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        client.post(f"/t/{t.slug}/edit/", self._payload(t, name="After"))

        update_entries = LogEntry.objects.get_for_object(t).filter(
            action=LogEntry.Action.UPDATE,
        )
        assert update_entries.count() == 1
        assert update_entries.first().actor == user

    def test_concurrent_slug_rename_race_re_renders_form_not_500(self, monkeypatch):
        """Two hosts rename tournaments to the same slug concurrently.

        Normal duplicate slugs are caught by ModelForm.validate_unique
        before save; the race case is two valid form submissions that
        both pass validation, then one wins the DB UNIQUE write and
        the loser gets IntegrityError from form.save(). Mirror of
        TestTournamentCreateView.test_concurrent_slug_race.
        """
        from django.db import IntegrityError

        from core.forms import TournamentUpdateForm

        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        def raise_integrity_error(self, commit=True):
            raise IntegrityError("simulated concurrent-rename UNIQUE violation")

        monkeypatch.setattr(TournamentUpdateForm, "save", raise_integrity_error)

        response = client.post(
            f"/t/{t.slug}/edit/",
            self._payload(t, slug="new-slug"),
        )
        assert response.status_code == 200
        assert b"slug" in response.content.lower()
        t.refresh_from_db()
        # Slug didn't change.
        assert t.slug != "new-slug"


# ---------------------------------------------------------------------------
# TournamentDeleteView  (/t/<slug>/delete/)
# ---------------------------------------------------------------------------


class TestTournamentDeleteView:
    def test_private_anon_gets_404(self):
        t = TournamentFactory(is_public=False)
        response = Client().get(f"/t/{t.slug}/delete/")
        assert response.status_code == 404

    def test_editor_gets_403(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/delete/")
        assert response.status_code == 403

    def test_host_sees_confirmation_page_on_get(self):
        t = TournamentFactory(is_public=False, name="Doomed")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/delete/")
        assert response.status_code == 200
        assert b"Doomed" in response.content

    def test_host_can_delete_on_post(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.post(f"/t/{t.slug}/delete/", {"confirm_slug": t.slug})
        assert response.status_code == 302
        assert response["Location"] == "/"
        assert Tournament.objects.filter(pk=t.pk).count() == 0

    def test_delete_is_audit_logged(self):
        t = TournamentFactory(is_public=False)
        pk = t.pk
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        client.post(f"/t/{t.slug}/delete/", {"confirm_slug": t.slug})

        # Tournament row is gone after delete, so get_for_object is not
        # applicable; filter by ContentType explicitly instead. The pk
        # namespace is shared with ScheduleTemplate and other child rows
        # so object_pk alone is not unique.
        tournament_ct = ContentType.objects.get_for_model(Tournament)
        delete_entries = LogEntry.objects.filter(
            content_type=tournament_ct,
            object_pk=str(pk),
            action=LogEntry.Action.DELETE,
        )
        assert delete_entries.count() == 1
        assert delete_entries.first().actor == user

    def test_host_post_to_private_non_member_gets_404(self):
        t = TournamentFactory(is_public=False)
        client = Client()
        client.force_login(UserFactory())
        # Visibility check fires before the slug-confirm check, so a
        # non-member hits 404 regardless of the confirm field.
        response = client.post(f"/t/{t.slug}/delete/", {"confirm_slug": t.slug})
        assert response.status_code == 404
        assert Tournament.objects.filter(pk=t.pk).exists()

    def test_delete_with_stage_entries_is_blocked_not_500(self):
        """ProtectedError from StageEntry.team=PROTECT must NOT propagate.

        The cascade Tournament → League → Team hits the PROTECT on
        StageEntry.team (a Team cannot be deleted while a StageEntry
        references it, even when that StageEntry is itself being
        cascade-deleted via Stage → StageEntry). Without a guard the
        host would see a 500; instead we re-render the dashboard with
        a user-visible message and leave the tournament intact.
        """
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        team = TeamFactory(league=league)
        StageEntryFactory(stage=stage, team=team)

        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.post(f"/t/{t.slug}/delete/", {"confirm_slug": t.slug}, follow=True)
        # Followed redirect lands on the dashboard (200) with the
        # ProtectedError message surfaced through the Django messages
        # framework — the fix for R4A's "message queued but never
        # rendered" finding. Without base.html's {% messages %} block,
        # the user would be silently redirected with no explanation.
        assert response.status_code == 200
        assert response.redirect_chain == [(f"/t/{t.slug}/", 302)]
        assert Tournament.objects.filter(pk=t.pk).exists()
        assert b"cannot be deleted" in response.content.lower()

    def test_delete_without_matching_slug_re_renders_form(self):
        """Guardrail: require the host to re-type the slug exactly.

        Given the cascade blast radius (memberships, leagues, stages,
        teams, venues, ...), a misclick on the Confirm Delete button
        is an expensive mistake. We make the host copy the slug into
        a text field; a mismatch re-renders the page with an error.

        Also asserts the rendered input carries aria-invalid="true"
        and aria-describedby so assistive tech announces the error
        when focus returns to the field.
        """
        t = TournamentFactory(is_public=False, slug="cup-2026")
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.post(f"/t/{t.slug}/delete/", {"confirm_slug": "wrong"})
        assert response.status_code == 200
        assert Tournament.objects.filter(pk=t.pk).exists()
        assert b"cup-2026" in response.content
        assert b'aria-invalid="true"' in response.content
        assert b'aria-describedby="id_confirm_slug_error"' in response.content

    def test_delete_with_empty_confirm_re_renders_form(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.post(f"/t/{t.slug}/delete/", {"confirm_slug": ""})
        assert response.status_code == 200
        assert Tournament.objects.filter(pk=t.pk).exists()

    def test_http_delete_method_is_rejected_405(self):
        """Django's DeletionMixin.delete() is wired independently of our
        post() override. Leaving it enabled would let a host bypass the
        typed-slug confirmation AND the ProtectedError handler via an
        authenticated DELETE request with a valid CSRF token. We restrict
        http_method_names to ["get", "post", "head", "options"] so
        `DELETE /t/<slug>/delete/` returns 405 and leaves the row intact.
        """
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.delete(f"/t/{t.slug}/delete/")
        assert response.status_code == 405
        assert Tournament.objects.filter(pk=t.pk).exists()

    def test_http_delete_with_protected_data_is_still_405_not_500(self):
        """Even with ProtectedError-triggering data, DELETE must 405."""
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        team = TeamFactory(league=league)
        StageEntryFactory(stage=stage, team=team)

        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)

        response = client.delete(f"/t/{t.slug}/delete/")
        assert response.status_code == 405
        assert Tournament.objects.filter(pk=t.pk).exists()

    def test_dashboard_host_buttons_use_reverse_urls(self):
        """After Task 7 the dashboard template switches from hard-coded
        paths to {% url %}; this test exists so the conversion can be
        asserted independently of the actions' HTTP behavior.
        """
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client = Client()
        client.force_login(user)
        response = client.get(f"/t/{t.slug}/")
        # Reverse produces the same URL strings; assert presence.
        assert f"/t/{t.slug}/edit/".encode() in response.content
        assert f"/t/{t.slug}/delete/".encode() in response.content


# ---------------------------------------------------------------------------
# TestDashboardJumpToMatch  (#27 Task 12 — code-jump form in grid header)
# ---------------------------------------------------------------------------


class TestDashboardJumpToMatch:
    def test_jump_to_existing_code_redirects_to_edit(self, client):
        from core.tests.factories import (
            LeagueFactory,
            StageFactory,
            TeamFactory,
            TournamentFactory,
            TournamentMembershipFactory,
            UserFactory,
        )
        from soccer.tests.factories import MatchFactory

        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
        )
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.post(
            reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug}),
            {"code": match.code},
        )
        assert response.status_code == 302
        assert response["Location"] == reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_jump_to_unknown_code_flashes_and_returns(self, client):
        from core.tests.factories import (
            TournamentFactory,
            TournamentMembershipFactory,
            UserFactory,
        )

        tournament = TournamentFactory(is_public=True)
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        response = client.post(
            reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug}),
            {"code": "NOPE#1:01"},
        )
        assert response.status_code == 302
        # The jump form lives in the results-entry grid header (#28); a typo
        # bounces the user back there, not all the way to the dashboard.
        assert response["Location"] == reverse(
            "soccer:results_entry",
            kwargs={"slug": tournament.slug},
        )


# ---------------------------------------------------------------------------
# TestDashboardResultsEntryCTA  (#28 Task 11)
# ---------------------------------------------------------------------------


class TestDashboardResultsEntryCTA:
    def test_editor_sees_cta(self, client):
        from core.tests.factories import (
            TournamentFactory,
            TournamentMembershipFactory,
            UserFactory,
        )

        tournament = TournamentFactory(is_public=True)
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=tournament, role="editor")
        client.force_login(editor)
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        response = client.get(url)
        expected_href = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        assert expected_href.encode() in response.content

    def test_viewer_does_not_see_cta(self, client):
        from core.tests.factories import (
            TournamentFactory,
            UserFactory,
        )

        tournament = TournamentFactory(is_public=True)
        # A plain authenticated user with no membership is a read-only viewer.
        viewer = UserFactory()
        client.force_login(viewer)
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        response = client.get(url)
        expected_href = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        assert expected_href.encode() not in response.content
