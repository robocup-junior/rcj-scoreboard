import django.core.validators
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0046_match_importance_override"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="refereeplansettings",
            name="w_midday_break",
        ),
        migrations.AlterField(
            model_name="referee",
            name="experience_level",
            field=models.DecimalField(
                blank=True,
                decimal_places=1,
                help_text=(
                    "0–5, decimals allowed; the tournament's experienced level (3.0 unless a "
                    "host changed it) or more counts as experienced"
                ),
                max_digits=3,
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(Decimal("0")),
                    django.core.validators.MaxValueValidator(Decimal("5")),
                ],
            ),
        ),
    ]
