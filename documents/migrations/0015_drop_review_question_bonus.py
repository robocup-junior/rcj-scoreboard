"""Drops ``ReviewQuestion.bonus`` (see 0014)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("documents", "0014_drop_bonus_points_data")]

    operations = [migrations.RemoveField(model_name="reviewquestion", name="bonus")]
