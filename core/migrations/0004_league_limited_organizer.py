from django.db import migrations, models

from core.activity.migration_audit import summary

# The built-in committee roles are now "League organizer" (core.roles). A tournament that kept
# the old default name gets the new one; a name an organizer chose stays as it is.
RENAMES = {
    "rescue.committee": ("Rescue committee", "Rescue: League organizer"),
    "onstage.committee": ("OnStage committee", "OnStage: League organizer"),
    "soccer.committee": ("Soccer committee", "Soccer: League organizer"),
}


def _rename_wishes(apps, role, old, new):
    # A wish names the role in its league first, falling back to the general role.
    Role = apps.get_model("core", "Role")
    Person = apps.get_model("core", "Person")
    own_league = role.league.name.casefold() if role.league_id else None
    if not own_league:
        local_leagues = Role.objects.filter(
            tournament_id=role.tournament_id, league__isnull=False, name__iexact=old
        ).values_list("league__name", flat=True)
        shadowed = {name.casefold() for name in local_leagues}
    old_key = old.casefold()
    people = (
        Person.objects.filter(tournament_id=role.tournament_id)
        .exclude(preferred_roles=[], application_decided={})
        .only("preferred_roles", "application_decided")
    )
    for person in people.iterator():
        changed = set()
        for field, wishes in (
            ("preferred_roles", person.preferred_roles),
            ("application_decided", person.application_decided.get("wishes", [])),
        ):
            for wish in wishes:
                if wish["role_name"].strip().casefold() != old_key:
                    continue
                league = (wish["league"] or "").strip().casefold()
                ours = league == own_league if own_league else league not in shadowed
                if ours:
                    wish["role_name"] = new
                    changed.add(field)
        if changed:
            person.save(update_fields=changed)


def _rename(apps, renames):
    Role = apps.get_model("core", "Role")
    for permission, old, new in renames:
        for role in Role.objects.filter(permission=permission, name=old):
            if Role.objects.filter(tournament_id=role.tournament_id, name__iexact=new).exists():
                continue
            role.name = new
            role.save(update_fields=["name"])
            _rename_wishes(apps, role, old, new)
            summary(
                apps,
                tournament_id=role.tournament_id,
                changes={"Role name": [old, new]},
                note=f"The built-in role {old} is now called {new}.",
                migration="core.0004_league_limited_organizer",
            )


def forwards(apps, schema_editor):
    _rename(apps, [(key, old, new) for key, (old, new) in RENAMES.items()])


def backwards(apps, schema_editor):
    # Dropping the columns would quietly widen a limited role to every league of its sport.
    RoleAssignment = apps.get_model("core", "RoleAssignment")
    if RoleAssignment.objects.filter(limited=True).exists():
        raise RuntimeError(
            "Some league organizer roles are limited to some leagues; going back would give "
            "them every league of their sport. Lift those limits first."
        )
    _rename(apps, [(key, new, old) for key, (old, new) in RENAMES.items()])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_system_mail_templates_and_log_indexes"),
        ("auditlog", "0017_add_actor_email"),
    ]

    operations = [
        migrations.AddField(
            model_name="roleassignment",
            name="leagues",
            field=models.ManyToManyField(
                blank=True, related_name="limited_assignments", to="core.league"
            ),
        ),
        migrations.AddField(
            model_name="roleassignment",
            name="limited",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="person",
            name="referee_answers",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text="What they answered on the referee card of the application: organizations, regions, leagues they can and want to referee, team conflicts and other conflicts. A new referee record is filled from it; for an existing one the league organizers see what changed.",
            ),
        ),
        migrations.AlterField(
            model_name="person",
            name="referee_answers_decided",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text="The referee answers as they were when the Soccer league organizers or an organizer last decided on this person (or made the referee record from them). What differs from this copy is shown as an update on their page.",
            ),
        ),
        migrations.AlterField(
            model_name="tournamentmembership",
            name="role",
            field=models.CharField(choices=[("host", "Organizer")], max_length=10),
        ),
        migrations.AlterField(
            model_name="tournament",
            name="volunteers_may_decide_requests",
            field=models.BooleanField(
                default=True,
                help_text="Besides organizers and the league organizers of the requested leagues' sports, the tournament's other volunteers may accept or decline a volunteer request, only for applications of their own sport.",
                verbose_name="Volunteers may decide volunteer requests",
            ),
        ),
        migrations.RunPython(forwards, backwards),
    ]
