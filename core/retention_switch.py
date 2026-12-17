"""Whether this server deletes personal data when a tournament is archived (#692).

``ARCHIVE_DELETES_DATA`` (settings, off unless set): while it is off, archiving only locks
the tournament and drops its queued mail, "Delete kept data" on the Archive page refuses,
and no audit entry is rewritten (``core.notifications.archive.redact_action_addresses``, and
``core.activity.audit``'s masking of a deleted enquiry's subject).
"""

from django.conf import settings


def deletes_data() -> bool:
    return settings.ARCHIVE_DELETES_DATA
