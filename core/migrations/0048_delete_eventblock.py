"""One calendar event model, step 3 of 3: the old ``EventBlock`` table goes (its rows are
events since 0047)."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0047_event_blocks_to_events"),
    ]

    operations = [
        migrations.RemoveIndex(model_name="eventblock", name="core_eventblock_tourn_date"),
        migrations.RemoveConstraint(model_name="eventblock", name="core_eventblock_ends_after_start"),
        migrations.RemoveConstraint(
            model_name="eventblock", name="core_eventblock_grid_after_only_when_blocked"
        ),
        migrations.RemoveConstraint(
            model_name="eventblock", name="core_eventblock_custom_start_when_custom"
        ),
        migrations.RemoveConstraint(model_name="eventblock", name="core_eventblock_kind_valid"),
        migrations.DeleteModel(name="EventBlock"),
    ]
