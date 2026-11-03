from django.db import migrations, models


def league_fk_to_m2m(apps, schema_editor):
    EventBlock = apps.get_model('core', 'EventBlock')
    Through = EventBlock.leagues.through
    rows = [
        Through(eventblock_id=pk, league_id=league_id)
        for pk, league_id in EventBlock.objects.filter(league__isnull=False).values_list('pk', 'league_id')
    ]
    Through.objects.bulk_create(rows)


def m2m_to_league_fk(apps, schema_editor):
    # Lossy by design: a block for several leagues keeps the first; none stays "every league".
    EventBlock = apps.get_model('core', 'EventBlock')
    for block in EventBlock.objects.all():
        first = block.leagues.order_by('pk').first()
        if first is not None:
            block.league_id = first.pk
            block.save(update_fields=['league'])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0044_teamevent'),
    ]

    operations = [
        migrations.AddField(
            model_name='eventblock',
            name='leagues',
            field=models.ManyToManyField(blank=True, help_text='Leave empty for a block that applies to every league.', related_name='event_blocks_m2m', to='core.league'),
        ),
        migrations.RunPython(league_fk_to_m2m, m2m_to_league_fk),
        migrations.RemoveConstraint(
            model_name='eventblock',
            name='core_eventblock_one_global_lunch_per_day',
        ),
        migrations.RemoveConstraint(
            model_name='eventblock',
            name='core_eventblock_one_league_lunch_per_day',
        ),
        migrations.RemoveField(
            model_name='eventblock',
            name='league',
        ),
        migrations.AlterField(
            model_name='eventblock',
            name='leagues',
            field=models.ManyToManyField(blank=True, help_text='Leave empty for a block that applies to every league.', related_name='event_blocks', to='core.league'),
        ),
    ]
