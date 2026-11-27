import core.mail.models
from django.db import migrations
from django.db.models import F, Value
from django.db.models.functions import Concat


def kind_is_the_first_type(apps, schema_editor):
    OutboundEmail = apps.get_model("core", "OutboundEmail")
    OutboundEmail.objects.filter(types="").update(
        types=Concat(Value("|"), F("kind"), Value("|"))
    )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0043_mailing"),
    ]

    operations = [
        migrations.AddField(
            model_name="outboundemail",
            name="types",
            field=core.mail.models.TagListField(blank=True),
        ),
        migrations.RunPython(kind_is_the_first_type, migrations.RunPython.noop),
    ]
