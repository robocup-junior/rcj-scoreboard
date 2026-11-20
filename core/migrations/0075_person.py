"""``Volunteer`` becomes ``Person``: the rows stay, gender and age go, the application fields
arrive. Existing rows become ``approved`` people."""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0074_system_mail_template_drop_surveys"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="volunteer", name="core_volunteer_league_type_valid"
        ),
        migrations.RemoveConstraint(
            model_name="volunteer", name="core_volunteer_one_account_per_tournament"
        ),
        migrations.RemoveConstraint(
            model_name="volunteer", name="core_volunteer_email_per_tournament"
        ),
        migrations.RemoveConstraint(
            model_name="volunteer", name="core_volunteer_external_id_per_tournament"
        ),
        migrations.RemoveConstraint(
            model_name="volunteerassignment", name="core_volunteerassignment_uniq"
        ),
        migrations.RenameModel(old_name="Volunteer", new_name="Person"),
        migrations.RenameField(
            model_name="volunteerassignment", old_name="volunteer", new_name="person"
        ),
        migrations.RemoveField(model_name="person", name="gender"),
        migrations.RemoveField(model_name="person", name="age"),
        migrations.AlterField(
            model_name="person",
            name="tournament",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="people",
                to="core.tournament",
            ),
        ),
        migrations.AlterField(
            model_name="person",
            name="user",
            field=models.ForeignKey(
                blank=True,
                help_text="Sign-in account, so the person can be granted permissions to this tournament.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="person_records",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="status",
            field=models.CharField(
                choices=[
                    ("applied", "Applied"),
                    ("approved", "Approved"),
                    ("declined", "Declined"),
                ],
                default="approved",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="days_available",
            field=models.JSONField(
                blank=True, default=list, help_text="The days they can help, as ISO dates."
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="tshirt_size",
            field=models.CharField(
                blank=True,
                choices=[
                    ("xs", "XS"),
                    ("s", "S"),
                    ("m", "M"),
                    ("l", "L"),
                    ("xl", "XL"),
                    ("xxl", "XXL"),
                    ("xxxl", "XXXL"),
                ],
                default="",
                max_length=4,
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="languages",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="person",
            name="application_note",
            field=models.TextField(
                blank=True,
                default="",
                max_length=1000,
                validators=[django.core.validators.MaxLengthValidator(1000)],
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="applied_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="person",
            name="decided_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="decided_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="person",
            constraint=models.CheckConstraint(
                condition=models.Q(("league_type__in", ["", "soccer", "rescue", "onstage"])),
                name="core_person_league_type_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="person",
            constraint=models.UniqueConstraint(
                condition=models.Q(("user__isnull", False)),
                fields=("tournament", "user"),
                name="core_person_one_account_per_tournament",
                violation_error_message=(
                    "That sign-in account is already linked to another person here."
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="person",
            constraint=models.UniqueConstraint(
                models.F("tournament"),
                django.db.models.functions.text.Lower("email"),
                condition=models.Q(("email", ""), _negated=True),
                name="core_person_email_per_tournament",
                violation_error_message=(
                    "Another person in this tournament already uses that email address."
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="person",
            constraint=models.UniqueConstraint(
                models.F("tournament"),
                django.db.models.functions.text.Lower("external_id"),
                condition=models.Q(("external_id", ""), _negated=True),
                name="core_person_external_id_per_tournament",
                violation_error_message="Another person in this tournament already has that id.",
            ),
        ),
        migrations.AddConstraint(
            model_name="volunteerassignment",
            constraint=models.UniqueConstraint(
                fields=("person", "role"), name="core_volunteerassignment_uniq"
            ),
        ),
    ]
