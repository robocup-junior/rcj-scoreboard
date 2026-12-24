"""Guard for data migrations: each one that changes what a host or the public sees writes its
summary audit entry (``core.activity.migration_audit.summary``), or is listed here with its reason.

Historical models do not fire auditlog, so a ``RunPython`` / ``RunSQL`` migration is invisible
to the audit log unless it writes an entry itself. This test scans every migration file: each one
that runs data code must call ``summary`` from ``core.activity.migration_audit``, or be in
``EXEMPT_DATA_MIGRATIONS`` with a reason (re-encodings of a value that mean the same thing,
models auditlog does not watch, schema-only steps, derived data).

Adding a migration that changes what a host or the public sees to the exempt list is not the
fix: write the summary entry. The list holds only what was judged a real re-encoding.
"""

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.sweep

ROOT = Path(__file__).resolve().parents[2]

#: Data migrations that write no summary entry, each with its reason.
EXEMPT_DATA_MIGRATIONS = {
    "core/migrations/0038_other_limitations.py": (
        "makes the archive trigger clear a new, still empty column too; changes no row"
    ),
    "core/migrations/0029_travel_times_on_person.py": (
        "moves the arrival and departure times from the bed request to its volunteer, unchanged"
    ),
    "core/migrations/0028_application_travel.py": (
        "adds a trigger that clears four new, still empty columns on archive; changes no row"
    ),
    "core/migrations/0023_language_codes.py": (
        "stores spoken languages as codes instead of English names; every page still shows the names"
    ),
    "core/migrations/0016_outboundemail_volunteer_person.py": (
        "links earlier volunteer mail to its volunteer in a new column no page shows, and sets "
        "its delete action on PostgreSQL"
    ),
    "core/migrations/0015_archive_policy.py": (
        "makes both archive triggers respect the deletion policy without changing personal data"
    ),
    "core/migrations/0013_accommodation.py": (
        "changes only PostgreSQL foreign key actions for the previous release"
    ),
    "core/migrations/0011_registration.py": (
        "installs delete rules and an archive trigger for the new registration fields"
    ),
    "core/migrations/0010_onsite.py": (
        "installs the archive trigger for the new dietary fields without changing existing data"
    ),
    "documents/migrations/0002_scoring_graph.py": (
        "fills the new internal template id (``uid``), which no host or visitor sees"
    ),
    "interviews/migrations/0002_scoring_graph.py": (
        "fills the new internal template id (``uid``), which no host or visitor sees"
    ),
    "core/migrations/0003_system_mail_templates_and_log_indexes.py": (
        "seeds the site-wide system mail templates of a new database (tournament=None: no "
        "tournament to log against) and builds two indexes"
    ),
    "core/migrations/0008_enquiries.py": (
        "sets the delete actions of the enquiry tables' foreign keys on PostgreSQL; no row changes"
    ),
    "core/migrations/0033_enquiry_without_tournament.py": (
        "sets the delete action of the enquiries' tournament again on PostgreSQL; no row changes"
    ),
    "core/migrations/0034_volunteer_profile.py": (
        "sets the delete action of the new profile table on PostgreSQL; no row changes"
    ),
    "core/migrations/0037_visa_letters.py": (
        "sets the delete actions of the new visa letter table on PostgreSQL; no row changes"
    ),
    "core/migrations/0012_volunteer_todo.py": (
        "dates the enquiries assigned before it to the migration in the new assigned_at, which "
        "no page shows"
    ),
    "core/migrations/0014_artwork_files.py": (
        "moves badge and standings artwork from database columns into files with the same bytes; "
        "what a host sees does not change"
    ),
}


helper = "core.activity.migration_audit"


def _data_migrations():
    """``{relative path: calls summary}`` for every migration that runs data code."""
    found = {}
    for path in sorted(ROOT.glob("*/migrations/0*.py")):
        source = path.read_text(encoding="utf-8")
        if "RunPython" not in source and "RunSQL" not in source:
            continue
        tree = ast.parse(source)
        # ``from core.activity.migration_audit import summary`` or ``from core.activity import migration_audit``.
        imports_helper = any(
            isinstance(node, ast.ImportFrom)
            and any(helper in (node.module, f"{node.module}.{alias.name}") for alias in node.names)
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


def test_every_data_migration_writes_a_summary_entry_or_is_exempt_with_a_reason():
    unaudited = [
        path
        for path, audited in _data_migrations().items()
        if not audited and path not in EXEMPT_DATA_MIGRATIONS
    ]
    assert not unaudited, (
        "Data migrations with no summary audit entry (call core.activity.migration_audit.summary per "
        "tournament; do not exempt a migration that changes what an organizer or the public sees): "
        + ", ".join(unaudited)
    )


def test_the_exempt_list_holds_only_real_data_migrations_without_a_summary():
    found = _data_migrations()
    stale = [path for path in EXEMPT_DATA_MIGRATIONS if path not in found]
    now_audited = [path for path in EXEMPT_DATA_MIGRATIONS if found.get(path)]
    assert not stale, f"exempt entries that are not data migrations (any more): {stale}"
    assert not now_audited, f"exempt entries that now write a summary; drop them: {now_audited}"
    assert all(reason.strip() for reason in EXEMPT_DATA_MIGRATIONS.values())
