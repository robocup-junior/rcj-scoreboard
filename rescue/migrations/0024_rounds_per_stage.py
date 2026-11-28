"""Rescue rounds move from the tournament to the stage (D-RES-12-2: per stage).

Schema steps around one data step. Forward, a tournament round goes to every stage that has a
run in it or a published row for it: the lowest stage pk keeps the row, every other stage gets a
copy (name, run length) and its runs and published rows are repointed to it. A round nobody uses
is copied to every Rescue run stage of its tournament, or deleted when there is none. Backward,
rounds of one tournament with the same name merge into the lowest pk (the longest run length
wins, so a run never shrinks under a calendar item it overlapped).

The data step ends with ``SET CONSTRAINTS ALL IMMEDIATE`` on Postgres, so the ALTERs after it
do not meet "pending trigger events". Uses historical models only; each direction writes one
``migration_audit.summary`` entry per tournament it changed.
"""

from collections import defaultdict

import django.db.models.deletion
from django.db import migrations, models

from core.activity.migration_audit import summary

MIGRATION = "rescue.0024_rounds_per_stage"
RUN_STAGE_TYPES = ("line", "maze", "simulation")


def _settle(schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def _counts(Round):
    counts = defaultdict(int)
    for tournament_id in Round.objects.values_list("tournament_id", flat=True):
        counts[tournament_id] += 1
    return counts


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def split(apps, schema_editor):
    Round = apps.get_model("rescue", "RescueRound")
    Run = apps.get_model("rescue", "RescueRun")
    Published = apps.get_model("rescue", "RescuePublishedRound")
    Stage = apps.get_model("core", "Stage")
    before = _counts(Round)
    notes = defaultdict(lambda: {"copies": 0, "spread": [], "deleted": 0})

    def copy_to(rnd, stage_id):
        copy = Round.objects.create(
            tournament_id=rnd.tournament_id,
            stage_id=stage_id,
            name=rnd.name,
            slot_minutes=rnd.slot_minutes,
        )
        Run.objects.filter(round=rnd, stage_id=stage_id).update(round=copy)
        Published.objects.filter(round=rnd, stage_id=stage_id).update(round=copy)

    for rnd in list(Round.objects.order_by("pk")):
        note = notes[rnd.tournament_id]
        used = set(Run.objects.filter(round=rnd).values_list("stage_id", flat=True))
        used |= set(Published.objects.filter(round=rnd).values_list("stage_id", flat=True))
        if used:
            first, *others = sorted(used)
            for stage_id in others:
                copy_to(rnd, stage_id)
            note["copies"] += len(others)
        else:
            first, *others = Stage.objects.filter(
                league__tournament_id=rnd.tournament_id,
                league_app="rescue",
                stage_type__in=RUN_STAGE_TYPES,
            ).order_by("pk").values_list("pk", flat=True) or [None]
            if first is None:
                rnd.delete()
                note["deleted"] += 1
                continue
            for stage_id in others:
                copy_to(rnd, stage_id)
            note["spread"].append(1 + len(others))
        Round.objects.filter(pk=rnd.pk).update(stage_id=first)

    after = _counts(Round)
    for tournament_id, note in sorted(notes.items()):
        if not (note["copies"] or note["spread"] or note["deleted"]):
            continue
        parts = []
        if note["copies"]:
            parts.append(f"{_plural(note['copies'], 'copy')} made for stages sharing a round")
        if note["spread"]:
            stages = ", ".join(str(n) for n in note["spread"])
            parts.append(
                f"{_plural(len(note['spread']), 'round')} without runs copied to {stages} "
                "stage(s) each"
            )
        if note["deleted"]:
            parts.append(
                f"{_plural(note['deleted'], 'round')} without runs deleted (no Rescue stage)"
            )
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "rescue rounds": [
                    _plural(before[tournament_id], "tournament-wide round"),
                    _plural(after[tournament_id], "round") + " in their stages",
                ]
            },
            note="Rescue rounds now belong to a stage: " + "; ".join(parts) + ".",
            migration=MIGRATION,
        )
    _settle(schema_editor)


def merge(apps, schema_editor):
    Round = apps.get_model("rescue", "RescueRound")
    Run = apps.get_model("rescue", "RescueRun")
    Published = apps.get_model("rescue", "RescuePublishedRound")
    groups = defaultdict(list)
    for rnd, tournament_id in (
        (r, r.stage.league.tournament_id)
        for r in Round.objects.select_related("stage__league").order_by("pk")
    ):
        groups[tournament_id, rnd.name].append(rnd)
    merged = defaultdict(list)  # tournament -> names of merged rounds
    differed = defaultdict(list)  # tournament -> names whose run lengths differed
    before = defaultdict(int)
    for (tournament_id, name), rounds in groups.items():
        before[tournament_id] += len(rounds)
        keep, *rest = rounds
        for rnd in rest:
            Run.objects.filter(round=rnd).update(round=keep)
            Published.objects.filter(round=rnd).update(round=keep)
        if rest:
            longest = max(r.slot_minutes for r in rounds)
            if len({r.slot_minutes for r in rounds}) > 1:
                differed[tournament_id].append(name)
            Round.objects.filter(pk__in=[r.pk for r in rest]).delete()
            Round.objects.filter(pk=keep.pk).update(slot_minutes=longest)
            merged[tournament_id].append(name)
        Round.objects.filter(pk=keep.pk).update(tournament_id=tournament_id)
    for tournament_id, names in sorted(merged.items()):
        after = len({n for t, n in groups if t == tournament_id})
        note = f"Rescue rounds are tournament-wide again: {_plural(len(names), 'round')} merged by name"
        if differed[tournament_id]:
            note += (
                "; run lengths differed for "
                + ", ".join(sorted(differed[tournament_id]))
                + ", the longest was kept"
            )
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "rescue rounds": [
                    _plural(before[tournament_id], "round") + " in their stages",
                    _plural(after, "tournament-wide round"),
                ]
            },
            note=note + ".",
            migration=MIGRATION,
        )
    _settle(schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0023_slot_minutes_help_text"),
        ("core", "0085_interviewer_roles"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="rescueround",
            name="stage",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="rescue_rounds",
                to="core.stage",
            ),
        ),
        migrations.AlterField(
            model_name="rescueround",
            name="tournament",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="rescue_rounds",
                to="core.tournament",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="rescueround", name="rescue_round_tournament_name_uniq"
        ),
        migrations.RunPython(split, merge),
        migrations.RemoveField(model_name="rescueround", name="tournament"),
        migrations.AlterField(
            model_name="rescueround",
            name="stage",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="rescue_rounds",
                to="core.stage",
            ),
        ),
        migrations.AlterModelOptions(name="rescueround", options={"ordering": ["stage", "name"]}),
        migrations.AddConstraint(
            model_name="rescueround",
            constraint=models.UniqueConstraint(
                fields=("stage", "name"), name="rescue_round_stage_name_uniq"
            ),
        ),
    ]
