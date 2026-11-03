from django.db import migrations


class Migration(migrations.Migration):
    """Join E's schedule repair migrations to the referee planner and knockout leaves."""

    dependencies = [
        ("soccer", "0046_merge_rest_strategies_importance_override"),
        ("soccer", "0049_merge_knockout_and_refplan"),
    ]

    operations = []
