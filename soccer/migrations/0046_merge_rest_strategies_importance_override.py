from django.db import migrations


class Migration(migrations.Migration):
    """Joins the two 0045 leaves: ``rest_strategies`` (#484) and ``match_importance_override`` (#471)."""

    dependencies = [
        ("soccer", "0045_match_importance_override"),
        ("soccer", "0045_rest_strategies"),
    ]

    operations = []
