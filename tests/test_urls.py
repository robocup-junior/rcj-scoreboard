import pytest
from django.apps import apps
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import URLResolver, get_resolver, reverse

from core import mixins
from core.apps import CoreConfig
from core.shorturl import SiteAdminRequiredMixin
from rescue.portal import TeamPortalMixin
from soccer.apps import SoccerConfig
from soccer.views.match_edit import MatchEditAccessMixin


@pytest.mark.django_db
def test_admin_login_loads(client):
    assert client.get("/admin/login/").status_code == 200


def test_root_mounts_and_namespaces_registered():
    resolver = get_resolver()
    prefixes = {str(p.pattern) for p in resolver.url_patterns}
    assert {"admin/", "api/v1/soccer/", "accounts/", "t/<slug:slug>/", ""} <= prefixes
    assert {"soccer_api", "accounts", "core", "tournament", "rescue"} <= set(
        resolver.namespace_dict
    )


def test_rescue_namespace_reverses_tournament_scoped_landing():
    assert reverse("rescue:landing", kwargs={"slug": "demo"}) == "/t/demo/rescue/"


def test_apps_use_their_own_appconfig_classes():
    assert isinstance(apps.get_app_config("core"), CoreConfig)
    assert isinstance(apps.get_app_config("soccer"), SoccerConfig)


# Most specific first: MatchEditAccessMixin subclasses EditorRequiredMixin.
GATES = (
    MatchEditAccessMixin,
    mixins.HostRequiredMixin,
    mixins.EditorRequiredMixin,
    mixins.LoginRequiredVisibleMixin,
    mixins.PublicOrMemberMixin,
    mixins.RegionAdminRequiredMixin,
    SiteAdminRequiredMixin,
    TeamPortalMixin,
    LoginRequiredMixin,
)

