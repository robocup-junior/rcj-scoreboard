from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0044_team_rest"),
        ("soccer", "0046_match_importance_override"),
    ]

    # The referee planning foundation adds Match.importance_override in 0046. Keep this
    # original schedule PR migration as a graph join without applying the field twice.
    operations = []
