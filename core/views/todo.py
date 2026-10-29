"""Dismiss and restore a to-do item (#386). Both POST-only, host-level, logged by the audit trail."""

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.models import TodoDismissal
from core.roles import Cap
from core.todo import State, tournament_todo


class _TodoWriteView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    # Hosts decide which items a tournament does without; committees only see the list.
    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post", "options"]

    def current_items(self):
        grouped = tournament_todo(self.tournament, staff=self.staff)
        return {item.key: item for items in grouped.values() for item in items}

    def done_url(self):
        target = self.request.POST.get("next", "")
        if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={self.request.get_host()}, require_https=self.request.is_secure()
        ):
            return target
        return reverse("tournament:dashboard", kwargs={"slug": self.tournament.slug})


class TodoDismissView(_TodoWriteView):
    def post(self, request, *args, **kwargs):
        key = request.POST.get("key", "")
        item = self.current_items().get(key)
        if item is None:
            return HttpResponseBadRequest("Unknown to-do item.")
        if item.state == State.DONE:
            messages.info(request, f"“{item.title}” is already done.")
        else:
            with transaction.atomic():
                TodoDismissal.objects.get_or_create(
                    tournament=self.tournament, key=key, defaults={"dismissed_by": request.user}
                )
            messages.success(request, f"Dismissed “{item.title}”. You can undo it from the list.")
        return redirect(self.done_url())


class TodoRestoreView(_TodoWriteView):
    def post(self, request, *args, **kwargs):
        key = request.POST.get("key", "")
        with transaction.atomic():
            for row in TodoDismissal.objects.filter(tournament=self.tournament, key=key):
                row.delete()  # one by one, so each removal reaches the audit trail
        messages.success(request, "Put back on the list.")
        return redirect(self.done_url())
