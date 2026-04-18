# Team CRUD Views + CSV Import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship issue #12 — HTML CRUD views for `core.Team` plus a host-only CSV import flow at `/t/<slug>/leagues/<abbrev>/teams/import/`, backed by a pure parser module and a session-stashed preview/confirm flow.

**Architecture:** Class-based views in a new `core/team_views.py`, reusing `HostRequiredMixin`, `PublicOrMemberMixin`, and `_LeagueScopedMixin` from #9 / #11. Six new URL patterns appended to `core/tournament_urls.py` (`app_name="tournament"`). Two new forms in `core/forms.py` — `TeamForm` (ModelForm) for create/edit, `TeamImportUploadForm` (plain Form) for the upload size check. A new pure module `core/csv_import.py` exposes `parse_teams_csv(file_like, league) → ParsedImport` with whole-file errors, per-row validation, and upsert classification. The import flow uses two views — `TeamImportUploadView` (GET+POST upload; POST renders preview and, if all rows are valid, stashes the parsed payload under session key `team_import:<league.pk>`) and `TeamImportConfirmView` (POST-only; locks the league row, applies creates and sparse updates inside `transaction.atomic()`, clears the stash on success/failure). Audit-log registration for `Team` appended at the bottom of `core/models.py` (no migration). Top-level `Teams` nav entry is removed; the league detail page gains a "Teams" link in its card actions.

**Tech Stack:** Django 6.0, django-auditlog 3.x, django-countries 8.x, pytest-django, factory-boy, Bootstrap 5.3 (CDN), `uv` package manager, Python 3.14.

**Parent spec:** `docs/superpowers/specs/2026-04-19-team-crud-csv-import-design.md`

---

## File Structure

| File | Role |
|---|---|
| `core/models.py` | Append `auditlog.register(Team)` at module bottom |
| `core/forms.py` | Append `TeamForm` (ModelForm) and `TeamImportUploadForm` (plain Form) |
| `core/csv_import.py` | New — `parse_teams_csv(file_like, league)` returning `ParsedImport` |
| `core/team_views.py` | New — `TeamListView`, `TeamCreateView`, `TeamUpdateView`, `TeamDeleteView`, `TeamImportUploadView`, `TeamImportConfirmView` |
| `core/tournament_urls.py` | Append six new URL patterns |
| `core/tournament_views.py` | Remove disabled top-level `Teams` nav entry |
| `templates/league/detail.html` | Add "Teams" link in card actions |
| `templates/team/list.html` | New — team table with host chrome gated on `can_edit`, mentor columns gated on `can_see_member_fields` |
| `templates/team/form.html` | New — shared create/edit form |
| `templates/team/delete.html` | New — single-button delete confirmation |
| `templates/team/import_upload.html` | New — upload form |
| `templates/team/import_preview.html` | New — preview table + Confirm form |
| `core/tests/test_auditlog_registration.py` | Extend with Team smoke test |
| `core/tests/test_team_forms.py` | New — TeamForm + TeamImportUploadForm tests |
| `core/tests/test_csv_import.py` | New — pure parser tests |
| `core/tests/test_team_views.py` | New — list / create / update / delete view tests |
| `core/tests/test_team_import_views.py` | New — upload + confirm flow tests |

**Commit plan:** thirteen commits, one per task. Each commit leaves the suite green.

---

## Task 1 — Audit-log registration for Team

**Files:**
- Modify: `core/models.py`
- Modify: `core/tests/test_auditlog_registration.py`

- [ ] **Step 1: Write the failing test**

Append to `core/tests/test_auditlog_registration.py`:

```python
def test_creating_a_team_produces_an_audit_entry():
    from core.tests.factories import TeamFactory
    team = TeamFactory()
    entries = LogEntry.objects.get_for_object(team)
    assert entries.count() == 1
    assert entries.first().action == LogEntry.Action.CREATE


def test_updating_a_team_name_produces_an_audit_entry():
    from core.tests.factories import TeamFactory
    team = TeamFactory(name="Original")
    team.name = "Renamed"
    team.save()
    entries = LogEntry.objects.get_for_object(team)
    update_entries = [e for e in entries if e.action == LogEntry.Action.UPDATE]
    assert len(update_entries) == 1
    assert "name" in update_entries[0].changes_dict
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_auditlog_registration.py -v`
Expected: the two new tests fail with `assert 0 == 1` — no LogEntry rows exist because `Team` is not registered yet.

- [ ] **Step 3: Register `Team` in `core/models.py`**

Open `core/models.py`. At the bottom, find the registration block:

```python
auditlog.register(Tournament)
auditlog.register(League)
auditlog.register(Stage)
```

Append:

```python
auditlog.register(Team)  # noqa: E402
```

Also update the header comment's "Remaining #38 targets" line to drop `Team`:

Find:
```
# Remaining #38 targets (Match, StageEntry, Team, Referee, ApiToken) are
# unchanged.
```

Replace with:
```
# Team: issue #12 — shrinks #38's scope by one more model.
# Remaining #38 targets (Match, StageEntry, Referee, ApiToken) are
# unchanged.
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_auditlog_registration.py -v`
Expected: all tests pass.

Run the full core suite to confirm no regressions:

