"""``/mail-sending/``: the site admin's view of the scheduler (#184).

The ``scheduler`` service runs ``send_due_notifications`` every minute and
``generate_regular_notifications`` every five minutes (``scripts/run-scheduler.sh``). The page
shows when the last pass ran and warns once that is more than ``LATE_AFTER`` ago, shows whether
sending is switched on (``core.sending_switch``) and offers "Run now", which runs both commands
once, each on its own, so one failing still runs the other.
"""

import logging
from datetime import timedelta
from io import StringIO

from django.conf import settings
from django.contrib import messages
from django.core.management import call_command
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core import sending_switch
from core.models import NotifierStatus, OutboundEmail
from core.shorturl import SiteAdminRequiredMixin

logger = logging.getLogger(__name__)

#: The scheduler sends every minute; a last pass older than this means it is not running.
LATE_AFTER = timedelta(minutes=5)

#: What "Run now" runs, in this order: queue the timed mail, then send what is due.
COMMANDS = ("generate_regular_notifications", "send_due_notifications")


def scheduler_late(status: NotifierStatus | None) -> bool:
    age = status.age_seconds() if status else None
    return age is None or age > LATE_AFTER.total_seconds()


class MailSendingView(SiteAdminRequiredMixin, TemplateView):
    template_name = "notifications/mail_sending.html"

    def get_context_data(self, **kwargs):
        status = NotifierStatus.objects.filter(pk=1).first()
        return super().get_context_data(
            notifier=status,
            late=scheduler_late(status),
            late_minutes=int(LATE_AFTER.total_seconds() // 60),
            sending_on=sending_switch.sends_mail(),
            test_mode=settings.MAIL_TEST_MODE,
            queued=OutboundEmail.objects.filter(status=OutboundEmail.Status.QUEUED).count(),
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        for name in COMMANDS:
            output, problems = StringIO(), StringIO()
            try:
                call_command(name, stdout=output, stderr=problems)
            except Exception:
                logger.exception("Run now: %s failed", name)
                messages.error(request, f"{name} failed; the server log has the error.")
                continue
            done = output.getvalue().strip() or "done"
            # A planner that failed, or a pass that stopped early, is reported on stderr.
            if problem := problems.getvalue().strip():
                messages.warning(request, f"{name}: {done}. {problem}")
            else:
                messages.success(request, f"{name}: {done}")
        return redirect("core:mail_sending")
