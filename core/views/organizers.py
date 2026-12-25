"""Adding and removing a tournament's organizers, from the Organizers card of Everyone."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views import View

from core.ids import parse_pk
from core.mail.volunteer_texts import notify_grant
from core.mixins import CapabilityRequiredMixin
from core.models import TournamentMembership
from core.roles import Cap
from core.views.auth import _get_or_create_user
from core.web.post_actions import PostActions


class OrganizersView(PostActions, CapabilityRequiredMixin, View):
    """POST ``action=add_organizer`` with ``email``, or ``remove_organizer`` with ``pk``."""

    required_caps = Cap.TOURNAMENT_HOSTS_MANAGE
    http_method_names = ["post"]

    def do_add_organizer(self, request):
        email = (request.POST.get("email") or "").strip().lower()
        back = redirect(self.url("tournament:people"))
        with transaction.atomic():
            user = _get_or_create_user(email) if email else None
            if user is None:
                messages.error(request, "Enter a valid email address.")
                return back
            # Inactive accounts hold no rights (core.scopes): it would only wake on reactivation.
            if not user.is_active:
                messages.error(request, f"{user.email} is deactivated. Pick an active account.")
                return back
            _, created = TournamentMembership.objects.update_or_create(
                user=user,
                tournament=self.tournament,
                defaults={"role": TournamentMembership.Role.HOST},
            )
        if created:
            messages.success(request, f"{user.email} is now an organizer.")
            notify_grant(user, self.tournament, [])
        else:
            messages.info(request, f"{user.email} already is an organizer.")
        return back

    def do_remove_organizer(self, request):
        membership = get_object_or_404(
            TournamentMembership, pk=parse_pk(request.POST.get("pk")), tournament=self.tournament
        )
        if membership.user_id == request.user.pk:
            messages.error(request, "You cannot remove your own organizer permissions.")
        else:
            membership.delete()
            messages.success(request, f"{membership.user.email} is no longer an organizer.")
        return redirect(self.url("tournament:people"))
