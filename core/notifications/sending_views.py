"""``/mail-sending/``: the site admin's view of the scheduler (#184).

The ``scheduler`` service runs ``send_due_notifications`` every minute and
``generate_regular_notifications`` every five minutes (``scripts/run-scheduler.sh``). The page
shows when the last pass ran and warns once that is more than ``NOTIFIER_STALE_SECONDS`` ago,
shows whether sending is switched on (``core.sending_switch``) and offers "Run now", which runs
both commands once, each on its own, so one failing still runs the other.
"""

import logging
from io import StringIO

from django.conf import settings
from django.contrib import messages
from django.core.management import call_command
from django.shortcuts import redirect
from django.utils import translation
from django.utils.formats import date_format
from django.utils.timezone import localtime
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext
from django.views.generic import TemplateView

from core.mixins import SiteAdminRequiredMixin
from core.models import NotifierStatus, OutboundEmail, SiteSettings
from core.notifications.passes import manual_batch

logger = logging.getLogger(__name__)

#: What "Run now" runs, in this order: queue the timed mail, then send what is due.
COMMANDS = ("generate_regular_notifications", "send_due_notifications")


def stale_minutes() -> int:
    """``NOTIFIER_STALE_SECONDS`` in whole minutes, for the pages that say how long is late."""
    return max(1, settings.NOTIFIER_STALE_SECONDS // 60)


class MailSendingView(SiteAdminRequiredMixin, TemplateView):
    template_name = "notifications/mail_sending.html"

    def get_context_data(self, **kwargs):
        status = NotifierStatus.current()
        return super().get_context_data(
            notifier=status,
            late=status is None or status.is_stale(),
            late_minutes=stale_minutes(),
            sending_on=SiteSettings.sends_mail(),
            test_mode=settings.MAIL_TEST_MODE,
            queued=OutboundEmail.objects.filter(status=OutboundEmail.Status.QUEUED).count(),
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        for name in COMMANDS:
            output, problems = StringIO(), StringIO()
            try:
                # As the scheduler runs it: what it writes and keeps is not in this reader's language.
                with translation.override("en"):
                    call_command(name, "--manual", stdout=output, stderr=problems)
            except Exception:
                logger.exception("Run now: %s failed", name)
                failed = _("%(name)s failed; the server log has the error.")
                messages.error(request, failed % {"name": name})
                continue
            done = output.getvalue().strip() or _("done")
            # A planner that failed, or a pass that stopped early, is reported on stderr.
            if problem := problems.getvalue().strip():
                messages.warning(request, f"{name}: {done}. {problem}")
            else:
                messages.success(request, f"{name}: {done}")
        messages.info(request, manual_run_notice(NotifierStatus.current()))
        return redirect("core:mail_sending")


def manual_run_notice(status: NotifierStatus | None) -> str:
    """What "Run now" hides: its pass counts as a recent run, so no page warns that the
    scheduler is late for the next few minutes, even if it has stopped."""
    minutes = stale_minutes()
    at = status.scheduler_pass_at if status else None
    values = {"batch": manual_batch(), "minutes": minutes}
    if at:
        values["when"] = date_format(localtime(at), pgettext("date format", "j M Y, H:i T"))
        text = ngettext(
            "This manual run sends at most %(batch)s messages; the scheduler sends the rest. "
            "It hides the “scheduler has not run” warning for %(minutes)s minute; "
            "the scheduler itself last ran at %(when)s.",
            "This manual run sends at most %(batch)s messages; the scheduler sends the rest. "
            "It hides the “scheduler has not run” warning for %(minutes)s minutes; "
            "the scheduler itself last ran at %(when)s.",
            minutes,
        )
    else:
        text = ngettext(
            "This manual run sends at most %(batch)s messages; the scheduler sends the rest. "
            "It hides the “scheduler has not run” warning for %(minutes)s minute; "
            "the scheduler itself has not run yet.",
            "This manual run sends at most %(batch)s messages; the scheduler sends the rest. "
            "It hides the “scheduler has not run” warning for %(minutes)s minutes; "
            "the scheduler itself has not run yet.",
            minutes,
        )
    return text % values
