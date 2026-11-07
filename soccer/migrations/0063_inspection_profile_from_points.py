from django.db import migrations, models

from core import migration_audit

MIGRATION = "soccer.0063_inspection_profile_from_points"

#: What a host-added item ("custom item") reads as on a checklist; frozen text.
CUSTOM_RULE = "Added by the organizers"
KINDS = {"number": "number", "bool": "bool", "choice": "choice", "battery": "battery"}


def _own_checklist(apps, league, profile):
    """The league's own checklist, made from its rulebook template, the way the app read it
    before the profile carried no category: standard items minus the ones the hosts switched
    off (kept, inactive), then the hosts' own checks and notices that applied to the league.
    Returns ``(checklist, created)``."""
    # The rulebook templates are seed data of the app (``soccer.inspection_criteria``); a
    # checklist copies them as they are now, as ``seed_checklist`` does.
    from soccer.inspection_criteria import TEMPLATES

    Checklist = apps.get_model("soccer", "InspectionChecklist")
    Item = apps.get_model("soccer", "InspectionChecklistItem")
    Custom = apps.get_model("soccer", "InspectionCustomItem")
    name = f"{league.name} checklist"
    existing = Checklist.objects.filter(tournament_id=league.tournament_id, name=name).first()
    if existing is not None:
        return existing, False
    checklist = Checklist.objects.create(
        tournament_id=league.tournament_id,
        name=name,
        league_type=league.league_type,
        template_key=profile.category,
    )
    off = set(profile.switched_off_keys or ())
    position = 0
    for criterion in TEMPLATES.get(profile.category, ()):
        Item.objects.create(
            checklist=checklist,
            key=criterion.key,
            label=criterion.label,
            kind=KINDS[criterion.kind],
            unit=criterion.unit,
            limit=criterion.limit,
            expected=criterion.expected,
            rule=criterion.rule,
            measured_allowance=criterion.measured_allowance,
            choices=[list(pair) for pair in criterion.choices],
            passing=sorted(criterion.passing),
            position=position,
            active=criterion.key not in off,
        )
        position += 1
    customs = Custom.objects.filter(tournament_id=league.tournament_id).filter(
        models.Q(league__isnull=True) | models.Q(league=league)
    )
    for item in customs.filter(models.Q(category="") | models.Q(category=profile.category)):
        Item.objects.create(
            checklist=checklist,
            key=f"custom_{item.pk}",
            label=item.label,
            kind="bool" if item.kind == "check" else "notice",
            rule=CUSTOM_RULE if item.kind == "check" else "",
            position=position,
            active=item.active,
        )
        position += 1
    return checklist, True


def _version(apps, checklist):
    """The version matching the checklist's content now (written when the content changed);
    the same rule as ``0062``'s ``_current_version``."""
    from importlib import import_module

    return import_module("soccer.migrations.0062_inspection_points")._current_version(
        apps, checklist
    )[0]


def fold_profile_into_points(apps, schema_editor):
    """Every profile gets what ``mode``, ``category`` and ``switched_off_keys`` said as points
    and a checklist of its own, and every inspection of the league points at its point.

    ``0062`` made one point per profile from its mode; this gives each of those a checklist
    when it has none (the app never seeded checklist rows, so every league read its rulebook
    template), and ties inspections not yet tied to a checklist version to it. A league whose
    point already had a checklist keeps it; its ``switched_off_keys`` and the host-added items
    were not read for it any more, so nothing changes for it.
    """
    Profile = apps.get_model("soccer", "LeagueInspectionProfile")
    Point = apps.get_model("soccer", "InspectionPoint")
    Inspection = apps.get_model("soccer", "Inspection")
    from_mode = {
        "once": ("check_in", "Check-in"),
        "daily": ("each_morning", "Each morning"),
        "every_game": ("before_each_match", "Before each match"),
    }
    seeded, pinned, linked, made = {}, {}, {}, {}
    for profile in Profile.objects.select_related("league").order_by("pk"):
        league = profile.league
        tid = league.tournament_id
        if not Point.objects.filter(league=league).exists():
            moment, name = from_mode[profile.mode]
            Point.objects.create(league=league, name=name, moment=moment, order=0)
            made[tid] = made.get(tid, 0) + 1
        Point.objects.filter(league=league, moment="custom").update(moment="check_in")
        points = list(Point.objects.filter(league=league).order_by("order", "pk"))
        needs = [p for p in points if p.checklist_id is None]
        if needs:
            checklist, created = _own_checklist(apps, league, profile)
            seeded[tid] = seeded.get(tid, 0) + int(created)
            for point in needs:
                point.checklist = checklist
                point.save(update_fields=["checklist"])
        main = points[0]
        version = _version(apps, main.checklist) if main.checklist_id else None
        if version is not None:
            pinned[tid] = pinned.get(tid, 0) + Inspection.objects.filter(
                robot__team__league=league, checklist_version__isnull=True
            ).update(checklist_version=version)
        linked[tid] = linked.get(tid, 0) + Inspection.objects.filter(
            robot__team__league=league, point__isnull=True
        ).update(point=main)
    for tid in sorted(set(seeded) | set(pinned) | set(linked) | set(made)):
        migration_audit.summary(
            apps,
            tournament_id=tid,
            changes={
                "Checklists made from the rulebook": ["0", str(seeded.get(tid, 0))],
                "Inspection points made": ["0", str(made.get(tid, 0))],
                "Inspections tied to a checklist version": ["0", str(pinned.get(tid, 0))],
                "Inspections tied to their point": ["0", str(linked.get(tid, 0))],
            },
            note=(
                "Each inspected league's inspection mode, category and switched-off checks "
                "became its inspection point and its own checklist; the recorded inspections "
                "were tied to them."
            ),
            migration=MIGRATION,
        )


class Migration(migrations.Migration):
    """W3-C1: the league's inspection profile keeps only the robots per team; the points carry
    the rest. A point can be switched off (``active``), and names are unique among active ones."""

    dependencies = [
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("soccer", "0062_inspection_points"),
    ]

    operations = [
        migrations.RunPython(fold_profile_into_points, migrations.RunPython.noop),
        migrations.AddField(
            model_name="inspectionpoint",
            name="active",
            field=models.BooleanField(default=True),
        ),
        migrations.RemoveConstraint(
            model_name="inspectionpoint", name="soccer_inspectionpoint_moment_valid"
        ),
        migrations.AlterField(
            model_name="inspectionpoint",
            name="moment",
            field=models.CharField(
                choices=[
                    ("check_in", "once"),
                    ("each_morning", "every tournament day"),
                    ("before_each_match", "before each match"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="inspectionpoint",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("moment__in", ["check_in", "each_morning", "before_each_match"])
                ),
                name="soccer_inspectionpoint_moment_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="inspectionpoint",
            constraint=models.UniqueConstraint(
                condition=models.Q(("active", True)),
                fields=("league", "name"),
                name="soccer_inspectionpoint_name_uniq",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="leagueinspectionprofile", name="soccer_inspectionprofile_category_valid"
        ),
        migrations.RemoveConstraint(
            model_name="leagueinspectionprofile", name="soccer_inspectionprofile_mode_valid"
        ),
        migrations.RemoveField(model_name="leagueinspectionprofile", name="mode"),
        migrations.RemoveField(
            model_name="leagueinspectionprofile", name="every_game_offer_dismissed"
        ),
        migrations.RemoveField(model_name="leagueinspectionprofile", name="category"),
        migrations.RemoveField(model_name="leagueinspectionprofile", name="switched_off_keys"),
    ]
