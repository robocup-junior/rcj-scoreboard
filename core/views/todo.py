"""Dismiss and restore a to-do item (#386). Both POST-only, host-level, logged by the audit trail."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View

from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import TodoDismissal
from core.roles import Cap
from core.setup.todo import State, can_dismiss, tournament_todo
from core.web.nav import safe_next_url


class _TodoWriteView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    # Hosts dismiss anywhere, committees in their own sport's leagues and the unmet role
    # requirements they see (``can_dismiss``);
    # the gate lets in anyone who configures some league, the item decides the rest.
    required_caps = Cap.LEAGUE_CONFIGURE
    http_method_names = ["post", "options"]

    def current_items(self):
        grouped = tournament_todo(self.tournament, staff=self.staff, user=self.request.user)
        return {item.key: item for items in grouped.values() for item in items}

    def done_url(self):
        return safe_next_url(self.request, post_only=True) or reverse(
            "tournament:dashboard", kwargs={"slug": self.tournament.slug}
        )


class TodoDismissView(_TodoWriteView):
    def post(self, request, *args, **kwargs):
        key = request.POST.get("key", "")
        item = self.current_items().get(key)
        if item is None:
            return HttpResponseBadRequest("Unknown to-do item.")
        if not can_dismiss(self.staff, item):
            raise PermissionDenied("Only organizers can dismiss this item.")
        if item.state == State.DONE:
            messages.info(request, f"“{item.title}” is already done.")
        elif item.clearance and request.POST.get("covers") != item.covers_digest:
            messages.error(
                request,
                "These matches changed since you opened the page, so nothing was cleared. "
                "Look at them again, then press Clear.",
            )
        else:
            with transaction.atomic():
                for dismissed in item.covers or (key,):
                    TodoDismissal.objects.get_or_create(
                        tournament=self.tournament,
                        key=dismissed,
                        defaults={"dismissed_by": request.user},
                    )
            verb = "Cleared" if item.clearance else "Dismissed"
            messages.success(request, f"{verb} “{item.title}”. You can undo it from the list.")
        return redirect(self.done_url())


class TodoRestoreView(_TodoWriteView):
    def post(self, request, *args, **kwargs):
        key = request.POST.get("key", "")
        item = self.current_items().get(key)
        # A dismissal whose item is gone can only be cleared by a host.
        stale = (
            item is None
            and TodoDismissal.objects.filter(tournament=self.tournament, key=key).exists()
        )
        if stale and Cap.TOURNAMENT_SETTINGS not in self.staff.caps():
            raise PermissionDenied("Only organizers can restore this item.")
        if item is not None and not can_dismiss(self.staff, item):
            raise PermissionDenied("Only organizers can restore this item.")
        with transaction.atomic():
            keys = (item.covers or (key,)) if item is not None else (key,)
            for row in TodoDismissal.objects.filter(tournament=self.tournament, key__in=keys):
                row.delete()  # one by one, so each removal reaches the audit trail
        messages.success(request, "Put back on the list.")
        return redirect(self.done_url())
