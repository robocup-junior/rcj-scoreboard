"""Rescue's one ``document`` per league becomes an ordinary document; ranking weights replace
points.

* A ``kind="document"`` row is Required when it was enabled, Off when not, counts toward the
  ranking and weighs 100% (its league's one counting document); a blank name becomes
  "Document Submission".
* A league's counting Soccer documents get ``ranking_weight`` = their share of the league's
  points (two decimals, the last one takes the rounding), and the league's total, today's sum
  of the points, becomes its "documents are worth N points" award setting
  (``Tournament.award_scoring["documents_points"][league pk]``), so the award totals stay what
  they were.

0006 then drops ``kind``, ``ranking_points`` and ``MaterialsSeeded``. Reverse: ``ranking_points``
is derived again from the league's points and weights.
"""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.db import migrations, models

from core.migration_audit import summary

DOCUMENT_NAME = "Document Submission"
CENT = Decimal("0.01")


def _counting_soccer_rows(Document):
    """The rows the old award ranking counted: on, scored, with points, per league."""
    by_league = defaultdict(list)
    rows = (
        Document.objects.filter(
            counts_toward_ranking=True, enabled=True, league__isnull=False, ranking_points__gt=0
        )
        .exclude(kind="document")
        .exclude(requirement="off")
        .order_by("order", "id")
    )
    for row in rows:
        if not (row.scoring or {}).get("unscored"):
            by_league[row.league_id].append(row)
    return by_league


def documents_become_items(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    Tournament = apps.get_model("core", "Tournament")
    notes = defaultdict(lambda: {"rescue": 0, "weights": 0})

    for row in Document.objects.filter(kind="document"):
        row.requirement = "required" if row.enabled else "off"
        row.counts_toward_ranking = True
        row.ranking_weight = Decimal("100.00")
        row.name = row.name or DOCUMENT_NAME
        row.save(update_fields=["requirement", "counts_toward_ranking", "ranking_weight", "name"])
        notes[row.tournament_id]["rescue"] += 1

    # The maximum of points was the ranking points when no maximum was set.
    for row in Document.objects.filter(counts_toward_ranking=True, ranking_points__gt=0):
        scoring = dict(row.scoring or {})
        if scoring.get("max_points") is None:
            scoring["max_points"] = float(row.ranking_points)
            row.scoring = scoring
            row.save(update_fields=["scoring"])

    points_by_tournament = defaultdict(dict)
    for league_id, rows in _counting_soccer_rows(Document).items():
        total = sum((Decimal(r.ranking_points) for r in rows), Decimal(0))
        given = Decimal(0)
        for index, row in enumerate(rows):
            if index == len(rows) - 1:
                weight = Decimal(100) - given
            else:
                weight = (Decimal(row.ranking_points) / total * 100).quantize(
                    CENT, rounding=ROUND_HALF_UP
                )
                given += weight
            row.ranking_weight = weight
            row.save(update_fields=["ranking_weight"])
            notes[row.tournament_id]["weights"] += 1
        points_by_tournament[rows[0].tournament_id][str(league_id)] = float(total)

    for tournament in Tournament.objects.filter(pk__in=points_by_tournament):
        stored = dict(tournament.award_scoring or {})
        stored["documents_points"] = {
            **(stored.get("documents_points") or {}),
            **points_by_tournament[tournament.pk],
        }
        tournament.award_scoring = stored
        tournament.save(update_fields=["award_scoring"])

    for tournament_id, n in sorted(notes.items()):
        parts = []
        if n["rescue"]:
            parts.append(f"{n['rescue']} Rescue document(s) are ordinary documents now")
        if n["weights"]:
            parts.append(f"{n['weights']} Soccer document(s) got a ranking weight from their points")
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"documents": ["points and one Rescue document", "weights and documents"]},
            note="; ".join(parts) + ".",
            migration="documents.0005_documents_are_items",
        )


def points_from_weights(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    Tournament = apps.get_model("core", "Tournament")
    stored = {
        t.pk: (t.award_scoring or {}).get("documents_points") or {}
        for t in Tournament.objects.all()
    }
    for row in Document.objects.filter(ranking_weight__isnull=False, league__isnull=False):
        points = stored.get(row.tournament_id, {}).get(str(row.league_id))
        if points is not None:
            row.ranking_points = (Decimal(str(points)) * row.ranking_weight / 100).quantize(CENT)
            row.save(update_fields=["ranking_points"])


class Migration(migrations.Migration):
    dependencies = [("documents", "0004_portal_for_every_team")]

    operations = [
        migrations.AddField(
            model_name="document",
            name="ranking_weight",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=5, null=True),
        ),
        migrations.RunPython(documents_become_items, points_from_weights),
    ]
