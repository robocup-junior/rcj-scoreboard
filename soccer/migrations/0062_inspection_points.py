import hashlib
import json

import django.db.models.deletion
from django.db import migrations, models

from core.activity import migration_audit

MIGRATION = "soccer.0062_inspection_points"

# Frozen copies of ``InspectionPoint.FROM_MODE`` and the checklist hash: a migration must not
# change meaning when the live code does.
FROM_MODE = {
    "once": ("check_in", "Check-in"),
    "daily": ("each_morning", "Each morning"),
    "every_game": ("before_each_match", "Before each match"),
}
ITEM_KEYS = (
    "key", "label", "kind", "unit", "limit", "expected", "rule", "choices", "passing",
    "measured_allowance", "position", "active",
)  # fmt: skip


def _checklist_of(apps, league, category):
    """What ``soccer.inspection_checklists.checklist_for`` picks with no stored point: the
    league's own "<League> checklist", else the tournament's checklist of ``category``."""
    Checklist = apps.get_model("soccer", "InspectionChecklist")
    own = Checklist.objects.filter(
        tournament_id=league.tournament_id, name=f"{league.name} checklist"
    ).first()
    if own is not None:
        return own
    return (
        Checklist.objects.filter(tournament_id=league.tournament_id, template_key=category)
        .order_by("pk")
        .first()
    )


def _current_version(apps, checklist):
    """The version matching the checklist's content now, written when the content changed."""
    Item = apps.get_model("soccer", "InspectionChecklistItem")
    Version = apps.get_model("soccer", "InspectionChecklistVersion")
    content = [
        {key: getattr(item, key) for key in ITEM_KEYS}
        for item in Item.objects.filter(checklist=checklist).order_by("position", "pk")
    ]
    blob = json.dumps(content, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(blob.encode()).hexdigest()
    latest = Version.objects.filter(checklist=checklist).order_by("-number").first()
    if latest is not None and latest.content_hash == digest:
        return latest, False
    version = Version.objects.create(
        checklist=checklist,
        number=(latest.number + 1) if latest else 1,
        items=content,
        content_hash=digest,
    )
    return version, True


def points_from_modes(apps, schema_editor):
    """One point per profile, made from its mode (INS-A a), and every existing inspection
    pinned to its league's current checklist version (INS-3 a). One summary entry per
    tournament records both."""
    Profile = apps.get_model("soccer", "LeagueInspectionProfile")
    Point = apps.get_model("soccer", "InspectionPoint")
    Inspection = apps.get_model("soccer", "Inspection")
    made, pinned, versions = {}, {}, {}
    for profile in Profile.objects.select_related("league").order_by("pk"):
        league = profile.league
        if Point.objects.filter(league=league).exists():
            continue
        moment, name = FROM_MODE[profile.mode]
        checklist = _checklist_of(apps, league, profile.category)
        Point.objects.create(league=league, name=name, moment=moment, checklist=checklist, order=0)
        tid = league.tournament_id
        made[tid] = made.get(tid, 0) + 1
        if checklist is None:
            continue
        version, created = _current_version(apps, checklist)
        versions[tid] = versions.get(tid, 0) + int(created)
        pinned[tid] = pinned.get(tid, 0) + Inspection.objects.filter(
            robot__team__league=league, checklist_version__isnull=True
        ).update(checklist_version=version)
    for tid, count in made.items():
        migration_audit.summary(
            apps,
            tournament_id=tid,
            changes={
                "Inspection points": ["0", str(count)],
                "Inspections tied to a checklist version": ["0", str(pinned.get(tid, 0))],
                "Checklist versions written": ["0", str(versions.get(tid, 0))],
            },
            note=(
                "Each inspected league got one inspection point from its inspection mode "
                "(once: Check-in, daily: Each morning, every game: Before each match), "
                "and its recorded inspections were tied to the league's checklist as it is now."
            ),
            migration=MIGRATION,
        )


class Migration(migrations.Migration):
    """INS-19 a, INS-A a, INS-3 a: a module's optional team, inspection points, and the checklist
    version each inspection was recorded against."""

    dependencies = [
        ("core", "0037_stageround_paired_at"),
        ("soccer", "0061_remove_module_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="module",
            name="team",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="modules",
                to="core.team",
            ),
        ),
        migrations.CreateModel(
            name="InspectionPoint",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                (
                    "moment",
                    models.CharField(
                        choices=[
                            ("check_in", "At check-in"),
                            ("each_morning", "Each morning"),
                            ("before_each_match", "Before each match"),
                            ("custom", "Other"),
                        ],
                        max_length=20,
                    ),
                ),
                ("order", models.PositiveSmallIntegerField(default=0)),
                (
                    "checklist",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="points",
                        to="soccer.inspectionchecklist",
                    ),
                ),
                (
                    "league",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="inspection_points",
                        to="core.league",
                    ),
                ),
            ],
            options={
                "ordering": ["league", "order", "pk"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "moment__in",
                                ["check_in", "each_morning", "before_each_match", "custom"],
                            )
                        ),
                        name="soccer_inspectionpoint_moment_valid",
                    ),
                ],
            },
        ),
        migrations.AddField(
            model_name="inspection",
            name="point",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="soccer.inspectionpoint",
            ),
        ),
        migrations.AddField(
            model_name="inspection",
            name="checklist_version",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="inspections",
                to="soccer.inspectionchecklistversion",
            ),
        ),
        migrations.RunPython(points_from_modes, migrations.RunPython.noop),
    ]
