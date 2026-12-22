"""Whether this site deletes personal data when a tournament is archived (#692, #753).

Site admins switch it on in Django admin ("Site settings", ``SiteSettings.archive_deletes_data``,
off until they do). While it is off, archiving only locks the tournament and drops its queued
mail, "Delete kept data" on the Archive page refuses, and archiving rewrites no audit entry
(``core.notifications.archive.forget_followers`` and ``core.enquiries.retention.delete_for_archive``
run only with it on). It is read on every call, so a change applies to the next archive at once.
"""

from core.models import SiteSettings


def deletes_data() -> bool:
    return SiteSettings.objects.filter(archive_deletes_data=True).exists()
