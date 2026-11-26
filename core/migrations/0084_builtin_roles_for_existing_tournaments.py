from django.db import migrations

from core.migration_audit import summary

#: ``core.roles.ROLES`` as of writing, frozen: (key, name, sport, committee).
ROLES = (
    ("rescue.committee", "Rescue committee", "rescue", True),
    ("rescue.judge", "Rescue judge", "rescue", False),
    ("rescue.inspector", "Rescue: Robot inspector", "rescue", False),
    ("rescue.reviewer", "Rescue: Document reviewer", "rescue", False),
    ("onstage.committee", "OnStage committee", "onstage", True),
    ("onstage.judge", "OnStage judge", "onstage", False),
    ("onstage.reviewer", "OnStage: Document reviewer", "onstage", False),
    ("soccer.committee", "Soccer committee", "soccer", True),
    ("soccer.inspector", "Soccer: Robot inspector", "soccer", False),
    ("soccer.reviewer", "Soccer: Document reviewer", "soccer", False),
)


def add_builtin_roles(apps, schema_editor):
    """Give every tournament the built-in roles a new tournament gets (one per permission set,
    plus the soccer referee role), and carry its role settings over from the permission keys
    0083 replaced: the default roles are the non-committee ones the host had not excluded, and
    a join link gets the roles of its keys. A link with a soccer key enlisted its joiners as
    referees (main's ``JoinLink.enlists_referee``), so it gets the referee role too
    (``JoinLink.gives_referee``); a link without keys stays without roles and keeps waiting."""
    db = schema_editor.connection.alias
    Tournament = apps.get_model("core", "Tournament")
    Role = apps.get_model("core", "Role")
    for tournament in Tournament.objects.using(db).filter(roles__isnull=True):
        by_key = {
            key: Role.objects.using(db).create(
                tournament=tournament, name=name, sport=sport, permission=key
            )
            for key, name, sport, _committee in ROLES
        }
        referee = Role.objects.using(db).create(
            tournament=tournament, name="Referee", sport="soccer", is_referee=True
        )
        soccer = {key for key, _name, sport, _committee in ROLES if sport == "soccer"}
        excluded = set(tournament.default_roles_excluded or [])
        defaults = [
            by_key[key]
            for key, _name, _sport, committee in ROLES
            if not committee and key not in excluded
        ]
        tournament.default_roles.set(defaults)
        links = 0
        for link in tournament.join_links.using(db).all():
            roles = [by_key[key] for key in link.role_keys or [] if key in by_key]
            if any(key in soccer for key in link.role_keys or []):
                roles.append(referee)
            if roles:
                link.roles.set(roles)
                links += 1
        changes = {"roles": ["none", f"{len(ROLES) + 1} built-in roles"]}
        if links:
            changes["join link roles"] = ["permission keys", f"roles on {links} link(s)"]
        summary(
            apps,
            tournament_id=tournament.pk,
            changes=changes,
            note=(
                "The tournament got the built-in roles; its default roles and join links keep "
                "the roles they had."
            ),
            migration="core.0084_builtin_roles_for_existing_tournaments",
        )
    if schema_editor.connection.vendor == "postgresql":
        # Run the pending foreign-key checks before the fields below are dropped.
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        schema_editor.execute("SET CONSTRAINTS ALL DEFERRED")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0083_people"),
    ]

    operations = [
        migrations.RunPython(add_builtin_roles, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="joinlink",
            name="role_keys",
        ),
        migrations.RemoveField(
            model_name="tournament",
            name="default_roles_excluded",
        ),
    ]
