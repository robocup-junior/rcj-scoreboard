"""The TDP template's two open-sourcing questions still read "Bonus: ..." although bonus points are
gone (0014): drop the prefix from the title and the bonus wording from the description and the
Yes level, in the site template and in every tournament copy. A field a host has edited since the
seed (0008) no longer matches the original and is left alone. Documents already made from a
template keep their own copy. One audit entry per tournament whose copies changed. Reverse is a
no-op."""

from collections import defaultdict

from django.db import migrations

from core.migration_audit import summary

#: Bonus questions of the 2026 TDP template, by ``client_key``: the seeded text -> the new text,
#: for the title, the description and the Yes level's description.
OLD_DESCRIPTION = (
    "Bonus item; the rules give no level descriptors, only the sentence quoted on the Yes level."
)
NEW_DESCRIPTION = "The rules give no level descriptors, only the sentence quoted on the Yes level."
RENAMES = {
    "bonus-hardware": {
        "title": (
            "Bonus: open-sourcing the CAD files, PCB and Schematic files",
            "Open-sourcing the CAD files, PCB and Schematic files",
        ),
        "description": (OLD_DESCRIPTION, NEW_DESCRIPTION),
        "yes": (
            "1 bonus point for Open-Sourcing the CAD files, PCB and Schematic files.",
            "1 point for Open-Sourcing the CAD files, PCB and Schematic files.",
        ),
    },
    "bonus-software": {
        "title": (
            "Bonus: open-sourcing software repositories",
            "Open-sourcing software repositories",
        ),
        "description": (OLD_DESCRIPTION, NEW_DESCRIPTION),
        "yes": (
            "1 bonus point for Open-Sourcing Software repositories.",
            "1 point for Open-Sourcing Software repositories.",
        ),
    },
}


def _rename(question) -> bool:
    """Rewrite what still matches the seeded text of a bonus question; whether anything changed."""
    spec = RENAMES.get(question.get("client_key"))
    if spec is None:
        return False
    changed = False
    for field in ("title", "description"):
        old, new = spec[field]
        if question.get(field) == old:
            question[field] = new
            changed = True
    old, new = spec["yes"]
    for level in question.get("levels") or []:
        if level.get("label") == "Yes" and level.get("description") == old:
            level["description"] = new
            changed = True
    return changed


def rename_bonus_questions(apps, schema_editor=None):
    """Returns ``{tournament_id: {(title before, title after), ...}}`` for the tournament copies;
    importable so tests can re-run it."""
    DocumentType = apps.get_model("documents", "DocumentType")
    changed = defaultdict(set)
    for row in DocumentType.objects.all():
        hit = []
        for block in row.rubric or []:
            for question in block.get("questions") or []:
                before = question.get("title")
                if _rename(question):
                    hit.append((before, question["title"]))
        if hit:
            row.save(update_fields=["rubric"])
            if row.tournament_id:
                changed[row.tournament_id].update(hit)
    return changed


def _run(apps, schema_editor):
    for tournament_id, pairs in sorted(rename_bonus_questions(apps).items()):
        before, after = zip(*sorted(pairs), strict=True)
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"template question titles": ["; ".join(before), "; ".join(after)]},
            note="Bonus points are gone; the template's open-sourcing questions are no longer called bonus.",
            migration="documents.0016_rename_bonus_questions",
        )


class Migration(migrations.Migration):
    dependencies = [("documents", "0015_drop_review_question_bonus")]

    operations = [migrations.RunPython(_run, migrations.RunPython.noop)]
