from django.db import migrations


def kicker_bools_to_choices(apps, schema_editor):
    """The kicker answer moves from a yes/no bool to a yes / no / none choice (#380)."""
    Measurement = apps.get_model("soccer", "InspectionMeasurement")
    kicker = Measurement.objects.filter(criterion_key="kicker_compliant")
    kicker.filter(value_bool=True).update(value_choice="yes")
    kicker.filter(value_bool=False).update(value_choice="no")


def kicker_choices_to_bools(apps, schema_editor):
    Measurement = apps.get_model("soccer", "InspectionMeasurement")
    kicker = Measurement.objects.filter(criterion_key="kicker_compliant")
    kicker.filter(value_choice__in=["yes", "none"]).update(value_bool=True)
    kicker.filter(value_choice="no").update(value_bool=False)


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0053_inspection_conditions"),
    ]

    operations = [migrations.RunPython(kicker_bools_to_choices, kicker_choices_to_bools)]
