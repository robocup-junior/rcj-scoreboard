"""``Person.wants_referee`` goes: a Referee wish is the offer to referee (``0084``)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0084_referee_offer_to_wishes")]

    operations = [migrations.RemoveField(model_name="person", name="wants_referee")]
