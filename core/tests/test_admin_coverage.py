"""Production runs without Django admin, so every model admin can edit needs another way.

``ADMIN_MODELS`` lists each model with an admin page (registered or inline) and how it is
handled without admin: the pages that write it, and what only admin (or the break-glass
commands, ``docs/deploy.md``) can still do, with a reason. Registering a new model in admin
fails ``test_every_admin_model_is_accounted_for`` until it gets an entry here: give it
pages in the app, or write down why admin-only is acceptable.
"""

from dataclasses import dataclass

from django.contrib import admin
from django.urls import URLResolver, get_resolver

from tests.helpers import django_admin


@dataclass(frozen=True)
class Coverage:
    pages: tuple[str, ...] = ()  # URL names of the in-app pages that write the model
    admin_only: str = ""  # what still needs admin or a command, and why that is acceptable


ADMIN_MODELS = {
    # -- framework --------------------------------------------------------------------
    "auth.Group": Coverage(admin_only="Unused: the app has no groups or model permissions."),
    "auditlog.LogEntry": Coverage(
        pages=("tournament:activity", "tournament:activity_csv"),
        admin_only="Read-only. Entries of a deleted tournament and cross-tournament "
        "searches: forensics, done in `manage.py shell`.",
    ),
    # -- core -------------------------------------------------------------------------
    "core.User": Coverage(
        admin_only="No account pages yet: deactivate, change email or name, site admin. "
        "Commands: `user`, `site_admin`. Deleting an account (GDPR) is shell-only.",
    ),
    "core.RegionAdmin": Coverage(
        admin_only="No page grants region admin yet. Command: `region_admin`.",
    ),
    "core.Tournament": Coverage(
        pages=("core:tournament_create", "tournament:edit", "tournament:delete"),
        admin_only="Region transfer (command: `tournament set-region`), un-archiving "
        "(command: `tournament unarchive`) and `external_ref` (the CatiGoal link).",
    ),
    "core.TournamentMembership": Coverage(
        pages=("tournament:staff_roles",),
        admin_only="Re-adding a host when none is left. Command: `tournament host add`.",
    ),
    "core.League": Coverage(
        pages=(
            "tournament:league_create",
            "tournament:league_edit",
            "tournament:league_delete",
            "tournament:league_reorder",
        ),
    ),
    "core.Stage": Coverage(
        pages=(
            "tournament:stage_create",
            "tournament:stage_create_next",
            "tournament:stage_edit",
            "tournament:stage_delete",
            "tournament:stage_reorder",
        ),
        admin_only="`status` (draft/open/complete) has no writer but admin.",
    ),
    "core.StageEntry": Coverage(
        pages=(
            "tournament:entry_create",
            "tournament:entry_edit",
            "tournament:entry_delete",
            "tournament:entry_withdraw",
            "tournament:entry_activate",
            "tournament:entry_copy_from_league",
            "tournament:entry_populate_from_source",
            "tournament:stage_unfreeze",
        ),
        admin_only="Overriding a status the fixtures set (advanced/eliminated), and "
        "unfreezing one entry: rare corrections, a site admin's job.",
    ),
    "core.Team": Coverage(
        pages=(
            "tournament:team_create",
            "tournament:team_edit",
            "tournament:team_delete",
            "tournament:team_import",
        ),
        admin_only="Moving a team to another league, and `external_ref`.",
    ),
    "core.TeamContact": Coverage(pages=("tournament:team_create", "tournament:team_edit")),
    "core.Field": Coverage(
        pages=("tournament:field_create", "tournament:field_edit", "tournament:field_delete"),
        admin_only="Sharing a field between leagues (#377).",
    ),
    # -- soccer -----------------------------------------------------------------------
    "soccer.SoccerStageConfig": Coverage(
        pages=("tournament:stage_create", "tournament:stage_create_next", "tournament:stage_edit"),
        admin_only="`num_qualifiers`, and `seed_source_stage` outside single elimination.",
    ),
    "soccer.FieldAvailability": Coverage(
        pages=(
            "tournament:availability_create",
            "tournament:availability_edit",
            "tournament:availability_delete",
        ),
    ),
    "soccer.Match": Coverage(
        pages=(
            "soccer:match_edit",
            "soccer:match_schedule",
            "soccer:stage_schedule",
            "soccer:match_reopen",
            "tournament:stage_generate_fixtures_confirm",
        ),
        admin_only="Adding or deleting one match, changing its teams or duration, and "
        "resetting a cancelled or withdrawn-forfeit match (#151).",
    ),
    "soccer.Referee": Coverage(
        pages=(
            "tournament:referee_create",
            "tournament:referee_edit",
            "tournament:referee_delete",
            "tournament:referee_import",
        ),
    ),
    "soccer.RefereeAvailability": Coverage(
        pages=(
            "tournament:referee_availability_create",
            "tournament:referee_availability_edit",
            "tournament:referee_availability_delete",
        ),
    ),
    "soccer.RefereeLeagueEligibility": Coverage(
        pages=("tournament:referee_create", "tournament:referee_edit")
    ),
    "soccer.RefereeTeamConflict": Coverage(
        pages=("tournament:referee_import",),
        admin_only="Listing, editing and removing conflicts, and their reason (#382).",
    ),
    "soccer.MatchReferee": Coverage(
        pages=(
            "soccer:match_referee_assign",
            "soccer:match_referee_remove",
            "soccer:match_schedule",
        )
    ),
    "soccer.ScheduleTemplate": Coverage(
        pages=("tournament:schedule_settings",),
        admin_only="Sub-minute durations only. A missing template: "
        "`manage.py audit_schedule_templates --repair`.",
    ),
    "soccer.LeagueScheduleOverrides": Coverage(pages=("tournament:league_edit",)),
    "soccer.LeagueInspectionProfile": Coverage(pages=("soccer:inspection_profile",)),
    "soccer.Robot": Coverage(
        pages=("soccer:robot_inspection",),
        admin_only="Renaming a robot and deleting surplus robots (#380).",
    ),
    "soccer.Module": Coverage(
        pages=(
            "soccer:inspection_modules",
            "soccer:inspection_module_edit",
            "soccer:inspection_module_delete",
            "soccer:robot_module_register",
            "soccer:robot_module_attach",
            "soccer:robot_module_detach",
        ),
    ),
    "soccer.Inspection": Coverage(
        pages=("soccer:robot_inspection",),
        admin_only="Editing or deleting a past day's inspection (#380).",
    ),
    "soccer.InspectionMeasurement": Coverage(
        pages=("soccer:robot_inspection",),
        admin_only="Same as Inspection (#380).",
    ),
    "soccer.RobotPhoto": Coverage(
        pages=("soccer:robot_photo_upload", "soccer:robot_photo_delete"),
        admin_only="Editing a caption after upload.",
    ),
}


