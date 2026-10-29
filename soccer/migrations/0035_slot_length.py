"""Fold the break between matches into the slot length and drop the break.

Every duration that reserved field time used to be followed by a break; the slot
now includes it, so each stored duration grows by the break that applied to it.
The migration writes no audit entries.
"""

import datetime

import django.core.validators

from django.db import migrations, models


def fold_break_into_slot(apps, schema_editor):
    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")
    LeagueScheduleOverrides = apps.get_model("soccer", "LeagueScheduleOverrides")
    Match = apps.get_model("soccer", "Match")
    # 1. Read the old template values before anything is changed.
    templates = {
        t.tournament_id: (t.default_match_duration, t.break_between_matches)
        for t in ScheduleTemplate.objects.all()
    }
    default_break = ScheduleTemplate._meta.get_field("break_between_matches").get_default()
    default_slot = ScheduleTemplate._meta.get_field("default_match_duration").get_default()
    leagues = {}
    overrides = {o.league_id: o for o in LeagueScheduleOverrides.objects.select_related("league")}
    for league_id, override in overrides.items():
        duration, brk = templates.get(override.league.tournament_id, (default_slot, default_break))
        leagues[league_id] = brk if override.break_between_matches is None else override.break_between_matches
        new = (override.match_duration or duration) + leagues[league_id]
        # A league that inherited the duration keeps inheriting when it lands on the template slot.
        if override.match_duration is None and new == duration + brk:
            new = None
        override.match_duration = new
        override.save(update_fields=["match_duration"])
    # 3. Template.
    for template in ScheduleTemplate.objects.all():
        template.default_match_duration += template.break_between_matches
        template.save(update_fields=["default_match_duration"])
    # 4. Per-match overrides gain the break of their league. CatiGoal-imported rows already
    #    carry the full slot (kick-off to kick-off), so they stay as they are.
    matches = Match.objects.filter(duration__isnull=False).select_related("stage__league")
    for match in matches.iterator():
        if match.external_ref:
            continue
        league = match.stage.league
        if league.id in leagues:
            brk = leagues[league.id]
        else:
            brk = templates.get(league.tournament_id, (None, default_break))[1]
        match.duration += brk
        match.save(update_fields=["duration"])


def reset_break(apps, schema_editor):
    """Reverse: the columns are back (default 5 minutes); the slot lengths stay as they are."""
    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")
    ScheduleTemplate.objects.update(break_between_matches=datetime.timedelta(0))


class Migration(migrations.Migration):

    dependencies = [
        ("soccer", "0034_stage_referees_per_match"),
    ]

    operations = [
        migrations.RunPython(fold_break_into_slot, reset_break),
        migrations.RemoveConstraint(
            model_name="scheduletemplate", name="soccer_scheduletemplate_break_non_negative"
        ),
        migrations.RemoveConstraint(
            model_name="leaguescheduleoverrides", name="soccer_league_break_nonnegative"
        ),
        migrations.RemoveField(model_name="scheduletemplate", name="break_between_matches"),
        migrations.RemoveField(model_name="leaguescheduleoverrides", name="break_between_matches"),
        migrations.AlterField(
            model_name="scheduletemplate",
            name="default_match_duration",
            field=models.DurationField(
                default=datetime.timedelta(minutes=40),
                validators=[django.core.validators.MinValueValidator(datetime.timedelta(seconds=1))],
            ),
        ),
    ]
