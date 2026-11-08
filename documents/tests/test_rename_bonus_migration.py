"""0016 drops the bonus wording from the TDP template's two open-sourcing questions."""

import importlib

import pytest
from auditlog.models import LogEntry
from django.apps import apps

from core.tests.factories import TournamentFactory
from documents.models import DocumentType
from documents.tests.factories import tournament_type

pytestmark = pytest.mark.django_db

migration = importlib.import_module("documents.migrations.0016_rename_bonus_questions")


def _open_sourcing(template):
    return {
        q["client_key"]: q
        for block in template.rubric
        for q in block["questions"]
        if q["client_key"] in migration.RENAMES
    }


def _as_seeded(template):
    """The text 0008 seeded, back on the template's open-sourcing questions."""
    for key, question in _open_sourcing(template).items():
        spec = migration.RENAMES[key]
        question["title"] = spec["title"][0]
        question["description"] = spec["description"][0]
        yes = next(level for level in question["levels"] if level["label"] == "Yes")
        yes["description"] = spec["yes"][0]
    template.save(update_fields=["rubric"])


def _texts(template):
    return {
        key: (
            q["title"],
            q["description"],
            next(level for level in q["levels"] if level["label"] == "Yes")["description"],
        )
        for key, q in _open_sourcing(DocumentType.objects.get(pk=template.pk)).items()
    }


def _entries(tournament):
    return LogEntry.objects.filter(
        object_pk=str(tournament.pk),
        additional_data__migration="documents.0016_rename_bonus_questions",
    )


def test_untouched_copies_are_renamed_edited_text_stays_and_each_tournament_is_audited():
    plain, edited, already = TournamentFactory(), TournamentFactory(), TournamentFactory()
    copies = {t: tournament_type(t, "tdp") for t in (plain, edited, already)}
    site = DocumentType.objects.get(tournament__isnull=True, name="Team description paper")
    for template in (site, copies[plain], copies[edited]):
        _as_seeded(template)
    edited_copy = DocumentType.objects.get(pk=copies[edited].pk)
    _open_sourcing(edited_copy)["bonus-software"]["title"] = "Bonus: our own software wording"
    edited_copy.save(update_fields=["rubric"])

    migration._run(apps, None)

    renamed = {
        "bonus-hardware": (
            "Open-sourcing the CAD files, PCB and Schematic files",
            migration.NEW_DESCRIPTION,
            "1 point for Open-Sourcing the CAD files, PCB and Schematic files.",
        ),
        "bonus-software": (
            "Open-sourcing software repositories",
            migration.NEW_DESCRIPTION,
            "1 point for Open-Sourcing Software repositories.",
        ),
    }
    assert _texts(site) == _texts(copies[plain]) == _texts(copies[already]) == renamed
    kept = _texts(edited_copy)["bonus-software"]
    assert kept == (
        "Bonus: our own software wording",
        migration.NEW_DESCRIPTION,
        renamed["bonus-software"][2],
    )
    assert not any("bonus" in title.lower() for title, *_ in _texts(copies[plain]).values())

    # The site template belongs to no tournament; a copy already renamed has nothing to record.
    assert _entries(already).count() == 0
    [entry] = _entries(plain)
    assert (
        "Bonus: open-sourcing software repositories" in entry.changes["template question titles"][0]
    )
    assert entry.additional_data["tournament_id"] == plain.pk
    assert _entries(edited).count() == 1
