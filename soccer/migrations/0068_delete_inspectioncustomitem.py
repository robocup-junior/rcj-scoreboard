"""Retire the old host-added inspection items (NB-57).

``0063`` copied every custom item into its league's checklist as an ordinary item (key
``custom_<n>``); nothing reads the table any more. It is dropped with its rows, like the rest
of the old inspection tables in ``0069`` (nothing is copied to the new app). Reversing
recreates the empty table.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("soccer", "0067_merge_inspection_and_labels")]
    operations = [
        migrations.DeleteModel(name="InspectionCustomItem"),
    ]