def _admin_models() -> set[str]:
    labels = set()
    for model, model_admin in admin.site._registry.items():
        labels.add(model._meta.label)
        labels |= {inline.model._meta.label for inline in model_admin.inlines}
    return labels


def _route_names(patterns, namespace=""):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            prefix = f"{namespace}{pattern.namespace}:" if pattern.namespace else namespace
            yield from _route_names(pattern.url_patterns, prefix)
        elif pattern.name:
            yield namespace + pattern.name


def test_every_admin_model_is_accounted_for():
    registered = _admin_models()
    missing = sorted(registered - ADMIN_MODELS.keys())
    stale = sorted(ADMIN_MODELS.keys() - registered)
    assert not missing, (
        f"Newly in Django admin: {missing}. Production runs without admin: give each an "
        "in-app page, or an ADMIN_MODELS entry saying why admin-only is acceptable."
    )
    assert not stale, f"No longer in Django admin, drop from ADMIN_MODELS: {stale}"


def test_every_entry_names_pages_or_a_reason():
    empty = [
        label for label, cover in ADMIN_MODELS.items() if not (cover.pages or cover.admin_only)
    ]
    assert not empty


def test_named_pages_exist():
    with django_admin(False):  # the pages production has
        names = set(_route_names(get_resolver().url_patterns))
    unknown = {
        label: sorted(set(cover.pages) - names)
        for label, cover in ADMIN_MODELS.items()
        if set(cover.pages) - names
    }
    assert not unknown
