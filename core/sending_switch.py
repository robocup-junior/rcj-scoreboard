"""Whether the outbox sends mail (#184).

Site admins switch it on in Django admin ("Site settings", ``SiteSettings.mail_sending_enabled``,
off until they do). While it is off, mail is still queued and listed on the Outgoing messages pages,
but ``send_due_notifications`` sends nothing (``core.notifications.outbox.drain`` stops before
claiming a row). Mail a person sends from a page (sign-in links, replies, a composed mail sent
at once) does not go through the outbox and is not stopped. It is read on every pass, so a
change applies to the next pass at once.
"""

from core.models import SiteSettings


def sends_mail() -> bool:
    return SiteSettings.objects.filter(mail_sending_enabled=True).exists()
