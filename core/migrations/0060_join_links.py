import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def codes_to_links(apps, schema_editor):
    """The tournament's single join code becomes one join link, same code (printed QR codes keep
    working). It auto-approves with no roles: that is exactly what the code did before, so nothing
    new is granted and nobody who used to join at once now has to wait."""
    Tournament = apps.get_model("core", "Tournament")
    JoinLink = apps.get_model("core", "JoinLink")
    for tournament in Tournament.objects.exclude(join_code__isnull=True).exclude(join_code=""):
        JoinLink.objects.create(
            tournament=tournament,
            label="Referees",
            code=tournament.join_code,
            role_keys=[],
            auto_approve=True,
            active=True,
        )


def links_to_codes(apps, schema_editor):
    """Back: the oldest active link's code is the tournament's code again."""
    Tournament = apps.get_model("core", "Tournament")
    JoinLink = apps.get_model("core", "JoinLink")
    for tournament in Tournament.objects.all():
        link = JoinLink.objects.filter(tournament=tournament, active=True).order_by("id").first()
        if link is not None:
            tournament.join_code = link.code
            tournament.save(update_fields=["join_code"])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0059_referees_may_decide_requests'),
    ]

    operations = [
        migrations.CreateModel(
            name='JoinLink',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(help_text='Tells the links apart, e.g. "Referees" or "Helpers Saturday".', max_length=100)),
                ('code', models.CharField(editable=False, max_length=8, unique=True)),
                ('role_keys', models.JSONField(blank=True, default=list, help_text='The roles pre-ticked when the request is approved. Never includes host.')),
                ('auto_approve', models.BooleanField(default=False, help_text='Risky: anyone who opens this link is added at once, with the roles above and no approval, so anyone the link reaches gets them. Leave it off unless the link is only shared with people you already trust.', verbose_name='Auto-approve')),
                ('active', models.BooleanField(default=True, help_text='Off: the link and its QR code stop working.')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('tournament', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='join_links', to='core.tournament')),
            ],
            options={
                'ordering': ['created_at', 'id'],
            },
        ),
        migrations.AddField(
            model_name='volunteerrequest',
            name='can_leagues',
            field=models.ManyToManyField(blank=True, help_text='Leagues they can referee but do not especially want to (R32).', related_name='+', to='core.league'),
        ),
        migrations.AddField(
            model_name='volunteerrequest',
            name='join_link',
            field=models.ForeignKey(blank=True, help_text='The join link they came through, if any.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='volunteer_requests', to='core.joinlink'),
        ),
        migrations.RunPython(codes_to_links, links_to_codes),
        migrations.RemoveField(
            model_name='tournament',
            name='join_code',
        ),
    ]
