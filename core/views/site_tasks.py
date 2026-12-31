"""Acknowledge a site task on the start page, or undo it (``core.site_tasks``). Site admins only."""

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils import timezone
from django.views import View

from core.mixins import SiteAdminRequiredMixin
from core.models import SiteTaskAck
from core.site_tasks import current_tasks


class _SiteTaskWriteView(SiteAdminRequiredMixin, View):
    http_method_names = ["post", "options"]

    def item(self):
        key = self.request.POST.get("key", "")
        return next((item for item in current_tasks(timezone.now()) if item.key == key), None)


class SiteTaskAckView(_SiteTaskWriteView):
    def post(self, request, *args, **kwargs):
        item = self.item()
        if item is None:
            # Solved meanwhile: nothing to acknowledge.
            messages.info(request, "That problem is solved already.")
            return redirect("core:home")
        with transaction.atomic():
            for key in item.keys:
                SiteTaskAck.objects.get_or_create(key=key, defaults={"acked_by": request.user})
        if item.persistent:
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
            for row in SiteTaskAck.objects.filter(key__in=item.keys):
                row.delete()  # one by one, so each removal reaches the audit trail
        messages.success(request, "Put back on the list.")
        return redirect("core:home")