Run: `uv run pytest core/tests/ -q`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add core/models.py core/tests/test_auditlog_registration.py
git commit -F - <<'EOF'
feat(core): register Team with django-auditlog (#12)

Previously Team was listed among #38's registration targets; this
commit registers it now (alongside Tournament/League/Stage from #10/#11)
so every mutating view landing in #12 (create / update / delete / CSV
import) produces an audit trail without waiting for #38.

No migration: django-auditlog stores entries in its own table,
created in #10.

- Append auditlog.register(Team) at core/models.py module bottom
- Update the header comment's #38 remainder to drop Team
- Add 2 smoke tests covering create + update audit entries in
  test_auditlog_registration.py
EOF
```

---

## Task 2 — TeamForm + TeamImportUploadForm

**Files:**
- Modify: `core/forms.py`
- Create: `core/tests/test_team_forms.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_team_forms.py`:

```python
"""Tests for TeamForm and TeamImportUploadForm (issue #12)."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from core.forms import TeamForm, TeamImportUploadForm
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# TeamForm
# ---------------------------------------------------------------------------


def test_team_form_fields_do_not_include_league_or_external_ref():
    form = TeamForm()
    keys = list(form.fields.keys())
    assert "league" not in keys
    assert "external_ref" not in keys
    # Documented order from the spec §4.1
    assert keys == [
        "name",
        "country",
        "start_number",
        "seed",
        "mentor_name",
        "mentor_email",
        "members",
    ]


def test_team_form_saves_minimal_team():
    league = LeagueFactory()
    form = TeamForm(data={"name": "Robonauts", "country": "SK"})
    assert form.is_valid(), form.errors
    team = form.save(commit=False)
    team.league = league
    team.save()
    assert team.pk is not None
    assert team.name == "Robonauts"
    assert team.country.code == "SK"
    assert team.start_number is None
    assert team.seed is None
    assert team.mentor_name == ""
    assert team.mentor_email == ""
    assert team.members == ""


def test_team_form_rejects_blank_name():
    form = TeamForm(data={"name": "", "country": "SK"})
    assert not form.is_valid()
    assert "name" in form.errors


def test_team_form_rejects_blank_country():
    form = TeamForm(data={"name": "X", "country": ""})
    assert not form.is_valid()
    assert "country" in form.errors


def test_team_form_rejects_invalid_country_code():
    form = TeamForm(data={"name": "X", "country": "XX"})
    assert not form.is_valid()
    assert "country" in form.errors


def test_team_form_surfaces_league_name_uniqueness_as_error():
    league = LeagueFactory()
    TeamFactory(league=league, name="Existing")
    form = TeamForm(data={"name": "Existing", "country": "SK"}, instance=None)
    # Simulate view-side league assignment before validate_unique runs.
    form.instance.league = league
    assert not form.is_valid()
    assert "name" in form.errors or "__all__" in form.errors


def test_team_form_surfaces_league_start_number_uniqueness_as_error():
    league = LeagueFactory()
    TeamFactory(league=league, name="Other", start_number=7)
    form = TeamForm(data={"name": "New", "country": "SK", "start_number": 7})
    form.instance.league = league
    assert not form.is_valid()
    assert (
        "start_number" in form.errors
        or "__all__" in form.errors
    )


def test_team_form_allows_null_start_numbers_to_coexist():
    """Partial-index uniqueness: multiple null start_numbers are OK."""
    league = LeagueFactory()
    TeamFactory(league=league, name="A", start_number=None)
    form = TeamForm(data={"name": "B", "country": "SK"})
    form.instance.league = league
    assert form.is_valid(), form.errors


# ---------------------------------------------------------------------------
# TeamImportUploadForm
# ---------------------------------------------------------------------------


def test_upload_form_accepts_small_file():
    payload = b"name,country,seed,start_number,mentor_name,mentor_email,members\n"
    upload = SimpleUploadedFile("teams.csv", payload, content_type="text/csv")
    form = TeamImportUploadForm(files={"csv_file": upload})
    assert form.is_valid(), form.errors


def test_upload_form_rejects_file_over_1mb():
    # 1 MB + 1 byte
    payload = b"x" * (1024 * 1024 + 1)
    upload = SimpleUploadedFile("teams.csv", payload, content_type="text/csv")
    form = TeamImportUploadForm(files={"csv_file": upload})
    assert not form.is_valid()
    assert "csv_file" in form.errors


def test_upload_form_rejects_missing_file():
    form = TeamImportUploadForm(data={}, files={})
    assert not form.is_valid()
    assert "csv_file" in form.errors
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_team_forms.py -v`
Expected: `ImportError: cannot import name 'TeamForm' from 'core.forms'` (both classes missing).

- [ ] **Step 3: Add both forms to `core/forms.py`**

Open `core/forms.py`. Update the top import to include `Team`:

```python
from core.models import League, Region, Stage, Team, Tournament
```

At the bottom of the file, append:

```python
class TeamForm(forms.ModelForm):
    """Create or edit a team (same shape for both).

    ``league`` is set by the view, not the form: a hidden field would
    be tamperable via devtools, and view-level assignment is the
    authoritative boundary.
    """

    class Meta:
        model = Team
        fields = [
            "name",
            "country",
            "start_number",
            "seed",
            "mentor_name",
            "mentor_email",
            "members",
        ]
        widgets = {
            "members": forms.Textarea(attrs={"rows": 4}),
        }


class TeamImportUploadForm(forms.Form):
    """CSV upload for bulk team import.

    Plain Form (not ModelForm) — the preview/confirm flow writes Team
    rows itself; this form only validates the upload. The row-count
    cap is enforced in core.csv_import.parse_teams_csv, not here, since
    the form has no parse step.
    """

    csv_file = forms.FileField(
        label="CSV file",
        help_text="UTF-8 CSV with a header row. Max 1 MB, 500 rows.",
    )

    def clean_csv_file(self):
        f = self.cleaned_data["csv_file"]
        if f.size > 1024 * 1024:
            raise forms.ValidationError(
                "File too large (max 1 MB). Got %(size)s bytes.",
                params={"size": f.size},
            )
        return f
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_team_forms.py -v`
Expected: all 11 tests pass.

Run the full core suite to confirm no regressions:

Run: `uv run pytest core/tests/ -q`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add core/forms.py core/tests/test_team_forms.py
git commit -F - <<'EOF'
feat(core): add TeamForm and TeamImportUploadForm (#12)

Previously core.forms exposed only tournament, league, and stage
forms; this commit adds two more for issue #12.

TeamForm is the ModelForm shared by create and edit views. `league`
and `external_ref` are deliberately excluded so the view is the
authoritative source for the league assignment and the JSON bag
stays admin-owned.

TeamImportUploadForm is a plain Form that validates the uploaded
CSV's size before parsing. Row-count enforcement lives inside the
parser module (#12) because the form cannot know the row count
without parsing.

- Add TeamForm (ModelForm) with 7 fields; members as a 4-row Textarea
- Add TeamImportUploadForm (plain Form) with a 1 MB size cap
- Add 11 unit tests covering field membership, save happy path,
  required-field rejection, unique-constraint surfacing, and
  upload-size validation
EOF
```

---

## Task 3 — CSV parser module: skeleton + whole-file validation

**Files:**
- Create: `core/csv_import.py`
- Create: `core/tests/test_csv_import.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_csv_import.py`:

```python
"""Tests for core.csv_import.parse_teams_csv (issue #12).

Pure-parser tests: construct inputs via io.StringIO or io.BytesIO,
call parse_teams_csv directly, and assert on the ParsedImport
structure. No HTTP client, no session, no views.
"""

import io

import pytest

from core.csv_import import ParsedImport, ParsedRow, parse_teams_csv
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"


def _csv(rows: list[str]) -> io.BytesIO:
    """Build a BytesIO CSV with the standard header plus the given data rows."""
    body = HEADER + "\n" + "\n".join(rows) + ("\n" if rows else "")
    return io.BytesIO(body.encode("utf-8"))


# ---------------------------------------------------------------------------
# Return type contract
# ---------------------------------------------------------------------------


def test_parse_returns_ParsedImport_with_expected_attributes():
    league = LeagueFactory()
    result = parse_teams_csv(_csv([]), league)
    assert isinstance(result, ParsedImport)
    assert result.rows == []
    assert result.file_errors == []
    assert result.summary == {"create": 0, "update": 0, "error": 0}


# ---------------------------------------------------------------------------
# Whole-file errors
# ---------------------------------------------------------------------------


def test_parse_rejects_non_utf8_file():
    league = LeagueFactory()
    # 0xFF 0xFE is not valid UTF-8 on its own
    result = parse_teams_csv(io.BytesIO(b"\xff\xfe not utf8 \xff\xfe"), league)
    assert result.rows == []
    assert any("UTF-8" in err for err in result.file_errors)


def test_parse_rejects_missing_column():
    league = LeagueFactory()
    body = "name,country,seed,start_number,mentor_name,mentor_email\n"
    # members column missing
    result = parse_teams_csv(io.BytesIO(body.encode("utf-8")), league)
    assert result.rows == []
    assert any("members" in err for err in result.file_errors)


def test_parse_rejects_unknown_column():
    league = LeagueFactory()
    body = (
        "name,country,seed,start_number,mentor_name,mentor_email,members,extra\n"
    )
    result = parse_teams_csv(io.BytesIO(body.encode("utf-8")), league)
    assert result.rows == []
    assert any("extra" in err for err in result.file_errors)


def test_parse_rejects_over_500_rows():
    league = LeagueFactory()
    rows = [f"Team {i},SK,,,,,," for i in range(501)]  # 501 data rows
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows == []
    assert any("500" in err for err in result.file_errors)


def test_parse_accepts_exactly_500_rows():
    league = LeagueFactory()
    rows = [f"Team {i:03d},SK,,,,,," for i in range(500)]
    result = parse_teams_csv(_csv(rows), league)
    assert len(result.rows) == 500
    assert result.file_errors == []


def test_parse_short_circuits_when_file_errors_present():
    """If headers are wrong, no data rows should be parsed or returned."""
    league = LeagueFactory()
    body = "name,country\nalice,SK\nbob,US\n"
    result = parse_teams_csv(io.BytesIO(body.encode("utf-8")), league)
    assert result.rows == []
    assert result.summary == {"create": 0, "update": 0, "error": 0}


# ---------------------------------------------------------------------------
# Happy path smoke (full row-level tests live in Task 4/5)
# ---------------------------------------------------------------------------


def test_parse_happy_path_three_new_rows_smoke():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,,,,",
        "Bob,US,1,7,Mentor Bob,bob@example.test,Bob jr; Bobette",
        "Charlie,JP,,,,,",
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.file_errors == []
    assert len(result.rows) == 3
    assert all(r.action == "create" for r in result.rows)
    assert result.summary == {"create": 3, "update": 0, "error": 0}


def test_parse_row_numbers_are_1_based_with_header_as_row_1():
    league = LeagueFactory()
    rows = ["Alice,SK,,,,,", "Bob,US,,,,,"]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].row_number == 2
    assert result.rows[1].row_number == 3
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_csv_import.py -v`
Expected: `ImportError: No module named 'core.csv_import'` or equivalent — the module doesn't exist yet.

- [ ] **Step 3: Create `core/csv_import.py`**

```python
"""Pure CSV parser for bulk team import (issue #12).

``parse_teams_csv(file_like, league)`` returns a :class:`ParsedImport`
describing each row's action (``create`` / ``update`` / ``error``),
whole-file errors (bad headers, non-UTF-8, size caps), and a summary
tally. No DB writes, no session access, no request dependency —
testable via ``io.BytesIO`` without HTTP plumbing.

Tasks 3-5 build this module incrementally:

* Task 3 (this) — dataclasses, decode, header validation, row-count cap.
* Task 4 — per-row field validation.
* Task 5 — create-vs-update classification + within-file dup checks.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import IO

from core.models import League

EXPECTED_COLUMNS = frozenset(
    {
        "name",
        "country",
        "seed",
        "start_number",
        "mentor_name",
        "mentor_email",
        "members",
    }
)

MAX_ROWS = 500


@dataclass
class ParsedRow:
    """One data row's parse outcome.

    ``row_number`` is 1-based with the header as row 1, so the first
    data row is row 2.

    ``action`` is one of ``"create"`` / ``"update"`` / ``"error"``.
    ``data`` holds normalized field values (country upper-cased,
    integers parsed, whitespace stripped); error rows keep whatever
    was successfully normalized so the preview can still render the
    row cells.

    ``existing_pk`` is set when ``action == "update"`` (the pk of the
    Team that this row will update). ``errors`` is a per-field error
    map when ``action == "error"``.
    """

    row_number: int
    action: str
    data: dict
    existing_pk: int | None = None
    errors: dict[str, str] = field(default_factory=dict)


@dataclass
class ParsedImport:
    """The full parse result.

    ``rows`` holds one ParsedRow per data row, in CSV order (errors
    included — the preview renders them).
    ``file_errors`` is a list of whole-file error messages (bad
    headers, size cap, encoding). When non-empty, ``rows`` is empty
    and the upload view re-renders the upload form.
    ``summary`` is a tally of action counts used by the preview
    banner.
    """

    rows: list[ParsedRow]
    file_errors: list[str]
    summary: dict


def parse_teams_csv(file_like: IO[bytes], league: League) -> ParsedImport:
    """Parse and classify a team-import CSV.

    Short-circuits on whole-file errors: if the file is non-UTF-8, if
    the header set is wrong, or if the data-row count exceeds
    ``MAX_ROWS``, ``rows`` is empty and ``file_errors`` carries the
    reason.

    Per-row validation and classification land in Tasks 4-5.
    """
    # --- Decode ---
    raw = file_like.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ParsedImport(
            rows=[],
            file_errors=["File is not valid UTF-8."],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Parse CSV ---
    buf = io.StringIO(text)
    try:
        reader = csv.DictReader(buf)
        header = set(reader.fieldnames or [])
        data_rows = list(reader)
    except csv.Error as exc:
        return ParsedImport(
            rows=[],
            file_errors=[f"File is not valid CSV: {exc}"],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Header validation ---
    missing = sorted(EXPECTED_COLUMNS - header)
    extra = sorted(header - EXPECTED_COLUMNS)
    file_errors: list[str] = []
    if missing:
        file_errors.append(f"Missing columns: {', '.join(missing)}")
    if extra:
        file_errors.append(f"Unexpected columns: {', '.join(extra)}")
    if file_errors:
        return ParsedImport(
            rows=[],
            file_errors=file_errors,
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Row count cap ---
    if len(data_rows) > MAX_ROWS:
        return ParsedImport(
            rows=[],
            file_errors=[
                f"Too many rows ({len(data_rows)}). Max {MAX_ROWS} per import."
            ],
            summary={"create": 0, "update": 0, "error": 0},
        )

    # --- Per-row validation + classification (Tasks 4-5) ---
    # Task 3 stops here; no rows are parsed yet. Tasks 4 and 5 replace
    # this block with full row handling. Until then, any successful
    # header parse returns an empty rows list with an empty summary.
    rows: list[ParsedRow] = _validate_and_classify(data_rows, league)
    summary = {
        "create": sum(1 for r in rows if r.action == "create"),
        "update": sum(1 for r in rows if r.action == "update"),
        "error": sum(1 for r in rows if r.action == "error"),
    }
    return ParsedImport(rows=rows, file_errors=[], summary=summary)


def _validate_and_classify(data_rows, league):
    """Placeholder expanded in Tasks 4-5. Returns an empty list today.

    Split out as a named helper so the public ``parse_teams_csv`` does
    not churn across the three tasks; only this function grows.
    """
    del data_rows, league
    return []
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_csv_import.py -v`
Expected:

- `test_parse_returns_ParsedImport_with_expected_attributes` PASSES.
- `test_parse_rejects_non_utf8_file` PASSES.
- `test_parse_rejects_missing_column` PASSES.
- `test_parse_rejects_unknown_column` PASSES.
- `test_parse_rejects_over_500_rows` PASSES.
- `test_parse_short_circuits_when_file_errors_present` PASSES.
- `test_parse_happy_path_three_new_rows_smoke` **FAILS** — `_validate_and_classify` still returns `[]`; this test is completed by Task 4.
- `test_parse_row_numbers_are_1_based_with_header_as_row_1` **FAILS** — same reason.
- `test_parse_accepts_exactly_500_rows` **FAILS** — same reason; completed by Task 4.

The 6 whole-file / contract tests passing is the pass bar for Task 3. Mark the 3 classification tests with `@pytest.mark.xfail(reason="Completed in Task 4")` **or** leave them red and rely on Task 4 flipping them green. This plan leaves them red (no xfail) so Task 4 has a clear "fix these" signal.

Run: `uv run pytest core/tests/test_csv_import.py -v --tb=no 2>&1 | tail -10`
Expected: 6 passed, 3 failed. Document the 3 failures in the Task 3 commit message.

- [ ] **Step 5: Commit**

```bash
git add core/csv_import.py core/tests/test_csv_import.py
git commit -F - <<'EOF'
feat(core): add CSV parser skeleton + whole-file validation (#12)

Previously there was no bulk-import parser; this commit introduces
core/csv_import.py with the public ParsedImport / ParsedRow
dataclasses and the whole-file validation layer (decode, header
set check, row-count cap at 500). Per-row validation and upsert
classification land in the next two commits (Tasks 4 and 5 of the
#12 plan).

The module is pure (no DB writes, no session, no request) so its
tests construct inputs via io.BytesIO and assert on the returned
ParsedImport — no HTTP client needed.

- Add ParsedRow and ParsedImport dataclasses
- Implement decode, csv.DictReader, header set validation (missing
  + unexpected column enumeration), and MAX_ROWS=500 cap
- Add 8 parser tests; 6 pass in this commit (whole-file + contract),
  3 remain red as the pass-bar for Task 4 (row classification)
EOF
```

---

## Task 4 — CSV parser: per-row field validation

**Files:**
- Modify: `core/csv_import.py`
- Modify: `core/tests/test_csv_import.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_csv_import.py`:

```python
# ---------------------------------------------------------------------------
# Per-row validation
# ---------------------------------------------------------------------------


def test_row_with_blank_name_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv([",SK,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "name" in result.rows[0].errors


def test_row_with_blank_country_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors


def test_row_with_invalid_country_code_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,GRM,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors


def test_row_country_lowercase_is_normalized_to_upper():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,sk,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].data["country"] == "SK"


def test_row_with_non_integer_start_number_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,abc,,,"]), league)
    assert result.rows[0].action == "error"
    assert "start_number" in result.rows[0].errors


def test_row_with_non_integer_seed_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,xyz,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "seed" in result.rows[0].errors


def test_row_with_negative_integer_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,-1,,,"]), league)
    assert result.rows[0].action == "error"
    assert "start_number" in result.rows[0].errors


def test_row_with_blank_optional_integers_is_ok():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].data["seed"] is None
    assert result.rows[0].data["start_number"] is None


def test_row_with_invalid_mentor_email_is_error():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,,,not-an-email,"]), league)
    assert result.rows[0].action == "error"
    assert "mentor_email" in result.rows[0].errors


def test_row_with_blank_mentor_email_is_ok():
    league = LeagueFactory()
    result = parse_teams_csv(_csv(["Alice,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].data["mentor_email"] == ""


def test_row_strips_whitespace_on_every_cell():
    league = LeagueFactory()
    result = parse_teams_csv(
        _csv(["  Alice  ,  SK  , , , Bob Mentor , bob@example.test , Jr ; Ette "]),
        league,
    )
    assert result.rows[0].action == "create"
    data = result.rows[0].data
    assert data["name"] == "Alice"
    assert data["country"] == "SK"
    assert data["mentor_name"] == "Bob Mentor"
    assert data["mentor_email"] == "bob@example.test"
    assert data["members"] == "Jr ; Ette"


def test_row_members_over_4000_chars_is_error():
    league = LeagueFactory()
    big = "x" * 4001
    result = parse_teams_csv(_csv([f"Alice,SK,,,,,{big}"]), league)
    assert result.rows[0].action == "error"
    assert "members" in result.rows[0].errors


def test_row_name_over_120_chars_is_error():
    league = LeagueFactory()
    big = "x" * 121
    result = parse_teams_csv(_csv([f"{big},SK,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "name" in result.rows[0].errors


def test_row_mentor_name_over_200_chars_is_error():
    league = LeagueFactory()
    big = "x" * 201
    result = parse_teams_csv(_csv([f"Alice,SK,,,{big},,"]), league)
    assert result.rows[0].action == "error"
    assert "mentor_name" in result.rows[0].errors
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_csv_import.py -v --tb=no 2>&1 | tail -5`
Expected: most of the new tests fail (rows come back empty or untyped). The three red tests from Task 3 also remain red.

- [ ] **Step 3: Implement per-row validation in `core/csv_import.py`**

Add two imports at the top:

```python
from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django_countries import Countries
```

Replace the `_validate_and_classify` function with:

```python
_email_validator = EmailValidator()
_COUNTRIES = Countries()


def _validate_row(raw: dict, row_number: int) -> ParsedRow:
    """Validate one CSV row; return a ParsedRow with action=create or error.

    Classification (update vs create) is applied later by
    ``_validate_and_classify``; this helper only knows "is this row
    well-formed as a create candidate?" The distinction keeps the
    row-validation logic free of DB queries and therefore cheap to
    unit-test.
    """
    errors: dict[str, str] = {}
    data: dict = {}

    def _strip(key: str) -> str:
        return (raw.get(key) or "").strip()

    # name — required, max 120
    name = _strip("name")
    if not name:
        errors["name"] = "Required."
    elif len(name) > 120:
        errors["name"] = "Too long (max 120 characters)."
    data["name"] = name

    # country — required, valid ISO-2 (case-insensitive, normalized upper)
    country_raw = _strip("country")
    if not country_raw:
        errors["country"] = "Required."
    else:
        code = country_raw.upper()
        # django-countries `Countries()` exposes .countries dict keyed by
        # ISO-2 upper codes — membership check suffices.
        if code not in dict(_COUNTRIES):
            errors["country"] = f"Not a valid ISO-2 country code: {country_raw!r}"
        else:
            data["country"] = code

    # seed — optional positive int
    seed_raw = _strip("seed")
    if seed_raw == "":
        data["seed"] = None
    else:
        try:
            seed = int(seed_raw)
            if seed < 0:
                raise ValueError
            data["seed"] = seed
        except ValueError:
            errors["seed"] = f"Not a non-negative integer: {seed_raw!r}"

    # start_number — optional positive int
    sn_raw = _strip("start_number")
    if sn_raw == "":
        data["start_number"] = None
    else:
        try:
            sn = int(sn_raw)
            if sn < 0:
                raise ValueError
            data["start_number"] = sn
        except ValueError:
            errors["start_number"] = f"Not a non-negative integer: {sn_raw!r}"

    # mentor_name — optional, max 200
    mentor_name = _strip("mentor_name")
    if len(mentor_name) > 200:
        errors["mentor_name"] = "Too long (max 200 characters)."
    data["mentor_name"] = mentor_name

    # mentor_email — optional; validated when non-blank
    mentor_email = _strip("mentor_email")
    if mentor_email:
        try:
            _email_validator(mentor_email)
        except ValidationError:
            errors["mentor_email"] = f"Not a valid email: {mentor_email!r}"
    data["mentor_email"] = mentor_email

    # members — optional, max 4000 (TextField sanity cap)
    members = _strip("members")
    if len(members) > 4000:
        errors["members"] = "Too long (max 4000 characters)."
    data["members"] = members

    return ParsedRow(
        row_number=row_number,
        action="error" if errors else "create",
        data=data,
        errors=errors,
    )


def _validate_and_classify(data_rows, league):
    """Validate every row; classification lands in Task 5.

    Rows start classified as ``create`` (or ``error``); Task 5 will
    flip ``create`` → ``update`` when the team already exists, and
    add the within-file dup check.
    """
    del league  # used in Task 5
    rows: list[ParsedRow] = []
    for idx, raw in enumerate(data_rows, start=2):  # header is row 1
        rows.append(_validate_row(raw, row_number=idx))
    return rows
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_csv_import.py -v --tb=short 2>&1 | tail -30`
Expected:

- All 14 new row-validation tests pass.
- `test_parse_happy_path_three_new_rows_smoke` passes (now that rows land).
- `test_parse_row_numbers_are_1_based_with_header_as_row_1` passes.
- `test_parse_accepts_exactly_500_rows` passes.

Run the full core suite:

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add core/csv_import.py core/tests/test_csv_import.py
git commit -F - <<'EOF'
feat(core): add per-row validation to CSV parser (#12)

Previously core.csv_import only performed whole-file validation
(encoding, header set, row count); data rows were not inspected.
This commit adds per-row field validation that converts each data
row into a ParsedRow with action=create or action=error.

Row-level rules (spec §5.2 step 5):

- name: required, max 120 chars
- country: required, case-insensitive ISO-2 match, normalized upper
- seed / start_number: optional non-negative int; blank → None
- mentor_name: optional, max 200 chars
- mentor_email: optional; EmailValidator applied when non-blank
- members: optional, max 4000 chars (TextField sanity cap)
- All cells stripped of leading/trailing whitespace

Classification (create vs update) and within-file dup detection
ship in the next commit (Task 5).

- Extract _validate_row helper (pure, no DB access) for cheap unit
  testing
- Add django-countries Countries() lookup for ISO-2 vocabulary
- Add 14 row-validation tests; 3 previously-red smoke tests now pass
EOF
```

---

## Task 5 — CSV parser: upsert classification + within-file dup check

**Files:**
- Modify: `core/csv_import.py`
- Modify: `core/tests/test_csv_import.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_csv_import.py`:

```python
# ---------------------------------------------------------------------------
# Upsert classification (create vs update)
# ---------------------------------------------------------------------------


def test_row_matching_existing_team_name_is_update():
    from core.tests.factories import TeamFactory
    league = LeagueFactory()
    existing = TeamFactory(league=league, name="Robonauts")
    result = parse_teams_csv(_csv(["Robonauts,SK,,,,,"]), league)
    assert result.rows[0].action == "update"
    assert result.rows[0].existing_pk == existing.pk


def test_row_with_new_name_is_create():
    from core.tests.factories import TeamFactory
    league = LeagueFactory()
    TeamFactory(league=league, name="Existing")
    result = parse_teams_csv(_csv(["Newcomer,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].existing_pk is None


def test_row_matching_team_in_other_league_is_create_not_update():
    """Team names are unique per-league; a same-named team in a
    different league must not trigger an update classification."""
    from core.tests.factories import TeamFactory
    league = LeagueFactory()
    other_league = LeagueFactory()
    TeamFactory(league=other_league, name="Robonauts")
    result = parse_teams_csv(_csv(["Robonauts,SK,,,,,"]), league)
    assert result.rows[0].action == "create"
    assert result.rows[0].existing_pk is None


def test_summary_counts_creates_and_updates_separately():
    from core.tests.factories import TeamFactory
    league = LeagueFactory()
    TeamFactory(league=league, name="Existing1")
    TeamFactory(league=league, name="Existing2")
    rows = [
        "Existing1,SK,,,,,",   # update
        "Existing2,SK,,,,,",   # update
        "NewA,SK,,,,,",        # create
        "NewB,US,,,,,",        # create
        "NewC,JP,,,,,",        # create
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.summary == {"create": 3, "update": 2, "error": 0}


# ---------------------------------------------------------------------------
# Within-file duplicate detection
# ---------------------------------------------------------------------------


def test_duplicate_name_within_file_flags_both_rows_as_error():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,,,,",
        "Alice,US,,,,,",
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].action == "error"
    assert result.rows[1].action == "error"
    assert "name" in result.rows[0].errors
    assert "name" in result.rows[1].errors
    # Messages should name the duplicating row numbers so the host can
    # locate them in the CSV.
    assert "3" in result.rows[0].errors["name"]   # row 3 duplicates row 2
    assert "2" in result.rows[1].errors["name"]


def test_duplicate_nonnull_start_number_within_file_flags_both_rows():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,7,,,",
        "Bob,US,,7,,,",
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].action == "error"
    assert result.rows[1].action == "error"
    assert "start_number" in result.rows[0].errors
    assert "start_number" in result.rows[1].errors


def test_null_start_numbers_do_not_trigger_dup():
    league = LeagueFactory()
    rows = [
        "Alice,SK,,,,,",   # null start_number
        "Bob,US,,,,,",     # null start_number
    ]
    result = parse_teams_csv(_csv(rows), league)
    assert result.rows[0].action == "create"
    assert result.rows[1].action == "create"


def test_row_with_field_level_error_stays_error_even_if_classification_would_update():
    """A row that matches an existing team's name but also has an
    invalid country code must stay classified as error — field-level
    validation wins over upsert classification."""
    from core.tests.factories import TeamFactory
    league = LeagueFactory()
    TeamFactory(league=league, name="Robonauts")
    result = parse_teams_csv(_csv(["Robonauts,GRM,,,,,"]), league)
    assert result.rows[0].action == "error"
    assert "country" in result.rows[0].errors
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_csv_import.py -v --tb=no 2>&1 | tail -15`
Expected: the 8 new tests fail — existing rows come back as `action="create"` regardless of DB state, and within-file dups are not detected.

- [ ] **Step 3: Implement classification and dup detection**

Open `core/csv_import.py`. Replace the `_validate_and_classify` function with:

```python
def _validate_and_classify(data_rows, league):
    """Validate every row, classify create vs update, flag within-file dups."""
    rows: list[ParsedRow] = []
    for idx, raw in enumerate(data_rows, start=2):
        rows.append(_validate_row(raw, row_number=idx))

    # --- Upsert classification: flip "create" → "update" for rows
    #     whose name matches an existing team in this league.
    #     Gather candidate names, issue one SELECT.
    create_candidates = [r for r in rows if r.action == "create"]
    names = [r.data["name"] for r in create_candidates]
    if names:
        existing = {
            t.name: t.pk
            for t in league.teams.filter(name__in=names).only("pk", "name")
        }
        for row in create_candidates:
            pk = existing.get(row.data["name"])
            if pk is not None:
                row.action = "update"
                row.existing_pk = pk

    # --- Within-file duplicate detection (run AFTER classification so
    #     the final "action" reflects both row-level errors and dups).
    #     Duplicate NAME across rows → both flagged as error, regardless
    #     of whether they were previously create/update.
    name_rows: dict[str, list[ParsedRow]] = {}
    for row in rows:
        if row.action == "error":
            continue
        name_rows.setdefault(row.data["name"], []).append(row)
    for name, dup_rows in name_rows.items():
        if len(dup_rows) > 1:
            row_numbers = [r.row_number for r in dup_rows]
            for row in dup_rows:
                others = [str(n) for n in row_numbers if n != row.row_number]
                row.action = "error"
                row.errors["name"] = (
                    f"Duplicate of row(s) {', '.join(others)} in this file."
                )

    # --- Duplicate non-null start_number across rows → same treatment.
    sn_rows: dict[int, list[ParsedRow]] = {}
    for row in rows:
        if row.action == "error":
            continue
        sn = row.data.get("start_number")
        if sn is None:
            continue
        sn_rows.setdefault(sn, []).append(row)
    for sn, dup_rows in sn_rows.items():
        if len(dup_rows) > 1:
            row_numbers = [r.row_number for r in dup_rows]
            for row in dup_rows:
                others = [str(n) for n in row_numbers if n != row.row_number]
                row.action = "error"
                row.errors["start_number"] = (
                    f"Duplicate start_number {sn} with row(s) "
                    f"{', '.join(others)} in this file."
                )

    return rows
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_csv_import.py -v --tb=short`
Expected: all 29 tests pass.

Run the full core suite:

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add core/csv_import.py core/tests/test_csv_import.py
git commit -F - <<'EOF'
feat(core): classify CSV rows as create/update + detect dups (#12)

Previously every well-formed row was classified as "create". This
commit adds the upsert classification that flips create → update
when a row's name matches an existing team in the target league,
plus within-file duplicate detection for name and non-null
start_number collisions (both rows flagged as error with the
sibling row numbers named in the error message, so the host can
locate both in their CSV).

- One SELECT per parse (not per row) for existing-team lookup
- Classification runs BEFORE dup detection so within-file dups
  override update classification too (a row that duplicates its
  sibling is an error, not an overwrite)
- Row-level field errors continue to win over classification —
  invalid country + existing name stays an error, not an update
- Add 8 classification + dup-detection tests
EOF
```

---

## Task 6 — Remove top-level `Teams` nav entry

**Files:**
- Modify: `core/tournament_views.py`
- Modify: `core/tests/test_tournament_views.py` (one small assertion touch-up if present)

- [ ] **Step 1: Check the current nav test expectations**

Run: `uv run grep -n 'Teams' core/tests/test_tournament_views.py || true`

If any test asserts that a `Teams` nav label exists (as a disabled entry), it will need an update. If no match, no test change is needed.

- [ ] **Step 2: Remove the nav entry**

Open `core/tournament_views.py`. Find the `_BASE_NAV_ITEMS` tuple near line 59-69. Remove the line:

```python
    NavItem("Teams", None, False, tracking_issue=12),
```

(The `Leagues` line stays enabled above it; `Referees`, `Schedule`, etc. remain unchanged.)

- [ ] **Step 3: Update any test expectations**

If Step 1 found a test referencing the `Teams` label as a nav item, update it to remove that assertion. Teams are nested under leagues (mirroring how `Stages` was handled in #11), so they have no top-level nav entry.

- [ ] **Step 4: Run tests**

Run: `uv run pytest core/tests/ -q`
Expected: all green.

Also sanity-check manually:

Run: `uv run pytest core/tests/test_tournament_views.py -v`
Expected: all pass; dashboard / list pages render without a "Teams" sidebar item (they now show Venues, Leagues, Referees, Schedule, Matches, Standings, Publish).

- [ ] **Step 5: Commit**

```bash
git add core/tournament_views.py core/tests/test_tournament_views.py
git commit -F - <<'EOF'
refactor(core): drop top-level Teams nav entry (#12)

Teams are nested under leagues (both structurally and in the URL
pattern /t/<slug>/leagues/<abbrev>/teams/), so a top-level "Teams"
tab in the tournament sidebar is misleading. Mirroring how #11
removed the top-level "Stages" entry, this commit deletes the
disabled Teams placeholder from _BASE_NAV_ITEMS.

The league detail page gains a "Teams" link in its card actions in
a later commit (Task 13) so hosts still reach the team views via
the natural nesting.

- Remove NavItem("Teams", ...) from _BASE_NAV_ITEMS
- Drop any test assertion that relied on the placeholder
EOF
```

---

## Task 7 — `TeamListView` + `team/list.html` + URL

**Files:**
- Create: `core/team_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/team/list.html`
- Create: `core/tests/test_team_views.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_team_views.py`:

```python
"""Tests for Team list / create / update / delete views (#12).

Import views land in a separate file (test_team_import_views.py).
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# TeamListView
# ---------------------------------------------------------------------------


def _list_url(tournament, league):
    return reverse(
        "tournament:team_list",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def test_list_view_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Visible Team")
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Visible Team" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league)
    response = client.get(_list_url(t, league))
    assert response.status_code == 404


def test_list_view_private_visible_to_member(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(user)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200


def test_list_view_hides_mentor_columns_for_anon(client):
    """Anonymous viewers of a public tournament see name/country but
    not mentor_name / members."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, mentor_name="Parent Name")
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Parent Name" not in response.content


def test_list_view_shows_mentor_columns_for_member(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, mentor_name="Parent Name")
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(user)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Parent Name" in response.content


def test_list_view_shows_host_chrome_for_host(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"New team" in response.content
    assert b"Import CSV" in response.content


def test_list_view_hides_host_chrome_for_editor(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(editor)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"New team" not in response.content
    assert b"Import CSV" not in response.content


def test_list_view_empty_state_for_host(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"No teams yet" in response.content


def test_list_view_404s_on_unknown_league_abbrev(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:team_list",
        kwargs={"slug": t.slug, "abbrev": "BOGUS"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_list_view_teams_are_alphabetical(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Zed")
    TeamFactory(league=league, name="Alpha")
    TeamFactory(league=league, name="Mid")
    response = client.get(_list_url(t, league))
    body = response.content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_team_views.py -v --tb=no 2>&1 | tail -5`
Expected: all fail with `NoReverseMatch: Reverse for 'team_list' not found`.

- [ ] **Step 3: Create `core/team_views.py`**

```python
"""HTML class-based views for Team CRUD and CSV import (issue #12).

Read views use ``PublicOrMemberMixin`` so editors and anonymous viewers
of public tournaments can see the roster. All mutating views use
``HostRequiredMixin`` — per Phase 1 policy (see memory:
feedback_editor_role_phase1.md), editors are scorekeeper-only and
cannot CRUD teams. Every view composes ``_LeagueScopedMixin`` to
resolve ``self.get_league()`` from the ``<abbrev>`` URL kwarg.
"""

from django.views.generic import ListView

from core.mixins import PublicOrMemberMixin, _LeagueScopedMixin
from core.scopes import can_edit_tournament, can_enter_results
from core.tournament_views import _nav_items


class TeamListView(PublicOrMemberMixin, _LeagueScopedMixin, ListView):
    """Roster for one league.

    Visible to anyone who can see the tournament (public for public
    tournaments, members for private). Host-only chrome (New / Import /
    Edit / Delete buttons) is template-gated on ``can_edit``. Mentor /
    members columns are template-gated on ``can_see_member_fields`` so
    anonymous viewers of a public tournament do not see PII about
    minors.
    """

    template_name = "team/list.html"
    context_object_name = "teams"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["can_see_member_fields"] = (
            self.request.user.is_authenticated
            and can_enter_results(self.request.user, self.tournament)
        )
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx
```

- [ ] **Step 4: Add the URL pattern**

Open `core/tournament_urls.py`. Update the top import:

```python
from core import league_views, team_views, tournament_views
```

Append at the end of `urlpatterns` (after `stage_delete`):

```python
    path(
        "leagues/<str:abbrev>/teams/",
        team_views.TeamListView.as_view(),
        name="team_list",
    ),
```

- [ ] **Step 5: Create the list template**

Create `templates/team/list.html`:

```django
{% extends "tournament/_base_tournament.html" %}
{% load i18n %}

{% block tournament_actions %}
  {% if can_edit %}
    <a class="btn btn-outline-secondary btn-sm me-2"
       href="{% url 'tournament:team_import' slug=tournament.slug abbrev=league.abbrev %}">Import CSV</a>
    <a class="btn btn-primary btn-sm"
       href="{% url 'tournament:team_create' slug=tournament.slug abbrev=league.abbrev %}">New team</a>
  {% endif %}
{% endblock %}

{% block tournament_content %}
<h2 class="h4 mb-3">Teams — {{ league.abbrev }}</h2>

{% if teams %}
  <table class="table table-sm align-middle">
    <thead>
      <tr>
        <th scope="col">Name</th>
        <th scope="col">Country</th>
        <th scope="col" class="text-end">Start #</th>
        <th scope="col" class="text-end">Seed</th>
        {% if can_see_member_fields %}
          <th scope="col">Mentor</th>
          <th scope="col">Members</th>
        {% endif %}
        {% if can_edit %}<th scope="col" class="text-end">Actions</th>{% endif %}
      </tr>
    </thead>
    <tbody>
      {% for team in teams %}
        <tr>
          <td>{{ team.name }}</td>
          <td>
            <span title="{{ team.country.name }}">{{ team.country.code }}</span>
          </td>
          <td class="text-end">{{ team.start_number|default:"—" }}</td>
          <td class="text-end">{{ team.seed|default:"—" }}</td>
          {% if can_see_member_fields %}
            <td>
              {% if team.mentor_name %}{{ team.mentor_name }}{% endif %}
              {% if team.mentor_email %}
                <br><small class="text-muted">{{ team.mentor_email }}</small>
              {% endif %}
            </td>
            <td>
              {% if team.members %}<small>{{ team.members|linebreaksbr }}</small>{% endif %}
            </td>
          {% endif %}
          {% if can_edit %}
            <td class="text-end">
              <span class="btn-group btn-group-sm">
                <a class="btn btn-outline-secondary"
                   href="{% url 'tournament:team_edit' slug=tournament.slug abbrev=league.abbrev pk=team.pk %}">Edit</a>
                <a class="btn btn-outline-danger"
                   href="{% url 'tournament:team_delete' slug=tournament.slug abbrev=league.abbrev pk=team.pk %}">Delete</a>
              </span>
            </td>
          {% endif %}
        </tr>
      {% endfor %}
    </tbody>
  </table>
{% else %}
  <p class="text-muted">
    No teams yet.
    {% if can_edit %}
      <a href="{% url 'tournament:team_create' slug=tournament.slug abbrev=league.abbrev %}">Add one manually</a>
      or
      <a href="{% url 'tournament:team_import' slug=tournament.slug abbrev=league.abbrev %}">import a CSV</a>.
    {% endif %}
  </p>
{% endif %}
{% endblock %}
```

**Note:** the template references `team_create`, `team_edit`, `team_delete`, and `team_import` URL names which do not yet exist. Each is added in its respective upcoming task. To keep this task's commit green, the template uses those names unconditionally — Django only evaluates `{% url %}` at render time, and the tests in Step 1 do not POST or click through to those URLs. **But `{% url %}` at render time WILL raise `NoReverseMatch` at render, failing the tests.**

Fix: the template must avoid referencing the other URL names until they exist. Replace the Actions block in the template above with `href="#"` placeholders gated by a comment documenting the replacement in later tasks:

```django
          {% if can_edit %}
            <td class="text-end">
              <span class="btn-group btn-group-sm">
                {# team_edit URL lands in Task 9 #}
                <a class="btn btn-outline-secondary disabled" aria-disabled="true" href="#">Edit</a>
                {# team_delete URL lands in Task 10 #}
                <a class="btn btn-outline-danger disabled" aria-disabled="true" href="#">Delete</a>
              </span>
            </td>
          {% endif %}
```

Similarly, replace the `{% block tournament_actions %}` block's inner buttons with disabled placeholders (text still shows so "New team" / "Import CSV" assertions pass):

```django
{% block tournament_actions %}
  {% if can_edit %}
    {# team_import URL lands in Task 11 #}
    <button type="button" class="btn btn-outline-secondary btn-sm me-2 disabled">Import CSV</button>
    {# team_create URL lands in Task 8 #}
    <button type="button" class="btn btn-primary btn-sm disabled">New team</button>
  {% endif %}
{% endblock %}
```

And replace the empty-state block's anchors with plain text spans until Tasks 8 and 11 land:

```django
{% else %}
  <p class="text-muted">
    No teams yet.
    {% if can_edit %}
      Add one manually or import a CSV (buttons light up as later tasks complete).
    {% endif %}
  </p>
{% endif %}
```

Task 8 re-enables the New team button + anchor. Task 10 re-enables the Edit / Delete per-row buttons. Task 11 re-enables the Import CSV button + the empty-state anchor.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_team_views.py -v`
Expected: all 10 tests pass.

Run the full core suite:

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 7: Commit**

```bash
git add core/team_views.py core/tournament_urls.py templates/team/list.html core/tests/test_team_views.py
git commit -F - <<'EOF'
feat(core): add TeamListView + team list template (#12)

Previously there was no team list; this commit adds the read-only
team roster at /t/<slug>/leagues/<abbrev>/teams/ and the first
CBV of the new core/team_views.py module.

The list view uses PublicOrMemberMixin (same as LeagueListView):
anyone who can see the tournament can see the roster. Host-only
chrome (New team, Import CSV, per-row Edit/Delete) is template-gated
on can_edit. Mentor name / email / members columns are gated on
can_see_member_fields, computed from scopes.can_enter_results —
members (editors + hosts + region admins + site admins) see them;
anonymous viewers of a public tournament do not.

New team / Import CSV / Edit / Delete buttons render as disabled
placeholders in this commit; later tasks re-enable them as their
URL names are added (Task 8: create, Task 10: edit/delete, Task 11:
import).

- Add core/team_views.py with TeamListView
- Add /t/<slug>/leagues/<abbrev>/teams/ URL pattern
- Add templates/team/list.html with Bootstrap table + mentor-column
  gating + placeholder action buttons
- Add 10 view tests covering visibility, PII gating, host chrome,
  unknown-abbrev 404, and alphabetical ordering
EOF
```

---

## Task 8 — `TeamCreateView` + `team/form.html` + URL

**Files:**
- Modify: `core/team_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/team/form.html`
- Modify: `core/tests/test_team_views.py`
- Modify: `templates/team/list.html` (re-enable "New team" button)

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_team_views.py`:

```python
# ---------------------------------------------------------------------------
# TeamCreateView
# ---------------------------------------------------------------------------


def _create_url(tournament, league):
    return reverse(
        "tournament:team_create",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def test_create_view_anon_on_private_404s(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    response = client.get(_create_url(t, league))
    assert response.status_code == 404


def test_create_view_anon_on_public_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    response = client.get(_create_url(t, league))
    assert response.status_code == 302
    assert "/accounts/login" in response.url


def test_create_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(editor)
    response = client.get(_create_url(t, league))
    assert response.status_code == 403


def test_create_view_host_get_returns_form(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.get(_create_url(t, league))
    assert response.status_code == 200
    assert b"name" in response.content.lower()


def test_create_view_host_post_happy_path_creates_team(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.post(
        _create_url(t, league),
        data={
            "name": "Robonauts",
            "country": "SK",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 302
    assert response.url == _list_url(t, league)
    assert league.teams.filter(name="Robonauts").exists()


def test_create_view_duplicate_name_rerenders_with_error(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Existing")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.post(
        _create_url(t, league),
        data={
            "name": "Existing",
            "country": "SK",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 200
    assert league.teams.filter(name="Existing").count() == 1


def test_create_view_duplicate_start_number_rerenders_with_error(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="First", start_number=7)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.post(
        _create_url(t, league),
        data={
            "name": "Second",
            "country": "SK",
            "start_number": "7",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 200
    assert not league.teams.filter(name="Second").exists()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_team_views.py -v --tb=no 2>&1 | tail -10`
Expected: the 7 new tests fail with `NoReverseMatch: team_create`.

- [ ] **Step 3: Add `TeamCreateView` to `core/team_views.py`**

At the top, expand the imports:

```python
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import ListView
from django.views.generic.edit import CreateView

from core.forms import TeamForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.scopes import can_edit_tournament, can_enter_results
from core.tournament_views import _nav_items
```

Append (after `TeamListView`):

```python
class TeamCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new team in the current league. Host-only.

    ``league`` is set in ``form_valid``; the form does not expose it
    so devtools cannot rewrite the hidden field. The race-safety
    `IntegrityError` catch mirrors LeagueCreateView: `validate_unique`
    catches the common collision, but two concurrent inserts can
    both pass validation and collide at the DB layer on
    `(league, name)` or `(league, start_number)` — surface as a
    form-level error rather than a 500.
    """

    form_class = TeamForm
    template_name = "team/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New team in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        form.instance.league = self.get_league()
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            form.add_error(
                None,
                "A team with this name or start_number already exists in "
                "this league. Try a different value.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:team_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )
```

- [ ] **Step 4: Add the URL**

Open `core/tournament_urls.py`. Append after `team_list`:

```python
    path(
        "leagues/<str:abbrev>/teams/new/",
        team_views.TeamCreateView.as_view(),
        name="team_create",
    ),
```

- [ ] **Step 5: Create `templates/team/form.html`**

```django
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">{{ form_title }}</h2>
<form method="post" novalidate>
  {% csrf_token %}
  {% if form.non_field_errors %}
    <div class="alert alert-danger" role="alert">
      {{ form.non_field_errors }}
    </div>
  {% endif %}
  {% for field in form %}
    {% include "tournament/_form_field.html" with field=field %}
  {% endfor %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-primary">{{ submit_label }}</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 6: Re-enable the "New team" button in `templates/team/list.html`**

Replace the placeholder in the `tournament_actions` block:

```django
{% block tournament_actions %}
  {% if can_edit %}
    {# team_import URL lands in Task 11 #}
    <button type="button" class="btn btn-outline-secondary btn-sm me-2 disabled">Import CSV</button>
    <a class="btn btn-primary btn-sm"
       href="{% url 'tournament:team_create' slug=tournament.slug abbrev=league.abbrev %}">New team</a>
  {% endif %}
{% endblock %}
```

And the empty-state anchor:

```django
{% else %}
  <p class="text-muted">
    No teams yet.
    {% if can_edit %}
      <a href="{% url 'tournament:team_create' slug=tournament.slug abbrev=league.abbrev %}">Add one manually</a>
      (CSV import activates in a later commit).
    {% endif %}
  </p>
{% endif %}
```

- [ ] **Step 7: Run tests**

Run: `uv run pytest core/tests/test_team_views.py -v`
Expected: all 17 tests pass (10 from Task 7 + 7 new).

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 8: Commit**

```bash
git add core/team_views.py core/tournament_urls.py templates/team/form.html templates/team/list.html core/tests/test_team_views.py
git commit -F - <<'EOF'
feat(core): add TeamCreateView + shared team form template (#12)

Previously teams could only be added via Django admin; this commit
adds the host-facing create view at
/t/<slug>/leagues/<abbrev>/teams/new/ and the shared team/form.html
template (also used by TeamUpdateView in the next commit).

The form does not expose `league` or `external_ref`: league is
assigned in form_valid from the URL (the authoritative boundary,
not a hidden field), and external_ref stays admin-owned for
ecosystem sync integrations. The `IntegrityError` catch inside
transaction.atomic() mirrors LeagueCreateView's pattern — the
narrow race between validate_unique and the DB insert surfaces as
a form-level error, not a 500.

- Add TeamCreateView (HostRequiredMixin + _LeagueScopedMixin)
- Add /t/<slug>/leagues/<abbrev>/teams/new/ URL pattern
- Create templates/team/form.html (shared with edit)
- Re-enable the "New team" button + empty-state anchor in list.html
- Add 7 view tests covering auth gates and POST behavior
EOF
```

---

## Task 9 — `TeamUpdateView` + URL

**Files:**
- Modify: `core/team_views.py`
- Modify: `core/tournament_urls.py`
- Modify: `core/tests/test_team_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_team_views.py`:

```python
# ---------------------------------------------------------------------------
# TeamUpdateView
# ---------------------------------------------------------------------------


def _edit_url(tournament, league, team):
    return reverse(
        "tournament:team_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": team.pk,
        },
    )


def test_update_view_host_get_returns_form_prefilled(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Original", country="SK")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.get(_edit_url(t, league, team))
    assert response.status_code == 200
    assert b"Original" in response.content


def test_update_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(editor)
    response = client.get(_edit_url(t, league, team))
    assert response.status_code == 403


def test_update_view_host_post_updates_team(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Original", country="SK")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.post(
        _edit_url(t, league, team),
        data={
            "name": "Renamed",
            "country": "US",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 302
    team.refresh_from_db()
    assert team.name == "Renamed"
    assert team.country.code == "US"


def test_update_view_pk_from_another_league_404s(client):
    """URL tampering — a pk whose league does not match the URL
    <abbrev> must 404 instead of editing the wrong team."""
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="AA")
    league_b = LeagueFactory(tournament=t, abbrev="BB")
    team_in_b = TeamFactory(league=league_b)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    # Use league_a's abbrev in the URL but team_in_b's pk.
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": t.slug, "abbrev": league_a.abbrev, "pk": team_in_b.pk},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_update_view_post_collision_rerenders(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Taken")
    team = TeamFactory(league=league, name="Mine")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.post(
        _edit_url(t, league, team),
        data={
            "name": "Taken",
            "country": "SK",
            "start_number": "",
            "seed": "",
            "mentor_name": "",
            "mentor_email": "",
            "members": "",
        },
    )
    assert response.status_code == 200
    team.refresh_from_db()
    assert team.name == "Mine"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_team_views.py -v --tb=no 2>&1 | tail -5`
Expected: 5 new tests fail on `NoReverseMatch: team_edit`.

- [ ] **Step 3: Add `TeamUpdateView` to `core/team_views.py`**

Update the top import to add `UpdateView`:

```python
from django.views.generic.edit import CreateView, UpdateView
```

Append after `TeamCreateView`:

```python
class TeamUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a team. Host-only.

    URL tampering ("edit pk=42 under league=IR even though pk=42 is
    in league=VIS") 404s instead of editing the wrong team — the
    queryset scopes to self.get_league().teams so a cross-league pk
    simply does not match.
    """

    form_class = TeamForm
    template_name = "team/form.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit team: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:team_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                None,
                "A team with this name or start_number already exists in "
                "this league. Try a different value.",
            )
            return self.form_invalid(form)
```

- [ ] **Step 4: Add the URL**

Open `core/tournament_urls.py`. Append after `team_create`:

```python
    path(
        "leagues/<str:abbrev>/teams/<int:pk>/edit/",
        team_views.TeamUpdateView.as_view(),
        name="team_edit",
    ),
```

- [ ] **Step 5: Run tests**

Run: `uv run pytest core/tests/test_team_views.py -v`
Expected: 22 tests pass (17 prior + 5 new).

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 6: Commit**

```bash
git add core/team_views.py core/tournament_urls.py core/tests/test_team_views.py
git commit -F - <<'EOF'
feat(core): add TeamUpdateView (#12)

Previously teams could be created via the host UI (Task 8) but
editing required admin. This commit adds the host-facing edit view
at /t/<slug>/leagues/<abbrev>/teams/<int:pk>/edit/, reusing
templates/team/form.html from Task 8.

URL tampering is handled by get_queryset() scoping to
self.get_league().teams, so a pk from a different league 404s
instead of editing the wrong row. The IntegrityError catch matches
Task 8's pattern for concurrent-rename races.

- Add TeamUpdateView (HostRequiredMixin + _LeagueScopedMixin)
- Add /t/<slug>/leagues/<abbrev>/teams/<int:pk>/edit/ URL pattern
- Add 5 view tests covering auth gates, cross-league pk 404, happy
  path update, and name collision rerender
EOF
```

---

## Task 10 — `TeamDeleteView` + `team/delete.html` + URL + re-enable Edit/Delete buttons

**Files:**
- Modify: `core/team_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/team/delete.html`
- Modify: `templates/team/list.html`
- Modify: `core/tests/test_team_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_team_views.py`:

```python
# ---------------------------------------------------------------------------
# TeamDeleteView
# ---------------------------------------------------------------------------


def _delete_url(tournament, league, team):
    return reverse(
        "tournament:team_delete",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": team.pk,
        },
    )


def test_delete_view_get_shows_confirmation(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Goner")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.get(_delete_url(t, league, team))
    assert response.status_code == 200
    assert b"Goner" in response.content


def test_delete_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(editor)
    response = client.get(_delete_url(t, league, team))
    assert response.status_code == 403


def test_delete_view_host_post_deletes_team(client):
    from core.models import Team
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Goner")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.post(_delete_url(t, league, team))
    assert response.status_code == 302
    assert response.url == _list_url(t, league)
    assert not Team.objects.filter(pk=team.pk).exists()


def test_delete_view_blocked_when_team_has_stage_entry(client):
    """PROTECT via StageEntry.team blocks deletion; the view catches
    ProtectedError and re-renders with an error message."""
    from core.models import Team
    from core.tests.factories import StageEntryFactory, StageFactory
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league, name="Rooted")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage, team=team)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.post(_delete_url(t, league, team))
    # ProtectedError → re-render confirmation page with error
    assert response.status_code == 200
    assert Team.objects.filter(pk=team.pk).exists()
    assert b"cannot be deleted" in response.content.lower()


def test_delete_view_http_DELETE_is_rejected(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    response = client.delete(_delete_url(t, league, team))
    assert response.status_code == 405


def test_delete_view_pk_from_another_league_404s(client):
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="AA")
    league_b = LeagueFactory(tournament=t, abbrev="BB")
    team_in_b = TeamFactory(league=league_b)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=t, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)
    url = reverse(
        "tournament:team_delete",
        kwargs={"slug": t.slug, "abbrev": league_a.abbrev, "pk": team_in_b.pk},
    )
    response = client.get(url)
    assert response.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_team_views.py -v --tb=no 2>&1 | tail -5`
Expected: 6 new tests fail on `NoReverseMatch: team_delete`.

- [ ] **Step 3: Add `TeamDeleteView` to `core/team_views.py`**

Update the top imports to add `ProtectedError` and `DeleteView`:

```python
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.views.generic.edit import CreateView, DeleteView, UpdateView
```

Append after `TeamUpdateView`:

```python
class TeamDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a team. Host-only.

    PROTECT via StageEntry.team (and Match.* when #16 lands) blocks
    the DB-level cascade once the team is in play, so we do not need
    a typed-name confirmation gate — a misclick before any stage
    entry exists is recoverable (re-create via form or re-import).

    HTTP DELETE is stripped from http_method_names for consistency
    with League/Stage delete: Django's DeletionMixin.delete() is
    wired to dispatch independently of post(), so keeping DELETE
    available would bypass the confirmation page with a raw HTTP
    DELETE + CSRF token.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "team/delete.html"
    pk_url_kwarg = "pk"
    context_object_name = "team"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["stage_entry_count"] = self.object.stage_entries.count()
        # Match-count cannot be computed until #16 adds the Match model
        # with a FK to Team. Until then, zero is the accurate placeholder.
        ctx["match_count"] = 0
        ctx.setdefault("delete_error", None)
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:team_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except ProtectedError:
            self.object = self.get_object()
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This team cannot be deleted because it is entered "
                "in one or more stages. Withdraw its stage entries "
                "first, or delete the stage."
            )
            return self.render_to_response(ctx)
```

- [ ] **Step 4: Add the URL**

Open `core/tournament_urls.py`. Append after `team_edit`:

```python
    path(
        "leagues/<str:abbrev>/teams/<int:pk>/delete/",
        team_views.TeamDeleteView.as_view(),
        name="team_delete",
    ),
```

- [ ] **Step 5: Create `templates/team/delete.html`**

```django
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">Delete team: {{ team.name }}</h2>

<div class="alert alert-warning">
  <strong>This action cannot be undone.</strong>
  {% if stage_entry_count or match_count %}
    This team is currently in {{ stage_entry_count }} stage(s)
    and {{ match_count }} match(es); deletion will be blocked
    until the stage entries are withdrawn.
  {% else %}
    This team has no stage entries or matches; deletion will
    succeed.
  {% endif %}
</div>

{% if delete_error %}
  <div class="alert alert-danger" role="alert">{{ delete_error }}</div>
{% endif %}

<form method="post" novalidate>
  {% csrf_token %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-danger">Delete team</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 6: Re-enable the Edit/Delete per-row buttons in `templates/team/list.html`**

Replace the disabled placeholder block with live anchors:

```django
          {% if can_edit %}
            <td class="text-end">
              <span class="btn-group btn-group-sm">
                <a class="btn btn-outline-secondary"
                   href="{% url 'tournament:team_edit' slug=tournament.slug abbrev=league.abbrev pk=team.pk %}">Edit</a>
                <a class="btn btn-outline-danger"
                   href="{% url 'tournament:team_delete' slug=tournament.slug abbrev=league.abbrev pk=team.pk %}">Delete</a>
              </span>
            </td>
          {% endif %}
```

- [ ] **Step 7: Run tests**

Run: `uv run pytest core/tests/test_team_views.py -v`
Expected: 28 tests pass (22 prior + 6 new).

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 8: Commit**

```bash
git add core/team_views.py core/tournament_urls.py templates/team/delete.html templates/team/list.html core/tests/test_team_views.py
git commit -F - <<'EOF'
feat(core): add TeamDeleteView + single-button confirmation (#12)

Previously teams could be deleted only via Django admin. This commit
adds the host-facing delete confirmation at
/t/<slug>/leagues/<abbrev>/teams/<int:pk>/delete/, plus the Edit /
Delete per-row buttons on the team list (replacing Task 7's
disabled placeholders).

PROTECT on StageEntry.team already blocks deletion once a team is
in play, so we do not gate the confirmation behind a typed-name
entry — a misclick before any entry exists is recoverable. The
view catches ProtectedError and re-renders the confirmation page
with an explanatory message. HTTP DELETE is stripped from
http_method_names for consistency with League/Stage delete (the
typed-name bypass rationale still applies — a future safeguard
added to this view should not be circumvented by a raw DELETE
request).

- Add TeamDeleteView (HostRequiredMixin + _LeagueScopedMixin)
- Add /t/<slug>/leagues/<abbrev>/teams/<int:pk>/delete/ URL pattern
- Create templates/team/delete.html
- Re-enable Edit / Delete per-row buttons in team/list.html
- Add 6 view tests covering auth, happy path, PROTECT, HTTP DELETE
  rejection, and cross-league pk 404
EOF
```

---

## Task 11 — `TeamImportUploadView` + upload/preview templates + URL + re-enable Import button

**Files:**
- Modify: `core/team_views.py`
- Modify: `core/tournament_urls.py`
- Create: `templates/team/import_upload.html`
- Create: `templates/team/import_preview.html`
- Modify: `templates/team/list.html`
- Create: `core/tests/test_team_import_views.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_team_import_views.py`:

```python
"""Tests for the CSV import upload + preview flow (#12).

Commit flow tests live in Task 12's companion test additions.
"""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"


def _upload_url(tournament, league):
    return reverse(
        "tournament:team_import",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def _login_host(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    client.force_login(host)


def _make_csv(rows: list[str]) -> SimpleUploadedFile:
    body = (HEADER + "\n" + "\n".join(rows) + "\n").encode("utf-8")
    return SimpleUploadedFile("teams.csv", body, content_type="text/csv")


# ---------------------------------------------------------------------------
# Auth gates
# ---------------------------------------------------------------------------


def test_upload_view_anon_on_private_404s(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    response = client.get(_upload_url(t, league))
    assert response.status_code == 404


def test_upload_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(editor)
    response = client.get(_upload_url(t, league))
    assert response.status_code == 403


def test_upload_view_host_get_shows_upload_form(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    response = client.get(_upload_url(t, league))
    assert response.status_code == 200
    assert b"CSV file" in response.content


# ---------------------------------------------------------------------------
# Upload POST behaviour
# ---------------------------------------------------------------------------


def test_upload_with_bad_header_rerenders_upload_form(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    bad = SimpleUploadedFile(
        "teams.csv",
        b"name,country\nalice,SK\n",
        content_type="text/csv",
    )
    response = client.post(_upload_url(t, league), data={"csv_file": bad})
    assert response.status_code == 200
    assert b"Missing columns" in response.content
    # No session stash on file errors
    assert f"team_import:{league.pk}" not in client.session


def test_upload_with_row_errors_renders_preview_without_stash(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    csv = _make_csv([
        "Alice,SK,,,,,",          # ok
        "Bob,XX,,,,,",            # invalid country
    ])
    response = client.post(_upload_url(t, league), data={"csv_file": csv})
    assert response.status_code == 200
    # Preview page shown (table)
    assert b"Alice" in response.content
    assert b"Bob" in response.content
    # Confirm button NOT rendered because there are errors
    assert b"Confirm import" not in response.content
    # No session stash
    assert f"team_import:{league.pk}" not in client.session


def test_upload_with_all_valid_rows_stashes_payload(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    csv = _make_csv([
        "Alice,SK,,,,,",
        "Bob,US,,,,,",
    ])
    response = client.post(_upload_url(t, league), data={"csv_file": csv})
    assert response.status_code == 200
    assert b"Confirm import" in response.content
    key = f"team_import:{league.pk}"
    assert key in client.session
    stash = client.session[key]
    assert stash["summary"] == {"create": 2, "update": 0, "error": 0}
    assert len(stash["rows"]) == 2


def test_upload_shows_summary_tally_in_preview(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    TeamFactory(league=league, name="Existing")
    _login_host(client, t)
    csv = _make_csv([
        "Existing,SK,,,,,",     # update
        "Brand New,US,,,,,",    # create
    ])
    response = client.post(_upload_url(t, league), data={"csv_file": csv})
    assert response.status_code == 200
    body = response.content
    assert b"1 new" in body
    assert b"1 update" in body


def test_upload_stash_is_keyed_by_league(client):
    """Host working on two leagues does not clobber stashes."""
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="AA")
    league_b = LeagueFactory(tournament=t, abbrev="BB")
    _login_host(client, t)

    csv_a = _make_csv(["Alice,SK,,,,,"])
    client.post(_upload_url(t, league_a), data={"csv_file": csv_a})

    csv_b = _make_csv(["Bob,US,,,,,"])
    client.post(_upload_url(t, league_b), data={"csv_file": csv_b})

    key_a = f"team_import:{league_a.pk}"
    key_b = f"team_import:{league_b.pk}"
    assert key_a in client.session
    assert key_b in client.session
    assert client.session[key_a]["rows"][0]["data"]["name"] == "Alice"
    assert client.session[key_b]["rows"][0]["data"]["name"] == "Bob"


def test_upload_over_1mb_rejected_at_form_level(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    big = SimpleUploadedFile(
        "big.csv",
        b"x" * (1024 * 1024 + 1),
        content_type="text/csv",
    )
    response = client.post(_upload_url(t, league), data={"csv_file": big})
    assert response.status_code == 200
    assert b"File too large" in response.content
    assert f"team_import:{league.pk}" not in client.session
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_team_import_views.py -v --tb=no 2>&1 | tail -5`
Expected: all fail with `NoReverseMatch: team_import`.

- [ ] **Step 3: Add `TeamImportUploadView` to `core/team_views.py`**

Expand imports:

```python
from datetime import datetime, timezone as dt_timezone

from django.views.generic import ListView
from django.views.generic.edit import CreateView, DeleteView, FormView, UpdateView

from core.csv_import import parse_teams_csv
from core.forms import TeamForm, TeamImportUploadForm
```

Append after `TeamDeleteView`:

```python
TEAM_IMPORT_SESSION_KEY = "team_import:{league_pk}"


def _session_key_for(league):
    return TEAM_IMPORT_SESSION_KEY.format(league_pk=league.pk)


class TeamImportUploadView(HostRequiredMixin, _LeagueScopedMixin, FormView):
    """Upload a CSV and render the preview. Host-only.

    POST parses the file with core.csv_import.parse_teams_csv.
    On whole-file errors → re-render upload form; no stash.
    On row errors (but clean file) → render preview with errors, no
    Confirm button, no stash (host must re-upload a fixed file).
    On fully valid import → stash parsed payload in session under
    the per-league key and render preview with Confirm button.
    """

    form_class = TeamImportUploadForm
    template_name = "team/import_upload.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx

    def form_invalid(self, form):
        # Form-level error (size cap, missing file) — re-render upload page.
        return self.render_to_response(self.get_context_data(form=form))

    def form_valid(self, form):
        uploaded = form.cleaned_data["csv_file"]
        parsed = parse_teams_csv(uploaded, self.get_league())

        if parsed.file_errors:
            # Re-render upload form with whole-file errors; no stash.
            return self.render_to_response(
                {
                    **self.get_context_data(form=form),
                    "file_errors": parsed.file_errors,
                }
            )

        has_errors = any(r.action == "error" for r in parsed.rows)
        if not has_errors:
            # Stash the payload for the confirm view.
            self.request.session[_session_key_for(self.get_league())] = {
                "league_pk": self.get_league().pk,
                "uploaded_at": datetime.now(dt_timezone.utc).isoformat(),
                "rows": [
                    {
                        "row_number": r.row_number,
                        "action": r.action,
                        "data": r.data,
                        "existing_pk": r.existing_pk,
                    }
                    for r in parsed.rows
                    if r.action in ("create", "update")
                ],
                "summary": parsed.summary,
            }

        return self.render_to_response(
            {
                "tournament": self.tournament,
                "league": self.get_league(),
                "nav_items": _nav_items(self.tournament),
                "rows": parsed.rows,
                "summary": parsed.summary,
                "has_errors": has_errors,
            },
            using=self.template_engine_fallback(),  # no such helper; see note
        )
```

**Note:** the `using=self.template_engine_fallback()` line is placeholder pseudocode — it won't work. Replace the final `return self.render_to_response(...)` block with:

```python
        # Preview renders from a different template than the upload page.
        # Use the generic render shortcut explicitly rather than
        # render_to_response (which would pick template_name).
        from django.shortcuts import render
        return render(
            self.request,
            "team/import_preview.html",
            {
                "tournament": self.tournament,
                "league": self.get_league(),
                "nav_items": _nav_items(self.tournament),
                "rows": parsed.rows,
                "summary": parsed.summary,
                "has_errors": has_errors,
            },
        )
```

- [ ] **Step 4: Add the URL**

Open `core/tournament_urls.py`. Append after `team_delete`:

```python
    path(
        "leagues/<str:abbrev>/teams/import/",
        team_views.TeamImportUploadView.as_view(),
        name="team_import",
    ),
```

- [ ] **Step 5: Create `templates/team/import_upload.html`**

```django
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">Import teams — {{ league.abbrev }}</h2>

<div class="alert alert-secondary">
  <strong>CSV format:</strong> UTF-8 encoded, header row required, max 1 MB / 500 rows.
  <br>
  <strong>Columns (all required, any order):</strong>
  <code>name</code>, <code>country</code>, <code>seed</code>,
  <code>start_number</code>, <code>mentor_name</code>,
  <code>mentor_email</code>, <code>members</code>.
  <br>
  <strong>Country:</strong> ISO-2 code (e.g. <code>SK</code>, <code>JP</code>).
  <br>
  <strong>Upsert:</strong> rows matching an existing team's name update it in place;
  blank cells on updates leave the existing value alone.
</div>

{% if file_errors %}
  <div class="alert alert-danger" role="alert">
    <ul class="mb-0">
      {% for err in file_errors %}<li>{{ err }}</li>{% endfor %}
    </ul>
  </div>
{% endif %}

<form method="post" enctype="multipart/form-data" novalidate>
  {% csrf_token %}
  {% for field in form %}
    {% include "tournament/_form_field.html" with field=field %}
  {% endfor %}
  <div class="d-flex gap-2">
    <button type="submit" class="btn btn-primary">Upload and preview</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
  </div>
</form>
{% endblock %}
```

- [ ] **Step 6: Create `templates/team/import_preview.html`**

```django
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<h2 class="h4 mb-3">Preview import — {{ league.abbrev }}</h2>

<div class="mb-3">
  <span class="badge bg-success me-1">{{ summary.create }} new</span>
  <span class="badge bg-warning text-dark me-1">{{ summary.update }} update{{ summary.update|pluralize }}</span>
  <span class="badge bg-danger">{{ summary.error }} error{{ summary.error|pluralize }}</span>
</div>

{% if has_errors %}
  <div class="alert alert-danger" role="alert">
    Fix the errors in your CSV and re-upload. You cannot confirm
    an import with errors.
  </div>
{% endif %}

<table class="table table-sm">
  <thead>
    <tr>
      <th scope="col">Row</th>
      <th scope="col">Action</th>
      <th scope="col">Name</th>
      <th scope="col">Country</th>
      <th scope="col" class="text-end">Start #</th>
      <th scope="col" class="text-end">Seed</th>
      <th scope="col">Mentor</th>
      <th scope="col">Members</th>
    </tr>
  </thead>
  <tbody>
    {% for r in rows %}
      <tr class="
        {% if r.action == 'error' %}table-danger
        {% elif r.action == 'update' %}table-warning
        {% elif r.action == 'create' %}table-success
        {% endif %}">
        <td>{{ r.row_number }}</td>
        <td>
          {% if r.action == 'create' %}<span class="badge bg-success">New</span>
          {% elif r.action == 'update' %}
            <span class="badge bg-warning text-dark">Update #{{ r.existing_pk }}</span>
          {% elif r.action == 'error' %}<span class="badge bg-danger">Error</span>
          {% endif %}
        </td>
        <td>{{ r.data.name }}</td>
        <td>{{ r.data.country }}</td>
        <td class="text-end">{{ r.data.start_number|default:"—" }}</td>
        <td class="text-end">{{ r.data.seed|default:"—" }}</td>
        <td>
          {{ r.data.mentor_name }}
          {% if r.data.mentor_email %}<br><small class="text-muted">{{ r.data.mentor_email }}</small>{% endif %}
        </td>
        <td><small>{{ r.data.members|default:""|truncatechars:80 }}</small></td>
      </tr>
      {% if r.errors %}
        <tr class="table-danger">
          <td colspan="8">
            <small>
              {% for field, msg in r.errors.items %}
                <strong>{{ field }}:</strong> {{ msg }}{% if not forloop.last %} &middot; {% endif %}
              {% endfor %}
            </small>
          </td>
        </tr>
      {% endif %}
    {% endfor %}
  </tbody>
</table>

<div class="d-flex gap-2 mt-3">
  {% if not has_errors and summary.create|add:summary.update > 0 %}
    <form method="post"
          action="{% url 'tournament:team_import_confirm' slug=tournament.slug abbrev=league.abbrev %}"
          class="d-inline">
      {% csrf_token %}
      <button type="submit" class="btn btn-primary">Confirm import</button>
    </form>
  {% endif %}
  <a class="btn btn-outline-secondary"
     href="{% url 'tournament:team_import' slug=tournament.slug abbrev=league.abbrev %}">Upload a different file</a>
  <a class="btn btn-outline-secondary"
     href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Cancel</a>
</div>
{% endblock %}
```

**Note:** the preview template references `team_import_confirm` which does not exist until Task 12. Because the `{% if not has_errors %}` branch never fires in the tests for this task (the only "no errors" test in Step 1 does not assert on Confirm's anchor), Django will still render the template successfully even with `team_import_confirm` unresolved — unless the template compiler eagerly resolves `{% url %}` tags. Django resolves `{% url %}` lazily at render time, and only if the branch executes.

However, `test_upload_with_all_valid_rows_stashes_payload` POSTs valid rows, so the `{% if %}` branch fires — which means `team_import_confirm` must resolve. Fix by guarding the Confirm button behind an extra template check `{% if confirm_url %}` and adding `confirm_url` to the context only when the URL pattern exists. But this is fragile.

Cleaner fix: split Task 11 and Task 12 by adding the `team_import_confirm` URL **pattern stub** in Task 11 (pointing at a not-yet-implemented view), then populating the view in Task 12. This keeps every commit compilable.

Practical stub: add the URL name in Task 11 but route it to a placeholder. The cleanest placeholder is `TeamImportConfirmView` as a skeleton class in `core/team_views.py` whose `post` returns a 501 — Task 12 replaces the method body. Both commits leave the URL name resolvable.

Update Step 3: append to `core/team_views.py` a stub class:

```python
class TeamImportConfirmView(HostRequiredMixin, _LeagueScopedMixin, View):
    """Stub — full implementation lands in Task 12."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        # Task 12 replaces this body with the actual commit flow.
        from django.http import HttpResponse
        return HttpResponse(status=501)
```

Add `View` import at the top:

```python
from django.views import View
```

Update Step 4: also add `team_import_confirm` to `core/tournament_urls.py`:

```python
    path(
        "leagues/<str:abbrev>/teams/import/confirm/",
        team_views.TeamImportConfirmView.as_view(),
        name="team_import_confirm",
    ),
```

- [ ] **Step 7: Re-enable the Import CSV button in `templates/team/list.html`**

Replace the disabled placeholder:

```django
{% block tournament_actions %}
  {% if can_edit %}
    <a class="btn btn-outline-secondary btn-sm me-2"
       href="{% url 'tournament:team_import' slug=tournament.slug abbrev=league.abbrev %}">Import CSV</a>
    <a class="btn btn-primary btn-sm"
       href="{% url 'tournament:team_create' slug=tournament.slug abbrev=league.abbrev %}">New team</a>
  {% endif %}
{% endblock %}
```

And the empty-state anchor:

```django
{% else %}
  <p class="text-muted">
    No teams yet.
    {% if can_edit %}
      <a href="{% url 'tournament:team_create' slug=tournament.slug abbrev=league.abbrev %}">Add one manually</a>
      or
      <a href="{% url 'tournament:team_import' slug=tournament.slug abbrev=league.abbrev %}">import a CSV</a>.
    {% endif %}
  </p>
{% endif %}
```

- [ ] **Step 8: Run tests**

Run: `uv run pytest core/tests/test_team_import_views.py -v`
Expected: 9 tests pass.

Run the full suite:

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 9: Commit**

```bash
git add core/team_views.py core/tournament_urls.py templates/team/import_upload.html templates/team/import_preview.html templates/team/list.html core/tests/test_team_import_views.py
git commit -F - <<'EOF'
feat(core): add TeamImportUploadView + preview flow (#12)

Previously bulk roster creation required Django admin. This commit
adds the upload half of the CSV import flow:

- GET /t/<slug>/leagues/<abbrev>/teams/import/ shows the upload
  form with formatting instructions.
- POST parses via core.csv_import.parse_teams_csv (#12 Task 3-5);
  on whole-file errors it re-renders the upload page; on row
  errors it renders the preview page with errors highlighted and
  no Confirm button; on a fully valid import it stashes the
  parsed payload under session["team_import:<league.pk>"] and
  renders the preview with the Confirm button live.

Stash is per-league so a host working on two leagues does not
clobber state; session backend is DB-backed (parent spec §10.1),
so 500-row payloads are trivially accommodated.

TeamImportConfirmView ships as a 501 stub in this commit; the
full commit flow lands in Task 12. The URL name resolves today
so the preview template's Confirm form can render.

- Add TeamImportUploadView (FormView + HostRequiredMixin)
- Add TeamImportConfirmView stub (returns 501 until Task 12)
- Add templates/team/import_upload.html and
  templates/team/import_preview.html
- Add URL patterns team_import and team_import_confirm
- Re-enable "Import CSV" button + empty-state anchor in list.html
- Add 9 upload-flow tests (auth, file-level errors, row errors,
  happy path stash, per-league stash keying, size cap)
EOF
```

---

## Task 12 — `TeamImportConfirmView` full implementation

**Files:**
- Modify: `core/team_views.py`
- Modify: `core/tests/test_team_import_views.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_team_import_views.py`:

```python
# ---------------------------------------------------------------------------
# TeamImportConfirmView
# ---------------------------------------------------------------------------


def _confirm_url(tournament, league):
    return reverse(
        "tournament:team_import_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
    )


def _stash_upload(client, tournament, league, rows: list[str]):
    """Upload rows and return the session stash for assertions."""
    csv = _make_csv(rows)
    client.post(_upload_url(tournament, league), data={"csv_file": csv})
    return client.session.get(f"team_import:{league.pk}")


def test_confirm_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=t, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(editor)
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 403


def test_confirm_view_without_stash_redirects_to_upload(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 302
    assert response.url == _upload_url(t, league)


def test_confirm_view_happy_path_creates_rows(client):
    from core.models import Team
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    _stash_upload(client, t, league, [
        "Alice,SK,,,,,",
        "Bob,US,1,7,Mentor,bob@example.test,Jr",
    ])
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 302
    assert response.url == _list_url(t, league)
    assert Team.objects.filter(league=league, name="Alice").exists()
    assert Team.objects.filter(league=league, name="Bob").exists()
    bob = Team.objects.get(league=league, name="Bob")
    assert bob.seed == 1
    assert bob.start_number == 7
    assert bob.mentor_email == "bob@example.test"
    # Stash cleared on success
    assert f"team_import:{league.pk}" not in client.session


def test_confirm_view_happy_path_updates_existing(client):
    from core.models import Team
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    existing = TeamFactory(
        league=league, name="Alice", country="JP",
        mentor_name="Old Mentor", start_number=None,
    )
    _login_host(client, t)
    _stash_upload(client, t, league, ["Alice,SK,,7,New Mentor,,"])
    client.post(_confirm_url(t, league))
    existing.refresh_from_db()
    assert existing.country.code == "SK"
    assert existing.start_number == 7
    assert existing.mentor_name == "New Mentor"


def test_confirm_view_update_with_blank_cells_leaves_existing_values(client):
    """Sparse update semantics: a blank cell on an update row must
    not overwrite an existing non-blank field value."""
    from core.models import Team
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    existing = TeamFactory(
        league=league, name="Alice", country="JP",
        mentor_name="Keep Me", start_number=42,
    )
    _login_host(client, t)
    # country changes; every other field blank → leave alone.
    _stash_upload(client, t, league, ["Alice,SK,,,,,"])
    client.post(_confirm_url(t, league))
    existing.refresh_from_db()
    assert existing.country.code == "SK"
    assert existing.mentor_name == "Keep Me"
    assert existing.start_number == 42


def test_confirm_view_rollback_on_integrity_error(client):
    """Simulate a concurrent insert causing IntegrityError at commit:
    the whole transaction rolls back, no partial commit, stash is
    cleared, host is redirected to upload with a flash."""
    from core.models import Team
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    # Upload: two new creates. Stash has Alice + Bob.
    _stash_upload(client, t, league, [
        "Alice,SK,,,,,",
        "Bob,US,,7,,,",
    ])
    # Race: a concurrent insert grabs Bob's start_number=7 before confirm.
    TeamFactory(league=league, name="Intruder", start_number=7)
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 302
    assert response.url == _upload_url(t, league)
    # No partial commit — Alice should NOT exist despite being first.
    assert not Team.objects.filter(league=league, name="Alice").exists()
    assert not Team.objects.filter(league=league, name="Bob").exists()
    # Stash cleared
    assert f"team_import:{league.pk}" not in client.session


def test_confirm_view_update_row_pk_deleted_since_preview_rolls_back(client):
    from core.models import Team
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    existing = TeamFactory(league=league, name="Alice")
    _login_host(client, t)
    _stash_upload(client, t, league, ["Alice,SK,,,,,"])
    # Another host deletes Alice between preview and confirm.
    existing.delete()
    response = client.post(_confirm_url(t, league))
    assert response.status_code == 302
    assert response.url == _upload_url(t, league)
    # No team revived; stash cleared.
    assert not Team.objects.filter(league=league, name="Alice").exists()
    assert f"team_import:{league.pk}" not in client.session


def test_confirm_view_produces_auditlog_entries(client):
    from auditlog.models import LogEntry
    from core.models import Team
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _login_host(client, t)
    _stash_upload(client, t, league, ["Alice,SK,,,,,"])
    client.post(_confirm_url(t, league))
    alice = Team.objects.get(league=league, name="Alice")
    entries = LogEntry.objects.get_for_object(alice)
    # One CREATE entry
    assert any(e.action == LogEntry.Action.CREATE for e in entries)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_team_import_views.py -v --tb=no 2>&1 | tail -10`
Expected: the 8 new tests fail — the stub returns 501 and does not write rows.

- [ ] **Step 3: Replace the `TeamImportConfirmView` stub**

In `core/team_views.py`, expand imports at the top:

```python
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.shortcuts import redirect, render
```

Add `League` and `Team` to the core-models import:

```python
from core.models import League, Team
```

Replace the stub `TeamImportConfirmView` class with:

```python
class TeamImportConfirmView(HostRequiredMixin, _LeagueScopedMixin, View):
    """Commit a stashed team import.

    POST-only. Reads the stashed payload from
    session["team_import:<league.pk>"], locks the league row, and
    applies creates + sparse updates inside transaction.atomic().
    On any IntegrityError, ValidationError, or missing-pk error,
    rolls back and redirects to the upload page with a flash
    message naming the failing row.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        league = self.get_league()
        session_key = _session_key_for(league)
        stash = request.session.get(session_key)
        if not stash:
            messages.error(
                request,
                "Import session expired; please re-upload your CSV.",
            )
            return redirect(
                "tournament:team_import",
                slug=self.tournament.slug,
                abbrev=league.abbrev,
            )

        try:
            with transaction.atomic():
                # Lock the league row to serialise against concurrent
                # team create/update operations. Mirrors LeagueCreateView.
                League.objects.select_for_update().filter(pk=league.pk).get()

                for row in stash["rows"]:
                    data = row["data"]
                    if row["action"] == "create":
                        team = Team(league=league, **data)
                        team.full_clean()
                        team.save()
                    elif row["action"] == "update":
                        try:
                            team = (
                                Team.objects
                                .select_for_update()
                                .get(pk=row["existing_pk"], league=league)
                            )
                        except Team.DoesNotExist as exc:
                            raise _ImportRowError(
                                row_number=row["row_number"],
                                name=data.get("name", ""),
                                reason="team was deleted after preview",
                            ) from exc
                        # Sparse update: blank cell = leave alone.
                        for field_name, value in data.items():
                            if value in (None, ""):
                                continue
                            setattr(team, field_name, value)
                        team.full_clean()
                        team.save()
        except _ImportRowError as exc:
            request.session.pop(session_key, None)
            messages.error(
                request,
                f"Import failed at row {exc.row_number} (team {exc.name!r}): "
                f"{exc.reason}.",
            )
            return redirect(
                "tournament:team_import",
                slug=self.tournament.slug,
                abbrev=league.abbrev,
            )
        except (IntegrityError, ValidationError) as exc:
            request.session.pop(session_key, None)
            messages.error(
                request,
                f"Import failed: {exc}. No rows were committed. Please "
                "re-upload your CSV.",
            )
            return redirect(
                "tournament:team_import",
                slug=self.tournament.slug,
                abbrev=league.abbrev,
            )

        # Success — clear stash and redirect to team list with summary.
        summary = stash["summary"]
        request.session.pop(session_key, None)
        messages.success(
            request,
            f"Import complete: {summary['create']} created, "
            f"{summary['update']} updated.",
        )
        return redirect(
            "tournament:team_list",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
        )


class _ImportRowError(Exception):
    """Signals a row-specific commit failure so the outer handler can
    render a per-row error message. Kept at module level (not nested
    inside the view) so tests can import it if needed.
    """

    def __init__(self, *, row_number: int, name: str, reason: str):
        super().__init__(f"row {row_number}: {reason}")
        self.row_number = row_number
        self.name = name
        self.reason = reason
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest core/tests/test_team_import_views.py -v`
Expected: all 17 tests pass (9 from Task 11 + 8 new).

Run the full suite:

Run: `uv run pytest core/tests/ -q`
Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add core/team_views.py core/tests/test_team_import_views.py
git commit -F - <<'EOF'
feat(core): implement TeamImportConfirmView commit flow (#12)

Previously TeamImportConfirmView was a 501 stub; this commit wires
up the actual commit flow that Task 11's upload view produces a
preview and stash for.

The flow runs inside transaction.atomic() with a
select_for_update on the league row (mirroring LeagueCreateView's
race-safety pattern against concurrent (league, name) or
(league, start_number) inserts). Create rows construct a fresh
Team; update rows fetch by pk with select_for_update and apply
only non-blank data keys (sparse update — blank cell on an update
row leaves the existing value alone, per spec Q4). Each row runs
through full_clean() before save() so model validators fire.

Failure modes:

- Missing stash → flash + redirect to upload (session expired).
- Update-row pk deleted between preview and confirm → rollback,
  flash naming the row, redirect to upload (via _ImportRowError).
- IntegrityError from a race (concurrent insert / update) →
  rollback, flash, redirect to upload. No partial commits.
- ValidationError from full_clean → same rollback path.

On success: stash cleared, flash with counts, redirect to team
list. Each committed row produces an auditlog entry (Team was
registered in Task 1).

- Replace TeamImportConfirmView stub with full POST implementation
- Add _ImportRowError for row-specific commit failures
- Add 8 commit-flow tests covering auth, stale stash, happy-path
  create + update, sparse update, rollback on race, missing-pk
  rollback, and audit-log production
EOF
```

---

## Task 13 — League detail page: add "Teams" link

**Files:**
- Modify: `templates/league/detail.html`
- Modify: `core/tests/test_league_views.py`

- [ ] **Step 1: Write the failing test**

Append to `core/tests/test_league_views.py`:

```python
def test_league_detail_shows_teams_link(client):
    """The league detail page must expose a 'Teams' link pointing
    at the league-scoped team list (the only navigation path now
    that the top-level Teams nav entry is gone)."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )
    response = client.get(url)
    assert response.status_code == 200
    expected_href = reverse(
        "tournament:team_list",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )
    assert expected_href.encode("utf-8") in response.content
    assert b"Teams" in response.content
```

- [ ] **Step 2: Run tests to verify it fails**

Run: `uv run pytest core/tests/test_league_views.py::test_league_detail_shows_teams_link -v`
Expected: fails — current `league/detail.html` has no "Teams" link.

- [ ] **Step 3: Add the link to `templates/league/detail.html`**

Find the metadata `<dl>` block at the top of the template. Immediately after the `</dl>` closing tag, before the "Stages" section, insert:

```django
<div class="mb-4">
  <a class="btn btn-outline-secondary"
     href="{% url 'tournament:team_list' slug=tournament.slug abbrev=league.abbrev %}">Teams</a>
</div>
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest core/tests/test_league_views.py -v`
Expected: all tests pass, including the new one.

Run the full suite as a final smoke:

Run: `uv run pytest -q`
Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add templates/league/detail.html core/tests/test_league_views.py
git commit -F - <<'EOF'
feat(core): link from league detail to team list (#12)

The top-level "Teams" nav entry was removed in Task 6 because teams
are nested under leagues. To preserve navigation, the league
detail page now carries a "Teams" button pointing at
/t/<slug>/leagues/<abbrev>/teams/ — the natural parent-to-child
link. This is the only navigation path to the team views.

- Add "Teams" button to templates/league/detail.html between the
  metadata dl and the Stages heading
- Add assertion in test_league_views.py that the link renders on
  the detail page
EOF
```

---

## Final checklist

After Task 13 is committed, run one sanity pass:

- [ ] `uv run pytest -q` — all tests green.
- [ ] `uv run ruff check` — no lint errors.
- [ ] `uv run ruff format --check` — formatting clean.
- [ ] `uv run python manage.py check` — no Django system checks failing.
- [ ] Hand-walk the host flow in a browser: create tournament → create league → visit `/t/<slug>/leagues/<abbrev>/teams/` → add team → edit → delete → import CSV → preview → confirm → verify roster and audit entries.

## Self-review notes

- **Spec coverage:**
  - AC #1 (host CRUD) — Tasks 7-10.
  - AC #2 (CSV import with preview + row errors + commit on confirm) — Tasks 11-12.
  - AC #3 (7 column set) — Task 3 header validation + Task 4 row validation.
  - AC #4 (editor cannot CRUD) — Tasks 8-10 (`HostRequiredMixin` + editor=403 tests); Task 11 (upload editor=403); Task 12 (confirm editor=403).
  - AC #5 (delete PROTECT) — Task 10 `ProtectedError` catch + test.
- **Task 11 tricky bit:** the template at Step 6 references `team_import_confirm` which motivated the `TeamImportConfirmView` stub in the same task. The stub-then-fill pattern (501 in Task 11, real body in Task 12) keeps every commit compilable and every test green.
- **Task 13 nav follow-up:** some tournament-scope tests from #10/#11 may assert specific nav items. Task 6 Step 1 handles scanning for any `Teams` assertion; no additional fallout expected, but a quick `uv run pytest core/tests/test_tournament_views.py` after Task 6 is prudent.
