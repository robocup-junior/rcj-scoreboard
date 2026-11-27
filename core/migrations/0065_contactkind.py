import django.db.models.deletion
import django.db.models.functions.text
from django.db import migrations, models

#: key, name, order: a frozen copy of ``core.teams.contact_kinds.SEED``.
_SEED = (("member", "Member", 0), ("mentor", "Mentor", 10))


def seed(apps, schema_editor):
    """Every tournament starts with Member and Mentor, the two kinds a contact had before. The
    rows are written outside the audit layer: one entry per tournament says so."""
    from core.activity import migration_audit

    Tournament = apps.get_model("core", "Tournament")
    ContactKind = apps.get_model("core", "ContactKind")
    ids = list(Tournament.objects.values_list("pk", flat=True))
    ContactKind.objects.bulk_create(
        [
            ContactKind(tournament_id=t, key=key, name=name, order=order, built_in=True)
            for t in ids
            for key, name, order in _SEED
        ]
    )
    for tournament_id in ids:
        migration_audit.summary(
            apps,
            tournament_id=tournament_id,
            changes={"contact_kinds": ["", "2 contact kinds added (Member, Mentor)"]},
            note="2 contact kinds added (Member, Mentor)",
            migration="core.0065_contactkind",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0064_team_portal_token"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.CreateModel(
            name="ContactKind",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.SlugField(max_length=40)),
                ("name", models.CharField(max_length=60)),
                ("order", models.PositiveSmallIntegerField(default=0)),
                ("built_in", models.BooleanField(default=False)),
                (
                    "tournament",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="contact_kinds",
                        to="core.tournament",
                    ),
                ),
            ],
            options={"ordering": ["order", "id"]},
        ),
        migrations.AddConstraint(
            model_name="contactkind",
            constraint=models.UniqueConstraint(
                fields=("tournament", "key"), name="core_contactkind_tournament_key_uniq"
            ),
        ),
        migrations.AddConstraint(
            model_name="contactkind",
            constraint=models.UniqueConstraint(
                models.F("tournament"),
                django.db.models.functions.text.Lower("name"),
                name="core_contactkind_tournament_name_ci_uniq",
            ),
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
        migrations.RemoveConstraint(model_name="teamcontact", name="core_teamcontact_kind_valid"),
        migrations.AlterField(
            model_name="teamcontact",
            name="kind",
            field=models.CharField(default="member", max_length=40),
        ),
    ]
