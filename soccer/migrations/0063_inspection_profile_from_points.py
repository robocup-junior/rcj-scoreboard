from types import SimpleNamespace

from django.db import migrations, models

from core.activity import migration_audit

MIGRATION = "soccer.0063_inspection_profile_from_points"

#: What a host-added item ("custom item") reads as on a checklist; frozen text.
CUSTOM_RULE = "Added by the organizers"
KINDS = {"number": "number", "bool": "bool", "choice": "choice", "battery": "battery"}

# Frozen rulebook payload: later rulebook edits must not change a historical migration.
TEMPLATES = {
    "entry_ir": [
        {
            "choices": [],
            "expected": True,
            "key": "dimensions_ok",
            "kind": "bool",
            "label": "Diameter & height ≤ 22 cm (handle may stick out)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1, 4.5",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "weight_g",
            "kind": "number",
            "label": "Weight (max), handle included",
            "limit": 1400.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1, 1.3",
            "unit": "g",
        },
        {
            "choices": [],
            "expected": True,
            "key": "ball_zone_ok",
            "kind": "bool",
            "label": "Ball-capturing zone ≤ 3.0 cm",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "battery_v",
            "kind": "battery",
            "label": "Battery nominal voltage (max 12 V)",
            "limit": 12.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1, 8.5.5",
            "unit": "V",
        },
        {
            "choices": [],
            "expected": True,
            "key": "voltage_v",
            "kind": "number",
            "label": "Kicker boost voltage (max; blank if none)",
            "limit": 48.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.5, General rules 1.3.2",
            "unit": "V",
        },
        {
            "choices": [],
            "expected": True,
            "key": "boost_contacts_ok",
            "kind": "bool",
            "label": "Boost measurable, test contacts protected (or no boost)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.5",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "drive_motors",
            "kind": "number",
            "label": "Drive motors (max)",
            "limit": 3.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 1.3, 8.5.5 (no motor whitelist)",
            "unit": "",
        },
        {
            "choices": [["yes", "Yes"], ["no", "No"], ["none", "No kicker"]],
            "expected": True,
            "key": "kicker_compliant",
            "kind": "choice",
            "label": "Kicker passes the field test",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": ["none", "yes"],
            "rule": "Entry rules 8.5.3, 8.5.8, App. B",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "no_ir_emission",
            "kind": "bool",
            "label": "No IR-emitting components (ToF, LiDAR, IR sensors or LEDs)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.2 (both Entry leagues)",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "no_ir_reflective",
            "kind": "bool",
            "label": "No visible IR-reflective surfaces (paint matte)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.2",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "colors_ok",
            "kind": "bool",
            "label": "No visible yellow/blue, no interfering lights",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 4.2",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "handle",
            "kind": "bool",
            "label": "Handle present (lift from at least 5 cm above the robot)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 4.5",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "protection_ok",
            "kind": "bool",
            "label": "Active parts protected; driven dribbler gears covered",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.6",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "battery_ok",
            "kind": "bool",
            "label": "No swollen or damaged batteries",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.6",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "not_22_robot",
            "kind": "bool",
            "label": "Not a 2v2 robot",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 1.1",
            "unit": "",
        },
    ],
    "entry_sk": [
        {
            "choices": [],
            "expected": True,
            "key": "dimensions_ok",
            "kind": "bool",
            "label": "Fits in a 22.4 cm cube, height ≤ 22.4 cm (handle may stick out)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1, 4.5",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "weight_g",
            "kind": "number",
            "label": "Weight (max), handle included",
            "limit": 1400.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1, 1.2, 8.5.4",
            "unit": "g",
        },
        {
            "choices": [],
            "expected": True,
            "key": "ball_zone_ok",
            "kind": "bool",
            "label": "Ball-capturing zone ≤ 3.0 cm",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "battery_v",
            "kind": "battery",
            "label": "Battery nominal voltage (max 9 V)",
            "limit": 9.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.1, 8.5.4",
            "unit": "V",
        },
        {
            "choices": [],
            "expected": True,
            "key": "no_voltage_boost",
            "kind": "bool",
            "label": "No voltage pump (boost) circuits",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.4",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "drive_motors",
            "kind": "number",
            "label": "Drive motors (max)",
            "limit": 2.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 1.2, 8.5.4 (dribbler and kicker motors are free)",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "motors_allowed",
            "kind": "bool",
            "label": "Drive motors on the motor whitelist (or approved by the organizers)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 1.2, 8.5.4, App. C",
            "unit": "",
        },
        {
            "choices": [["yes", "Yes"], ["no", "No"], ["none", "No kicker"]],
            "expected": True,
            "key": "kicker_compliant",
            "kind": "choice",
            "label": "Kicker passes the field test",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": ["none", "yes"],
            "rule": "Entry rules 8.5.3, 8.5.8, App. B",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "no_ir_emission",
            "kind": "bool",
            "label": "No IR-emitting components (ToF, LiDAR, IR sensors or LEDs)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.2 (both Entry leagues)",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "no_ir_reflective",
            "kind": "bool",
            "label": "No visible IR-reflective surfaces (paint matte)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.2",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "colors_ok",
            "kind": "bool",
            "label": "No visible yellow/blue, no interfering lights",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 4.2",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "handle",
            "kind": "bool",
            "label": "Handle present (lift from at least 5 cm above the robot)",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 4.5",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "protection_ok",
            "kind": "bool",
            "label": "Active parts protected; driven dribbler gears covered",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.6",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "battery_ok",
            "kind": "bool",
            "label": "No swollen or damaged batteries",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 8.5.6",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "not_22_robot",
            "kind": "bool",
            "label": "Not a 2v2 robot",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "Entry rules 1.1",
            "unit": "",
        },
    ],
    "infrared": [
        {
            "choices": [],
            "expected": True,
            "key": "dimensions_ok",
            "kind": "bool",
            "label": "Diameter & height ≤ 22 cm",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "weight_g",
            "kind": "number",
            "label": "Weight (max)",
            "limit": 1500.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "g",
        },
        {
            "choices": [],
            "expected": True,
            "key": "ball_zone_ok",
            "kind": "bool",
            "label": "Ball-capturing zone ≤ 1.5 cm",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "no_ir_emission",
            "kind": "bool",
            "label": "No IR-emitting components",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "voltage_v",
            "kind": "number",
            "label": "Voltage (max)",
            "limit": 48.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "V",
        },
        {
            "choices": [],
            "expected": True,
            "key": "top_marker",
            "kind": "bool",
            "label": "Top marker present",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "handle",
            "kind": "bool",
            "label": "Handle present",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [["yes", "Yes"], ["no", "No"], ["none", "No kicker"]],
            "expected": True,
            "key": "kicker_compliant",
            "kind": "choice",
            "label": "Kicker compliant",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": ["none", "yes"],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "colors_ok",
            "kind": "bool",
            "label": "No interfering colors/lights",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
    ],
    "onstage": [],
    "rescue": [],
    "vision": [
        {
            "choices": [],
            "expected": True,
            "key": "dimensions_ok",
            "kind": "bool",
            "label": "Diameter & height ≤ 18 cm",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "ball_zone_ok",
            "kind": "bool",
            "label": "Ball-capturing zone ≤ 1.5 cm",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "voltage_v",
            "kind": "number",
            "label": "Voltage (max)",
            "limit": 48.0,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "V",
        },
        {
            "choices": [],
            "expected": True,
            "key": "top_marker",
            "kind": "bool",
            "label": "Top marker present",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "handle",
            "kind": "bool",
            "label": "Handle present",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [["yes", "Yes"], ["no", "No"], ["none", "No kicker"]],
            "expected": True,
            "key": "kicker_compliant",
            "kind": "choice",
            "label": "Kicker compliant",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": ["none", "yes"],
            "rule": "",
            "unit": "",
        },
        {
            "choices": [],
            "expected": True,
            "key": "colors_ok",
            "kind": "bool",
            "label": "No interfering colors/lights",
            "limit": None,
            "measured_allowance": "full_charge",
            "passing": [],
            "rule": "",
            "unit": "",
        },
    ],
}


def _own_checklist(apps, league, profile):
    """The league's own checklist, made from its rulebook template, the way the app read it
    before the profile carried no category: standard items minus the ones the hosts switched
    off (kept, inactive), then the hosts' own checks and notices that applied to the league.
    Returns ``(checklist, created)``."""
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
    for payload in TEMPLATES.get(profile.category, ()):
        criterion = SimpleNamespace(**payload)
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

    # PostgreSQL must finish the data transaction (including deferred FK triggers) before
    # altering the inspection tables. Keep the fold itself atomic, not the schema sequence.
    atomic = False

    dependencies = [
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("soccer", "0062_inspection_points"),
    ]

    operations = [
        migrations.RunPython(fold_profile_into_points, migrations.RunPython.noop, atomic=True),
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
