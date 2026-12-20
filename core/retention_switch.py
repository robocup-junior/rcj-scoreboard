"""Whether this server deletes personal data when a tournament is archived (#692).

``ARCHIVE_DELETES_DATA`` (settings, off unless set): while it is off, archiving only locks
the tournament and drops its queued mail, "Delete kept data" on the Archive page refuses,
and archiving rewrites no audit entry (``core.notifications.archive.forget_followers`` and
``core.enquiries.retention.delete_for_archive`` run only with it on).
"""

from django.conf import settings


def deletes_data() -> bool:
    return settings.ARCHIVE_DELETES_DATA
