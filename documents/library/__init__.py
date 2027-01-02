"""The site template library as a file: export it, import it, and the set that ships with the app.

The file is ``{"version": 1, "templates": [{...}]}``; each template carries the ``DocumentType``
fields in ``FIELDS``. An import is all or nothing: every problem in the file is reported and
nothing is written. A template carries its ``uid`` (the stable identity scoring graphs and tournament
copies follow). Templates are matched by ``uid`` first, then by (name, year, audience); a match is
updated and keeps its own ``uid``, anything else is added. Tournament copies and documents are
never touched.
"""

import json
import uuid
from copy import deepcopy
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from core.richtext import sanitize_host_html
from documents.models import DocumentType
from documents.rubric import validate_review_blocks_payload

_FIXED_UPLOADS = {
    "picture": (["png", "jpg", "jpeg", "gif", "webp", "bmp"], 5),
    "movie": (["mp4"], 500),
    "pdf": (["pdf"], 20),
    "zip": (["zip"], 50),
}
SETTING_FIELDS = ("hand_in", "formats", "max_file_mb")


def _upgrade_question(question, formats, max_file_mb):
    kind = question.get("type")
    if kind in _FIXED_UPLOADS:
        question["type"] = "file"
        question["formats"], question["max_file_mb"] = _FIXED_UPLOADS[kind]
        question["formats"] = list(question["formats"])
    elif kind == "file" and "formats" not in question:
        question["formats"] = [
            f.lower().lstrip(".") for f in formats or [] if isinstance(f, str)
        ] or ["pdf"]
        question["max_file_mb"] = max_file_mb or 20
    elif kind == "select":
        question["type"] = "choice"
        question["max_choices"] = 1


def upgrade_blocks(blocks, formats=None, max_file_mb=None) -> list:
    """A copy of ``blocks`` in today's question types."""
    blocks = deepcopy(blocks)
    for block in blocks if isinstance(blocks, list) else []:
        for question in block.get("questions", []) if isinstance(block, dict) else []:
            if isinstance(question, dict):
                _upgrade_question(question, formats, max_file_mb)
    return blocks


VERSION = 1
BUNDLED = Path(__file__).with_name("rcj-templates.json")

#: The fields a template file carries, with the JSON type each must have (None: a null is fine).
FIELDS = {
    "name": str,
    "year": int,
    "audience": str,
    "description": str,
    "max_length": int,
    "requirement": str,
    "counts_toward_ranking": bool,
    "unscored": bool,
    "late_policy": str,
    "late_penalty_percent": int,
    "deadline_zone": str,
    "blocks": list,
    "rubric": list,
    "scoring": dict,
}
NULLABLE = {"year", "max_length"}
#: Besides ``FIELDS``: the template's identity, optional in a file (a new template then gets one).
UID = "uid"
MAX_BYTES = 2 * 1024 * 1024


class LibraryFileError(Exception):
    """The file was refused; ``errors`` says why, one sentence each."""

    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


def export_library() -> dict:
    """The site library (the templates no tournament owns) as the file's JSON value."""
    rows = DocumentType.objects.filter(tournament__isnull=True).order_by("year", "audience", "name")
    return {
        "version": VERSION,
        "templates": [
            {UID: str(row.uid), **{field: getattr(row, field) for field in FIELDS}}
            for row in rows.iterator()
        ],
    }


def export_json() -> str:
    return json.dumps(export_library(), indent=2, ensure_ascii=False) + "\n"


def _type_ok(field, value):
    if value is None:
        return field in NULLABLE
    wanted = FIELDS[field]
    if wanted is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, wanted)


def _named(index, name) -> str:
    """How the errors call the template ``name``, the file's ``index``-th."""
    return _("Template %(index)s (%(name)s)") % {"index": index, "name": name}


