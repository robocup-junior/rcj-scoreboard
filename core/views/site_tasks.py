"""Acknowledge a site task on the start page, or undo it (``core.site_tasks``). Site admins only.

The form posts the cases the page showed (``case``): acknowledging writes only those that are
still open, so a case that arrived after the page was loaded is not acknowledged unseen.
"""

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils import timezone
from django.views import View

from core.mixins import SiteAdminRequiredMixin
from core.models import TodoDismissal
from core.site_tasks import current_tasks


class _SiteTaskWriteView(SiteAdminRequiredMixin, View):
    http_method_names = ["post", "options"]

    def item(self):
        key = self.request.POST.get("key", "")
        return next((item for item in current_tasks(timezone.now()) if item.key == key), None)

    def shown_cases(self, item) -> list[str]:
        """The cases of ``item`` that the page showed and that are still open."""
        shown = set(self.request.POST.getlist("case"))
        return [key for key in item.keys if key in shown]


class AcknowledgeSiteTaskView(_SiteTaskWriteView):
    def post(self, request, *args, **kwargs):
        item = self.item()
        if item is None:
            # Solved meanwhile: nothing to acknowledge.
            messages.info(request, "That problem is solved already.")
            return redirect("core:home")
        cases = self.shown_cases(item)
        with transaction.atomic():
            for key in cases:
                TodoDismissal.objects.get_or_create(
                    tournament=None, key=key, defaults={"dismissed_by": request.user}
                )
        if len(cases) < len(item.keys):
            messages.warning(
                request,
                f"“{item.title}” has a new case since the page was loaded. Look at it, then "
                "acknowledge again.",
            )
            return redirect("core:home")
        if item.stays:
            messages.success(
                request, f"Acknowledged “{item.title}”. It stays on the list until it is fixed."
            )
        else:
            messages.success(
                request, f"Acknowledged “{item.title}”. It comes back if it happens again."
            )
        return redirect("core:home")


class SiteTaskUndoView(_SiteTaskWriteView):
    def post(self, request, *args, **kwargs):
        item = self.item()
        if item is None:
            return HttpResponseBadRequest("Unknown site task.")
        with transaction.atomic():
            for row in TodoDismissal.objects.filter(tournament=None, key__in=item.keys):
                row.delete()  # one by one, so each removal reaches the audit trail
        messages.success(request, "Put back on the list.")
        return redirect("core:home")