EXPECTED_GATES = {
    "HostRequiredMixin": {
        "rescue:cabinet_browse",
        "rescue:cabinet_file",
        "rescue:cabinet_league",
        "rescue:cabinet_team",
        "rescue:document_admin",
        "rescue:document_config",
        "rescue:document_config_teams",
        "rescue:document_review_assignments",
        "rescue:document_review_config",
        "rescue:document_review_status",
        "rescue:document_reviewers",
        "rescue:field_delete",
        "rescue:fields",
        "rescue:reservation_bookings",
        "rescue:reservation_edit",
        "rescue:reservation_list",
        "rescue:reservation_slot_delete",
        "rescue:reservation_slots",
        "rescue:round_delete",
        "rescue:rounds",
        "rescue:stage_create",
        "rescue:stage_map_save_as",
        "rescue:survey_answer_file",
        "rescue:survey_answers",
        "rescue:survey_edit",
        "rescue:survey_list",
        "soccer:advance_confirm",
        "soccer:advance_preview",
        "soccer:advance_report",
        "soccer:inspection_profile",
        "soccer:match_reopen",
        "soccer:match_reopen_confirm",
        "tournament:availability_create",
        "tournament:availability_delete",
        "tournament:availability_edit",
        "tournament:catigoal_refresh",
        "tournament:delete",
        "tournament:edit",
        "tournament:entry_activate",
        "tournament:entry_copy_from_league",
        "tournament:entry_create",
        "tournament:entry_delete",
        "tournament:entry_edit",
        "tournament:entry_populate_from_source",
        "tournament:entry_withdraw",
        "tournament:field_create",
        "tournament:field_delete",
        "tournament:field_edit",
        "tournament:league_create",
        "tournament:league_delete",
        "tournament:league_edit",
        "tournament:league_reorder",
        "tournament:mail_compose",
        "tournament:mail_detail",
        "tournament:mail_sent_log",
        "tournament:mail_template_create",
        "tournament:mail_template_delete",
        "tournament:mail_template_edit",
        "tournament:mail_template_list",
        "tournament:referee_availability_create",
        "tournament:referee_availability_delete",
        "tournament:referee_availability_edit",
        "tournament:referee_create",
        "tournament:referee_delete",
        "tournament:referee_edit",
        "tournament:schedule_settings",
        "tournament:stage_autoplace_confirm",
        "tournament:stage_autoplace_report",
        "tournament:stage_create",
        "tournament:stage_create_next",
        "tournament:stage_delete",
        "tournament:stage_edit",
        "tournament:stage_generate_fixtures_confirm",
        "tournament:stage_next_round",
        "tournament:stage_next_round_confirm",
        "tournament:stage_reorder",
        "tournament:stage_unfreeze",
        "tournament:team_create",
        "tournament:team_delete",
        "tournament:team_edit",
        "tournament:team_import",
        "tournament:team_import_confirm",
    },
    "EditorRequiredMixin": {
        "rescue:stage_map_delete",
        "rescue:stage_map_import",
        "rescue:stage_run_edit",
        "rescue:stage_run_judge_line",
        "rescue:stage_run_judge_maze",
        "rescue:stage_run_judge_simulation",
        "rescue:stage_technical_challenge",
        "soccer:dashboard_jump_to_match",
        "soccer:inspection_dashboard",
        "soccer:inspection_module_delete",
        "soccer:inspection_module_edit",
        "soccer:inspection_modules",
        "soccer:inspection_scan_robot",
        "soccer:match_result_json",
        "soccer:results_entry",
        "soccer:robot_inspection",
        "soccer:robot_module_attach",
        "soccer:robot_module_detach",
        "soccer:robot_module_register",
        "soccer:robot_photo_delete",
        "soccer:robot_photo_image",
        "soccer:robot_photo_upload",
        "soccer:stage_progress",
    },
    "MatchEditAccessMixin": {
        "soccer:match_edit",
        "soccer:match_referee_app",
        "soccer:match_referee_app_revoke",
        "soccer:match_referee_assign",
        "soccer:match_referee_remove",
    },
    "LoginRequiredVisibleMixin": {
        "tournament:my_matches",
    },
    "PublicOrMemberMixin": {
        "rescue:landing",
        "rescue:league",
        "rescue:stage",
        "rescue:stage_map_editor",
        "rescue:stage_map_export",
        "rescue:stage_maps",
        "rescue:stage_maps_pdf",
        "rescue:stage_ranking",
        "rescue:stage_ranking_print",
        "rescue:stage_runs",
        "rescue:stage_schedule",
        "soccer:league_next_matches",
        "soccer:league_standings",
        "soccer:next_matches",
        "soccer:stage_standings",
        "tournament:dashboard",
        "tournament:entry_list",
        "tournament:field_detail",
        "tournament:field_list",
        "tournament:league_detail",
        "tournament:league_list",
        "tournament:referee_detail",
        "tournament:referee_list",
        "tournament:referee_matches",
        "tournament:team_list",
        "tournament:team_list_all",
    },
    "TeamPortalMixin": {
        "rescue:team_cabinet",
        "rescue:team_cabinet_file",
        "rescue:team_document",
        "rescue:team_document_upload_image",
        "rescue:team_portal_home",
        "rescue:team_reservation",
        "rescue:team_survey",
    },
    "RegionAdminRequiredMixin": {
        "core:catigoal_import",
        "core:catigoal_import_confirm",
        "core:tournament_create",
    },
    "SiteAdminRequiredMixin": {
        "core:shortlink_create",
        "core:shortlink_delete",
        "core:shortlink_edit",
        "core:shortlink_list",
    },
    # Public pages, the login flow, and views that check access themselves (API tokens,
    # signed mail links, review-assignment checks).
    "ungated": {
        "accounts:login",
        "accounts:login_sent",
        "accounts:logout",
        "accounts:verify",
        "android_assetlinks",
        "apple_app_site_association",
        "core:home",
        "core:mail_click",
        "core:mail_open",
        "core:shortlink_redirect",
        "healthz",
        "referee_app_link",
        "rescue:document_answer_image",
        "rescue:document_review_file",
        "rescue:document_review_queue",
        "rescue:document_review_team",
        "soccer_api:match_detail",
        "soccer_api:match_result",
    },
}


def _named_routes(patterns, namespace=""):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            if pattern.namespace == "admin":
                continue
            prefix = f"{namespace}{pattern.namespace}:" if pattern.namespace else namespace
            yield from _named_routes(pattern.url_patterns, prefix)
        elif pattern.name:
            yield namespace + pattern.name, pattern.callback


def _gate(callback):
    mro = getattr(getattr(callback, "view_class", None), "__mro__", ())
    return next((gate.__name__ for gate in GATES if gate in mro), "ungated")


def test_every_route_has_the_expected_access_gate():
    """Pins who may open each page, so dropping or swapping a gate mixin fails here.

    The mixins themselves are tested in core/tests/test_mixins.py. A new route, or a
    deliberate change of gate, needs a matching edit to EXPECTED_GATES.
    """
    expected = {name: gate for gate, names in EXPECTED_GATES.items() for name in names}
    actual = {
        name: _gate(callback) for name, callback in _named_routes(get_resolver().url_patterns)
    }
    mismatches = {
        name: (expected.get(name, "missing"), actual.get(name, "missing"))
        for name in expected.keys() | actual.keys()
        if expected.get(name) != actual.get(name)
    }
    assert mismatches == {}, "route: (expected gate, actual gate)"
