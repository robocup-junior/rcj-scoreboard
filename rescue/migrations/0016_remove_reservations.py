from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("rescue", "0015_documentconfig_scope"),
    ]

    operations = [
        migrations.DeleteModel(name="RescueReservationBooking"),
        migrations.DeleteModel(name="RescueReservationSlot"),
        migrations.DeleteModel(name="RescueReservation"),
    ]