def _check(index, entry) -> tuple[DocumentType | None, list[str]]:
    """One template of the file, as an unsaved ``DocumentType``, with its problems."""
    label = _("Template %(index)s") % {"index": index}
    if not isinstance(entry, dict):
        return None, [_("%(template)s is not an object.") % {"template": label}]
    name = entry.get("name")
    if isinstance(name, str) and name.strip():
        label = _named(index, name.strip())
    if any(field in entry for field in SETTING_FIELDS):
        # A file from before upload settings moved into the question.
        formats, size = entry.get("formats"), entry.get("max_file_mb")
        entry = {key: value for key, value in entry.items() if key not in SETTING_FIELDS}
        if "blocks" in entry:
            entry["blocks"] = upgrade_blocks(
                entry["blocks"],
                formats if isinstance(formats, list) else None,
                size if isinstance(size, int) else None,
            )
    errors = [
        _("%(template)s: unknown field %(field)s.") % {"template": label, "field": repr(key)}
        for key in entry
        if key not in FIELDS | {UID: str}
    ]
    errors += [
        _("%(template)s: %(field)s has the wrong type.") % {"template": label, "field": repr(field)}
        for field in FIELDS
        if field in entry and not _type_ok(field, entry[field])
    ]
    if not isinstance(name, str) or not name.strip():
        errors.append(_("%(template)s: a name is required.") % {"template": label})
    try:
        uid = uuid.UUID(entry[UID]) if UID in entry else uuid.uuid4()
    except ValueError, TypeError, AttributeError:
        errors.append(
            _("%(template)s: %(field)s is not a valid id.")
            % {"template": label, "field": repr(UID)}
        )
    if errors:
        return None, errors
    row = DocumentType(uid=uid, **{key: value for key, value in entry.items() if key in FIELDS})
    row.name = row.name.strip()
    # Hosts' pages show these as markup: a file is sanitized like the editor's own input.
    row.description = sanitize_host_html(row.description)
    for block in row.rubric if isinstance(row.rubric, list) else []:
        for question in block.get("questions", []) if isinstance(block, dict) else []:
            if isinstance(question, dict) and isinstance(question.get("description"), str):
                question["description"] = sanitize_host_html(question["description"])
    try:
        row.full_clean(exclude=["tournament", "source", UID])
    except ValidationError as error:
        for field, messages in error.message_dict.items():
            errors += [f"{label}: {field}: {message}" for message in messages]
    errors += [
        _("%(template)s: rubric: %(error)s") % {"template": label, "error": e}
        for e in validate_review_blocks_payload(row.rubric)
    ]
    return row, errors


def parse(raw: bytes | str) -> list[DocumentType]:
    """The unsaved templates of a file's text, or ``LibraryFileError`` with every problem."""
    if len(raw) > MAX_BYTES:
        raise LibraryFileError([_("The file is too large.")])
    try:
        data = json.loads(raw)
    except ValueError:
        raise LibraryFileError([_("The file is not valid JSON.")]) from None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise LibraryFileError(
            [_("Only version %(version)s template files can be imported.") % {"version": VERSION}]
        )
    entries = data.get("templates")
    if not isinstance(entries, list) or not entries:
        raise LibraryFileError([_("The file has no templates.")])
    rows, errors, seen, uids = [], [], set(), set()
    for index, entry in enumerate(entries, start=1):
        row, problems = _check(index, entry)
        errors += problems
        if row is not None:
            key = (row.name, row.year, row.audience)
            if key in seen:
                errors.append(
                    _("%(template)s: the same name, year and audience appear twice.")
                    % {"template": _named(index, row.name)}
                )
            if row.uid in uids:
                errors.append(
                    _("%(template)s: the same id appears twice.")
                    % {"template": _named(index, row.name)}
                )
            seen.add(key)
            uids.add(row.uid)
            rows.append(row)
    if errors:
        raise LibraryFileError(errors)
    return rows


@transaction.atomic
def import_library(raw: bytes | str) -> tuple[int, int]:
    """Add or update the site templates of a file; ``(added, updated)``."""
    added = updated = 0
    site = DocumentType.objects.filter(tournament__isnull=True).order_by("id")
    rows = parse(raw)
    # Every uid match first, so a row that matches by name never takes a template a later row
    # matches by uid (a site template takes exactly one file row).
    by_uid = {t.uid: t for t in site.filter(uid__in=[r.uid for r in rows])}
    taken = {t.pk for t in by_uid.values()}
    for row in rows:
        existing = by_uid.get(row.uid)
        if existing is None:
            existing = (
                site.exclude(pk__in=taken)
                .filter(name=row.name, year=row.year, audience=row.audience)
                .first()
            )
            taken |= {existing.pk} if existing else set()
        if existing is None:
            row.save()
            added += 1
            continue
        for field in FIELDS:
            setattr(existing, field, getattr(row, field))
        existing.save()
        updated += 1
    return added, updated


def import_bundled() -> tuple[int, int]:
    return import_library(BUNDLED.read_bytes())
