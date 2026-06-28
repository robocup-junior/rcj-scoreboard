"""Admin smoke tests for soccer model pages."""

import pytest
from django.contrib import admin
from django.test import RequestFactory
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match, Referee, SoccerStageConfig
from soccer.tests.factories import (
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
    SoccerStageConfigFactory,
    VenueAvailabilityFactory,
)

# admin_user and admin_client fixtures come from root conftest.py


@pytest.mark.django_db
def test_soccerstageconfig_changelist_loads(admin_client):
    SoccerStageConfigFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_soccerstageconfig_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_soccerstageconfig_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:soccer_soccerstageconfig_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_soccerstageconfig_change_form_loads(admin_client):
    cfg = SoccerStageConfigFactory()
    response = admin_client.get(reverse("admin:soccer_soccerstageconfig_change", args=[cfg.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# stage readonly on change form — behaviour, not rendered HTML
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_is_readonly_on_change_but_editable_on_add():
    """The admin freezes ``stage`` post-creation so operators cannot
    swap the OneToOne target through the change form. Test the
    `get_readonly_fields` contract directly — rendered-HTML checks are
    brittle against template changes."""
    ma = admin.site._registry[SoccerStageConfig]
    cfg = SoccerStageConfigFactory()
    assert "stage" in ma.get_readonly_fields(request=None, obj=cfg)
    assert "stage" not in ma.get_readonly_fields(request=None, obj=None)


@pytest.mark.django_db
def test_match_confirmations_are_readonly_in_admin():
    """The per-team confirmation flags are a referee-app signal set only by
    the result API. The admin exposes them display-only so staff cannot
    hand-toggle "team agreed"; verify the get_readonly_fields contract."""
    ma = admin.site._registry[Match]
    readonly = ma.get_readonly_fields(request=None, obj=None)
    assert "home_confirmed" in readonly
    assert "away_confirmed" in readonly


@pytest.mark.django_db
def test_change_form_post_cannot_swap_stage(admin_client):
    """POST-layer belt-and-braces: a crafted change-form submission
    cannot mutate the OneToOne target even if a browser tool bypasses
    the read-only widget. The admin ignores the submitted `stage`
    field because it's in ``get_readonly_fields`` and redirects on
    save; the stored ``stage_id`` is unchanged."""
    cfg = SoccerStageConfigFactory()
    original_stage_id = cfg.stage_id
    other_stage = StageFactory(stage_type="round_robin")
    url = reverse("admin:soccer_soccerstageconfig_change", args=[cfg.pk])
    response = admin_client.post(
        url,
        data={
            "stage": other_stage.pk,
            "rr_legs": cfg.rr_legs,
            "_save": "Save",
        },
    )
    assert response.status_code == 302  # successful no-op save
    cfg.refresh_from_db()
    assert cfg.stage_id == original_stage_id


# ---------------------------------------------------------------------------
# autocomplete endpoints — stage + seed_source_stage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field_name", ["stage", "seed_source_stage"])
@pytest.mark.django_db
def test_admin_autocomplete_filters_by_term(admin_client, field_name):
    """Both Stage FKs use autocomplete; the endpoint must narrow by
    search term on either one."""
    match = StageFactory(name="Group Round")
    nomatch = StageFactory(name="Bracket Round")
    url = reverse("admin:autocomplete") + (
        f"?app_label=soccer&model_name=soccerstageconfig&field_name={field_name}&term=Group"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert match.pk in ids
    assert nomatch.pk not in ids


@pytest.mark.parametrize("field_name", ["stage", "seed_source_stage"])
@pytest.mark.django_db
def test_admin_autocomplete_excludes_non_soccer_stages(admin_client, field_name):
    """limit_choices_to={'league_app': 'soccer'} on both Stage FKs
    means the autocomplete endpoint never offers rescue-app or other
    non-soccer stages."""
    soccer_stage = StageFactory(name="Match A", league_app="soccer")
    rescue_stage = StageFactory(name="Match A", league_app="rescue")
    url = reverse("admin:autocomplete") + (
        f"?app_label=soccer&model_name=soccerstageconfig&field_name={field_name}&term=Match"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert soccer_stage.pk in ids
    assert rescue_stage.pk not in ids


# ---------------------------------------------------------------------------
# VenueAvailability admin — smoke tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_venueavailability_changelist_loads(admin_client):
    VenueAvailabilityFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_venueavailability_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_venueavailability_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:soccer_venueavailability_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_venueavailability_change_form_loads(admin_client):
    va = VenueAvailabilityFactory()
    response = admin_client.get(reverse("admin:soccer_venueavailability_change", args=[va.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Referee family admin smoke tests
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_referee_changelist_loads(admin_client):
    RefereeFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_referee_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_referee_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:soccer_referee_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_referee_change_form_loads(admin_client):
    ref = RefereeFactory()
    response = admin_client.get(reverse("admin:soccer_referee_change", args=[ref.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_refereeavailability_changelist_loads(admin_client):
    RefereeAvailabilityFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_refereeavailability_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_refereeleagueeligibility_changelist_loads(admin_client):
    RefereeLeagueEligibilityFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_refereeleagueeligibility_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_refereeteamconflict_changelist_loads(admin_client):
    RefereeTeamConflictFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_refereeteamconflict_changelist"))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Referee.notes visibility gate (Q2 from design doc)
# ---------------------------------------------------------------------------


def _make_request(user):
    rf = RequestFactory()
    request = rf.get("/admin/")
    request.user = user
    return request


def _visible_fields(user, obj=None):
    """Return RefereeAdmin.get_fields(request, obj) for ``user``."""
    ma = admin.site._registry[Referee]
    return ma.get_fields(_make_request(user), obj)


@pytest.mark.django_db
def test_notes_visible_to_superuser_on_change_form(admin_user):
    ref = RefereeFactory()
    assert "notes" in _visible_fields(admin_user, ref)


@pytest.mark.django_db
def test_notes_visible_to_superuser_on_add_form(admin_user):
    assert "notes" in _visible_fields(admin_user)


@pytest.mark.django_db
def test_notes_hidden_from_editor_on_change_form():
    ref = RefereeFactory()
    editor = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=editor, tournament=ref.tournament, role=TournamentMembership.Role.EDITOR
    )
    assert "notes" not in _visible_fields(editor, ref)


@pytest.mark.django_db
def test_notes_visible_to_host_of_same_tournament_on_change_form():
    ref = RefereeFactory()
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=host, tournament=ref.tournament, role=TournamentMembership.Role.HOST
    )
    assert "notes" in _visible_fields(host, ref)


@pytest.mark.django_db
def test_notes_hidden_from_host_of_other_tournament_on_change_form():
    """A host of tournament A viewing a referee from tournament B does
    NOT see notes — host privilege is per-tournament."""
    ref = RefereeFactory()
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=host, tournament=TournamentFactory(), role=TournamentMembership.Role.HOST
    )
    assert "notes" not in _visible_fields(host, ref)


@pytest.mark.django_db
def test_notes_visible_on_add_form_to_user_with_any_host_membership():
    """On the add form we have no obj to check per-tournament host
    status against, so any existing host membership qualifies."""
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(user=host, role=TournamentMembership.Role.HOST)
    assert "notes" in _visible_fields(host)


@pytest.mark.django_db
def test_notes_hidden_on_add_form_to_user_with_only_editor_membership():
    editor = UserFactory(is_staff=True)
    TournamentMembershipFactory(user=editor, role=TournamentMembership.Role.EDITOR)
    assert "notes" not in _visible_fields(editor)


@pytest.mark.django_db
def test_notes_hidden_on_add_form_to_staff_user_without_any_membership():
    """Real config state: a staff user promoted before their tournament
    membership is granted. They must not see `notes` on either form."""
    orphan_staff = UserFactory(is_staff=True)
    assert "notes" not in _visible_fields(orphan_staff)
    assert "notes" not in _visible_fields(orphan_staff, RefereeFactory())


@pytest.mark.django_db
def test_save_model_blanks_notes_when_user_not_host_of_resolved_tournament():
    """Defense in depth: the add-form get_fields gate accepts ANY host
    membership (because obj.tournament is not yet bound), so a host of
    tournament A could submit `notes` for a referee they're creating in
    tournament B. save_model must re-check the gate against the
    now-resolved tournament and strip `notes` before persisting."""
    host_of_a = UserFactory(is_staff=True)
    tournament_a = TournamentFactory()
    tournament_b = TournamentFactory()
    TournamentMembershipFactory(
        user=host_of_a, tournament=tournament_a, role=TournamentMembership.Role.HOST
    )

    ma = admin.site._registry[Referee]
    # Simulate an add-form POST where the host of A submitted a referee
    # bound to B with notes included.
    ref = Referee(
        tournament=tournament_b,
        first_name="Ada",
        last_name="Lovelace",
        notes="should be stripped before save",
    )
    ma.save_model(_make_request(host_of_a), ref, form=None, change=False)
    ref.refresh_from_db()
    assert ref.notes == ""


@pytest.mark.django_db
def test_save_model_preserves_existing_notes_on_change_by_non_host():
    """Regression guard: blanking notes for non-hosts must ONLY fire on
    add (`change=False`). On a change-form edit the notes column is
    absent from the submitted form (stripped by `get_fields`), so
    Django's ModelForm keeps the DB-loaded value on `obj.notes`.
    Blanking it here would destroy existing host-authored notes
    whenever a non-host editor flipped `active` or updated `position`
    on an unrelated row — a silent PII-destruction bug."""
    ref = RefereeFactory(notes="authoritative host note")
    editor = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=editor, tournament=ref.tournament, role=TournamentMembership.Role.EDITOR
    )

    ma = admin.site._registry[Referee]
    # Simulate a change-form save by this editor. ``change=True``
    # mirrors the Django admin flag for edit-of-existing.
    ref.active = False  # editor flips some other field
    ma.save_model(_make_request(editor), ref, form=None, change=True)
    ref.refresh_from_db()
    assert ref.notes == "authoritative host note"
    assert ref.active is False


@pytest.mark.django_db
def test_save_model_preserves_notes_when_user_is_host_of_resolved_tournament():
    """Counter to the previous test: when the submitting user IS a host
    of the resolved tournament, notes must survive save_model."""
    host = UserFactory(is_staff=True)
    tournament = TournamentFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST
    )

    ma = admin.site._registry[Referee]
    ref = Referee(
        tournament=tournament,
        first_name="Ada",
        last_name="Lovelace",
        notes="legitimate host note",
    )
    ma.save_model(_make_request(host), ref, form=None, change=False)
    ref.refresh_from_db()
    assert ref.notes == "legitimate host note"


@pytest.mark.django_db
def test_refereeteamconflict_changelist_does_not_expose_reason(admin_client):
    """`reason` is free text that can carry relationship PII ('cousin
    of player X', etc.). Pin its absence from the changelist surface so
    future edits to list_display don't re-introduce the leak."""
    RefereeTeamConflictFactory(reason="player X's parent - long sensitive note")
    response = admin_client.get(reverse("admin:soccer_refereeteamconflict_changelist"))
    assert response.status_code == 200
    assert b"long sensitive note" not in response.content


# ---------------------------------------------------------------------------
# RefereeTeamConflict.reason host-gate (codex review R3)
# ---------------------------------------------------------------------------


from soccer.models import RefereeTeamConflict  # noqa: E402 — grouped with gate tests


def _conflict_visible_fields(user, obj=None):
    ma = admin.site._registry[RefereeTeamConflict]
    return ma.get_fields(_make_request(user), obj)


@pytest.mark.django_db
def test_conflict_reason_visible_to_superuser(admin_user):
    conflict = RefereeTeamConflictFactory()
    assert "reason" in _conflict_visible_fields(admin_user, conflict)
    assert "reason" in _conflict_visible_fields(admin_user)


@pytest.mark.django_db
def test_conflict_reason_hidden_from_editor_on_change_form():
    conflict = RefereeTeamConflictFactory()
    editor = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=editor,
        tournament=conflict.team.league.tournament,
        role=TournamentMembership.Role.EDITOR,
    )
    assert "reason" not in _conflict_visible_fields(editor, conflict)


@pytest.mark.django_db
def test_conflict_reason_visible_to_host_of_resolved_tournament():
    conflict = RefereeTeamConflictFactory()
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=host,
        tournament=conflict.team.league.tournament,
        role=TournamentMembership.Role.HOST,
    )
    assert "reason" in _conflict_visible_fields(host, conflict)


@pytest.mark.django_db
def test_conflict_reason_hidden_from_host_of_other_tournament():
    conflict = RefereeTeamConflictFactory()
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=host, tournament=TournamentFactory(), role=TournamentMembership.Role.HOST
    )
    assert "reason" not in _conflict_visible_fields(host, conflict)


@pytest.mark.django_db
def test_conflict_save_model_blanks_reason_on_unauthorized_add():
    """A host of tournament A POSTing an add form for a conflict whose
    team resolves to tournament B must not persist `reason`."""
    host_of_a = UserFactory(is_staff=True)
    tournament_a = TournamentFactory()
    TournamentMembershipFactory(
        user=host_of_a, tournament=tournament_a, role=TournamentMembership.Role.HOST
    )
    other_conflict = RefereeTeamConflictFactory(reason="should be stripped")
    # Reuse its FKs; simulate add_form POST by the foreign host.
    ma = admin.site._registry[RefereeTeamConflict]
    new_conflict = RefereeTeamConflict(
        referee=RefereeFactory(tournament=other_conflict.team.league.tournament),
        team=other_conflict.team,
        reason="relationship note that should not persist",
    )
    ma.save_model(_make_request(host_of_a), new_conflict, form=None, change=False)
    new_conflict.refresh_from_db()
    assert new_conflict.reason == ""


@pytest.mark.django_db
def test_conflict_save_model_preserves_reason_on_change_by_non_host():
    """Regression guard mirroring the notes-on-edit fix: non-host
    change-form saves must NOT destroy the DB-persisted `reason`."""
    conflict = RefereeTeamConflictFactory(reason="load-bearing reason")
    editor = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=editor,
        tournament=conflict.team.league.tournament,
        role=TournamentMembership.Role.EDITOR,
    )
    ma = admin.site._registry[RefereeTeamConflict]
    ma.save_model(_make_request(editor), conflict, form=None, change=True)
    conflict.refresh_from_db()
    assert conflict.reason == "load-bearing reason"


# ---------------------------------------------------------------------------
# ScheduleTemplate admin (#19)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_scheduletemplate_changelist_loads(admin_client):
    # Signal auto-creates templates for these tournaments.
    TournamentFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_scheduletemplate_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_scheduletemplate_change_form_loads(admin_client):
    t = TournamentFactory()
    response = admin_client.get(
        reverse("admin:soccer_scheduletemplate_change", args=[t.schedule_template.pk])
    )
    assert response.status_code == 200


@pytest.mark.django_db
def test_scheduletemplate_tournament_is_readonly_on_change_but_editable_on_add():
    """Mirror the SoccerStageConfigAdmin pattern: freeze the OneToOne FK
    once the row exists. The row is owned by the post_save signal; an
    admin-driven FK swap would either collide with another tournament's
    template or strand a tournament without one."""
    from soccer.models import ScheduleTemplate

    ma = admin.site._registry[ScheduleTemplate]
    t = TournamentFactory()
    tmpl = t.schedule_template
    assert "tournament" in ma.get_readonly_fields(RequestFactory().get("/"), obj=tmpl)
    assert "tournament" not in ma.get_readonly_fields(RequestFactory().get("/"), obj=None)


@pytest.mark.django_db
def test_scheduletemplate_change_form_post_cannot_swap_tournament(admin_client):
    """POST-layer belt-and-braces: a crafted change-form submission
    cannot mutate the OneToOne target even if a browser tool bypasses
    the read-only widget. Mirrors the analogous test for
    SoccerStageConfigAdmin's stage freeze."""
    t = TournamentFactory()
    tmpl = t.schedule_template
    original_tournament_id = tmpl.tournament_id

    other = TournamentFactory()  # also triggers its own template via signal
    url = reverse("admin:soccer_scheduletemplate_change", args=[tmpl.pk])
    response = admin_client.post(
        url,
        data={
            "tournament": other.pk,
            "default_match_duration": "00:25:00",
            "break_between_matches": "00:05:00",
            "autoplace_enabled": "on",
            "_save": "Save",
        },
    )
    assert response.status_code == 302  # successful no-op save
    tmpl.refresh_from_db()
    assert tmpl.tournament_id == original_tournament_id


@pytest.mark.django_db
def test_inspection_profile_league_readonly_on_change_but_editable_on_add():
    """The admin freezes ``league`` post-creation so operators cannot
    swap the OneToOne target: moving the profile strands the old
    league's robots/inspections/photos under a non-inspectable league.
    Mirrors the SoccerStageConfig/ScheduleTemplate freeze tests."""
    from soccer.models import LeagueInspectionProfile
    from soccer.tests.factories import LeagueInspectionProfileFactory

    ma = admin.site._registry[LeagueInspectionProfile]
    profile = LeagueInspectionProfileFactory()
    assert "league" in ma.get_readonly_fields(request=None, obj=profile)
    assert "league" not in ma.get_readonly_fields(request=None, obj=None)
