"""``TeamEvent.audience`` (P-C20): who an event is for in the one audience shape, filled from the
scope fields (disciplines, leagues, teams, staff referees, staff accounts).

A re-encoding: every event keeps reaching whom it reached. Nothing selected meant every team, and
a discipline its teams, never their referees and volunteers, so such audiences are marked
``teams_only`` (see ``core.audience``)."""

from django.db import migrations, models


def mirror(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    for event in TeamEvent.objects.all().prefetch_related("leagues", "teams__league", "staff_referees", "staff_users").iterator(chunk_size=200):
        disciplines = sorted({d for d in event.disciplines.split(",") if d})
        leagues, teams = list(event.leagues.all()), list(event.teams.all())
        audience = {
            "everyone": not (disciplines or leagues or teams),
            "disciplines": disciplines,
            "sections": [],
            "people": sorted(u.pk for u in event.staff_users.all()),
        }
        if audience["everyone"] or disciplines:
            audience["teams_only"] = True
        by = {}
        for league in leagues:
            by.setdefault(league.league_type, {"leagues": set(), "teams": set()})["leagues"].add(league.pk)
        for team in teams:
            by.setdefault(team.league.league_type, {"leagues": set(), "teams": set()})["teams"].add(team.pk)
        for discipline, parts in sorted(by.items()):
            if discipline in disciplines:
                continue
            audience["sections"].append(
                {
                    "kind": "teams",
                    "discipline": discipline,
                    "all": False,
                    "leagues": sorted(parts["leagues"]),
                    "teams": sorted(parts["teams"]),
                    "contacts": ["member", "mentor"],
                }
            )
        referees = sorted(r.pk for r in event.staff_referees.all())
        if referees:
            audience["sections"].append(
                {"kind": "referees", "discipline": "soccer", "all": False, "leagues": [], "people": referees}
            )
        event.audience = audience
        event.save(update_fields=["audience"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0054_teamevent_reminder_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="teamevent",
            name="audience",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(mirror, migrations.RunPython.noop),
    ]
