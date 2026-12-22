"""POST of the "Approved volunteers" panel: tick or untick the roles the viewer holds.

The panel has its own gate (the viewer gives roles they hold, takes back what they gave), so it
gives and takes through ``core.people.service.give_role`` and ``take_role`` directly."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.generic import View

from core.archive import TournamentArchived, lock_tournament
from core.mail.volunteer_texts import notify_grant
from core.mixins import RoleRequiredMixin, archived_response
from core.models import User
from core.people.peers import can_take_back, may_manage_peers, viewer_columns
from core.people.service import (
    give_role,
    held_permissions,
    permission_role,
    take_role,
)
from core.web.nav import safe_next_url


class _PeerRolesGate(RoleRequiredMixin):
    """Who may use the panel: the people who may decide volunteer requests."""

    def has_required_role(self, user, tournament) -> bool:
        return may_manage_peers(user, tournament, self.staff)

    def permission_denied_message(self) -> str:
        return (
            "Only organizers, committees and (if the organizers allow it) other volunteers can change "
            "volunteers' roles here."
        )


class VolunteerPeerRolesView(_PeerRolesGate, View):
    """``user`` and the ticked ``roles`` among ``roles_shown`` (the viewer's columns).

    Giving a role needs the viewer to hold it; taking one back needs them to have granted it, or
    to be the person themselves (VOL-9 a). Anything else is refused as a whole.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                return self._apply(request)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        except ValidationError as exc:
            # The referee role stays while its referee has matches to play (take_role).
            return self._answer(request, " ".join(exc.messages), ok=False, status=400)

    def _answer(self, request, message, *, ok=True, status=200):
        if request.headers.get("X-Requested-With") == "fetch":
            return JsonResponse({"ok": ok, "message": message}, status=status)
        (messages.success if ok else messages.error)(request, message)
        return redirect(safe_next_url(request) or self.url("tournament:dashboard"))

    def _apply(self, request):
        tournament, actor = self.tournament, request.user
        user_id = request.POST.get("user", "")
        person = User.objects.filter(pk=user_id).first() if user_id.isdigit() else None
        grants = (
            {
                g.role.permission: g
                for g in held_permissions(
                    person__tournament=tournament, person__user=person
                ).select_related("person", "role")
            }
            if person
            else {}
        )
        if not grants:
            return self._answer(
                request,
                "This person holds no role here any more. Reload the page.",
                ok=False,
                status=404,
            )
        columns = {role.key for role in viewer_columns(actor, tournament)}
        shown = {k for k in request.POST.getlist("roles_shown") if k in columns} or columns
        wanted = {k for k in request.POST.getlist("roles") if k in shown}
        held = {k for k in grants if k in shown}
        added, removed = wanted - held, held - wanted
        if any(not can_take_back(actor, person, grants[k]) for k in removed):
            return self._answer(
                request,
                "You can only take back a role you gave, or your own.",
                ok=False,
                status=403,
            )
        if added and not person.is_active:
            return self._answer(
                request,
                f"{person.email} is deactivated. Roles can only be removed.",
                ok=False,
                status=400,
            )
        holder = next(iter(grants.values())).person
        newly = [
            key
            for key in sorted(added)
            if give_role(holder, permission_role(tournament, key), by=actor)[1]
        ]
        for key in sorted(removed):
            take_role(holder, grants[key].role)
        if newly:
            roles = [permission_role(tournament, k) for k in newly]
            notify_grant(holder, tournament, roles)  # to their account, linked to the volunteer
        message = f"Roles updated for {person.email}." if (added or removed) else ""
        return self._answer(request, message)
