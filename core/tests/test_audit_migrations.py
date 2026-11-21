"""Guard for data migrations: each one that changes what a host or the public sees writes its
summary audit entry (``core.migration_audit.summary``), or is listed here with its reason.

Historical models do not fire auditlog, so a ``RunPython`` / ``RunSQL`` migration is invisible
to the audit log unless it writes an entry itself. This test scans every migration file:

- migrations already on ``origin/main`` (``PRE_STACK``, frozen once) are not judged;
- every other one that runs data code must call ``summary`` from ``core.migration_audit``, or be
  in ``EXEMPT_DATA_MIGRATIONS`` with a reason (re-encodings of a value that mean the same thing,
  models auditlog does not watch, schema-only steps, derived data).

Adding a migration that changes what a host or the public sees to the exempt list is not the
fix: write the summary entry. The list holds only what was judged a real re-encoding.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: Data migrations that were already on origin/main (0bf78553) when this guard was written.
PRE_STACK = frozenset(
    {
        "core/migrations/0002_email_as_username_and_external_ref.py",
        "core/migrations/0013_pendingtoast_level_check.py",
        "core/migrations/0016_seed_default_region.py",
        "core/migrations/0020_league_type.py",
        "core/migrations/0022_seed_system_mail_templates.py",
        "core/migrations/0026_remove_editor_membership.py",
        "core/migrations/0027_logentry_tournament_index.py",
        "soccer/migrations/0013_scheduletemplate.py",
        "soccer/migrations/0030_scheduletemplate_default_half_time_duration_and_more.py",
    }
)

#: Stack data migrations that write no summary entry, each with its reason.
EXEMPT_DATA_MIGRATIONS = {
    # Re-encodings: the same host decision, stored another way (audit B7-B10 and kin).
    "core/migrations/0031_region_slugs_in_code.py": "re-encodes each region FK as its slug",
    "core/migrations/0045_eventblock_leagues.py": "re-encodes a league FK as a many-to-many",
    "core/migrations/0047_event_blocks_to_events.py": (
        "carries old blocks into events, keeping who sees what (B10)"
    ),
    "core/migrations/0049_teamevent_labels.py": "kind blocked/soft becomes scheduling avoid/try (B10)",
    "core/migrations/0051_teamevent_scheduling_info.py": "info only becomes scheduling info (B10)",
    "core/migrations/0052_teamevent_fields.py": "one table becomes a list of one table",
    "core/migrations/0053_teamevent_publish_state.py": (
        "visibility becomes published/public, as it stood (B10)"
    ),
    "core/migrations/0054_teamevent_reminder_rules.py": (
        "an event's own lead time becomes its item rule, same minutes (B10)"
    ),
    "core/migrations/0052_volunteer_requests.py": "defaults for a new feature, switched off (B9)",
    "soccer/migrations/0052_stage_intake_places.py": "num_qualifiers becomes places 1-N (B8)",
    "soccer/migrations/0054_rest_threshold_minutes.py": (
        "free slots become the same rest in minutes"
    ),
    "soccer/migrations/0057_kicker_value_choice.py": "the same answer as a choice (B7)",
    "soccer/migrations/0058_inspection_mode.py": "the offer flag reset for a new feature (B9)",
    "soccer/migrations/0036_soccerstageconfig_third_place_match.py": (
        "records per stage what the tournament flag said or what was generated"
    ),
    "core/migrations/0077_requests_to_people.py": (
        "re-encodes each volunteer request as the requester's person with the same decision; "
        "it also links an unlinked person by e-mail, appends the request's leagues as wishes, "
        "and an approved person's older lower-status requests fold away (status never lowered), "
        "since the request list becomes the people list"
    ),
    "core/migrations/0074_system_mail_template_drop_surveys.py": (
        "rewords the site-wide system template (tournament=None): no tournament to log against"
    ),
    "soccer/migrations/0041_slot_length.py": (
        "upstream in collected/2026-11, so never edited: it rewrites the stored slot lengths "
        "(template, league and match durations plus the break), every effective gap unchanged; "
        "kept exempt: user OK 2026-11-07 (PR-05 a)"
    ),
    "rescue/migrations/0005_backfill_document_configs.py": "links rows to a config row, no value changes",
    "rescue/migrations/0011_items_are_rows.py": "renames material kinds into item rows, same settings",
    # Derived data: computed from values already saved, nothing a host chose.
    "core/migrations/0032_team_contacts.py": "contacts derived from the mentor and members text",
    "core/migrations/0037_stageround_paired_at.py": "a timestamp derived from created_at",
    "core/migrations/0055_teamevent_audience.py": (
        "re-encodes the scope fields as the audience; an old Everyone or discipline is marked "
        "teams_only, so every event reaches whom it reached"
    ),
    "soccer/migrations/0040_robotphoto_slots.py": "the photo's day derived from its upload time",
    "core/migrations/0080_role_sport_backfill.py": (
        "a league role's new sport column copied from its league's type"
    ),
    # Models auditlog does not watch.
    "core/migrations/0038_notifications.py": "OutboundEmail is unaudited; copies sport and name",
    "core/migrations/0044_outboundemail_types.py": "OutboundEmail is unaudited",
    # Schema only.
    "core/migrations/0058_logentry_involves_gin.py": "builds an index",
    "rescue/migrations/0006_document_config_required.py": "reverse guard only; no data written",
}


def _data_migrations():
    """``{relative path: calls summary}`` for every migration that runs data code."""
    found = {}
    for path in sorted(ROOT.glob("*/migrations/0*.py")):
        source = path.read_text(encoding="utf-8")
        if "RunPython" not in source and "RunSQL" not in source:
            continue
        tree = ast.parse(source)
        # ``from core.migration_audit import summary`` or ``from core import migration_audit``.
        imports_helper = any(
            isinstance(node, ast.ImportFrom)
            and (
                node.module == "core.migration_audit"
                or (
                    node.module == "core"
                    and any(alias.name == "migration_audit" for alias in node.names)
                )
            )
            for node in ast.walk(tree)
        )
        calls = any(
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == "summary")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "summary")
            )
            for node in ast.walk(tree)
        )
        found[path.relative_to(ROOT).as_posix()] = imports_helper and calls
    return found


def test_every_stack_data_migration_writes_a_summary_entry_or_is_exempt_with_a_reason():
    unaudited = [
        path
        for path, audited in _data_migrations().items()
        if path not in PRE_STACK and not audited and path not in EXEMPT_DATA_MIGRATIONS
    ]
    assert not unaudited, (
        "Data migrations with no summary audit entry (call core.migration_audit.summary per "
        "tournament; do not exempt a migration that changes what an organizer or the public sees): "
        + ", ".join(unaudited)
    )


def test_the_exempt_list_holds_only_real_data_migrations_without_a_summary():
    found = _data_migrations()
    stale = [path for path in EXEMPT_DATA_MIGRATIONS if path not in found]
    now_audited = [path for path in EXEMPT_DATA_MIGRATIONS if found.get(path)]
    overlap = sorted(PRE_STACK & set(EXEMPT_DATA_MIGRATIONS))
    assert not stale, f"exempt entries that are not data migrations (any more): {stale}"
    assert not now_audited, f"exempt entries that now write a summary; drop them: {now_audited}"
    assert not overlap, f"pre-stack migrations need no exemption: {overlap}"
    assert all(reason.strip() for reason in EXEMPT_DATA_MIGRATIONS.values())


def test_the_pre_stack_list_is_real_and_frozen():
    found = _data_migrations()
    assert set(found) >= PRE_STACK, sorted(PRE_STACK - set(found))


@pytest.mark.parametrize(
    "path",
    [
        "core/migrations/0061_team_country_to_regions.py",
        "soccer/migrations/0055_match_number.py",
        "soccer/migrations/0056_inspection_conditions.py",
        "soccer/migrations/0062_publish_matches_of_open_stages.py",
        "soccer/migrations/0064_snapshot_published_matches.py",
    ],
)
def test_the_table_b_migrations_call_the_helper(path):
    assert _data_migrations()[path] is True
