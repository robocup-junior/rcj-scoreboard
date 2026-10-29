from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0037_tournament_league_day_window'),
    ]

    operations = [
        migrations.AddField(
            model_name='tournament',
            name='join_code',
            field=models.CharField(blank=True, editable=False, help_text='Referee self-join code for /join/<code>/. Empty means joining is off.', max_length=8, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='tournament',
            name='show_join_link_to_members',
            field=models.BooleanField(default=True, help_text='Hosts, staff and referees of this tournament see the join link and QR code on its main page, so they can invite other referees. Hosts always see it on the Referees page.', verbose_name='Show the referee join link to members'),
        ),
    ]
