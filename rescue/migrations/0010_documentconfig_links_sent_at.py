"""P-M14: ``links_sent_at`` was edited out of this step's own migration ("sent" is now derived
from the hand-in mails in ``OutboundEmail``). The file stays so the history numbering and the
dependency chain of the later migrations of this step do not change."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0009_teamdocumentversion"),
    ]

    operations = []
