"""Users & roles: hosts and committee members hand out the hardcoded staff roles.

Hosts (and site/region admins) grant any role, including tournament host; a committee
member grants the non-committee roles of their own sport. The reviewer role is written to
``rescue.DocumentReviewer`` because review assignments hang off that row. Grants go
through ``core.builtin_roles`` so a linked volunteer's assignments follow.
"""

import logging
from functools import cached_property

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, View

from core.archive import TournamentArchived, lock_tournament
from core.builtin_roles import add_grant, notify_grant, remove_grant
from core.default_roles import assignable_keys, default_role_keys_for
from core.join_links import ensure_default_join_links
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import (
    RegionAdmin,
    StaffGrant,
    TodoDismissal,
    TournamentMembership,
    VolunteerRequest,
)
from core.nav import safe_next_url
from core.roles import CAP_LABELS, REVIEWER_ROLES, ROLES, SPORTS_ORDERED, Cap, Role
from core.scopes import grantable_roles
from core.views.auth import _get_or_create_user
from core.views.join import join_links, link_role_ticks
from core.views.volunteer_request import volunteer_link
from core.volunteer_requests import SENTENCES, _role_names, add_role_ticks, join_summary
from core.widgets import PickGroup

HOST_OPTION = "host"

logger = logging.getLogger(__name__)


def _known_accounts(tournament) -> list:
    """Accounts that already work in this tournament or another of its region.

    Suggestions for the grant form; not every user on the site, so committee members
    don't get a directory of everyone's email.
    """
    from django.contrib.auth import get_user_model
    from django.db.models import Q

    from rescue.models import DocumentReviewer
    from soccer.models import Referee

    in_scope = Q(tournament=tournament)
    reviewer_scope = Q(league__tournament=tournament)
    if tournament.region:
        in_scope |= Q(tournament__region=tournament.region)
        reviewer_scope |= Q(league__tournament__region=tournament.region)
    ids = (
        set(TournamentMembership.objects.filter(in_scope).values_list("user", flat=True))
        | set(StaffGrant.objects.filter(in_scope).values_list("user", flat=True))
        | set(DocumentReviewer.objects.filter(reviewer_scope).values_list("user", flat=True))
        | set(Referee.objects.filter(in_scope, user__isnull=False).values_list("user", flat=True))
        | set(RegionAdmin.objects.filter(region=tournament.region).values_list("user", flat=True))
    )
    return list(
        get_user_model()
        .objects.filter(pk__in=ids, is_active=True)
        .order_by("email")
        .only("email", "first_name", "last_name")
    )


def _join(labels: list[str]) -> str:
    if len(labels) > 1:
        return ", ".join(labels[:-1]) + " and " + labels[-1]
    return labels[0] if labels else ""


class StaffRolesView(CapabilityRequiredMixin, TemplateView):
    template_name = "staff/roles.html"
    required_caps = Cap.STAFF_GRANT

    @cached_property
    def grantable(self) -> dict[str, Role]:
        """The roles the caller may grant and revoke, by key."""
        return {r.key: r for r in grantable_roles(self.request.user, self.tournament)}

    def get_context_data(self, **kwargs):
        from rescue.models import DocumentReviewer

        ctx = super().get_context_data(**kwargs)
        tournament = self.tournament
        is_host = Cap.TOURNAMENT_HOSTS_MANAGE in self.staff.caps()

        grant_rows = []
        grants = StaffGrant.objects.filter(tournament=tournament).select_related(
            "user", "granted_by"
        )
        for grant in grants.order_by("role", "user__email"):
            role = ROLES.get(grant.role)
            if role is None:
                continue
            grant_rows.append(
                {
                    "kind": "grant",
                    "pk": grant.pk,
                    "user": grant.user,
                    "role": role,
                    "league": None,
                    "granted_by": grant.granted_by,
                    "can_revoke": grant.role in self.grantable,
                }
            )
        # Older per-league reviewer rows added by hand (no grant behind them); rows
        # mirrored from a reviewer grant are covered by that grant's own row.
        for reviewer in (
            DocumentReviewer.objects.filter(league__tournament=tournament, via_grant=False)
            .select_related("user", "league")
            .order_by("league__order", "user__email")
        ):
            grant_rows.append(
                {
                    "kind": "reviewer",
                    "pk": reviewer.pk,
                    "user": reviewer.user,
                    "role": ROLES[REVIEWER_ROLES[reviewer.league.league_type]],
                    "league": reviewer.league,
                    "granted_by": None,
                    "can_revoke": Cap.DOCS_CONFIGURE in self.staff.caps(reviewer.league),
                }
            )
        grant_rows.sort(key=lambda r: (r["role"].sport, not r["role"].committee, r["role"].label))

        memberships = (
            TournamentMembership.objects.filter(tournament=tournament)
            .select_related("user")
            .order_by("user__email")
        )
        inherited = RegionAdmin.objects.filter(region=tournament.region).select_related("user")

        option_groups = []
        if is_host:
            option_groups.append(("Tournament", [(HOST_OPTION, "Organizer — whole tournament")]))
        for sport in SPORTS_ORDERED:
            roles = [r for r in self.grantable.values() if r.sport == sport]
            if roles:
                option_groups.append(
                    (sport.value.title(), [(r.key, r.display_label) for r in roles])
                )

        role_groups = [
            {"sport": sport.value.title(), "roles": [r for r in ROLES.values() if r.sport == sport]}
            for sport in SPORTS_ORDERED
        ]
        # One table: a row per person, a column per role (the old list is this table).
        people_rows = []
        held: dict[int, dict] = {}
        for grant in grants.order_by("user__email"):
            if grant.role in ROLES:
                entry = held.setdefault(
                    grant.user_id, {"user": grant.user, "roles": set(), "by": {}}
                )
                entry["roles"].add(grant.role)
                entry["by"][grant.role] = grant.granted_by
        role_columns = [role for group in role_groups for role in group["roles"]]
        for entry in held.values():
            entry["cells"] = [
                {
                    "role": role,
                    "checked": role.key in entry["roles"],
                    "disabled": role.key not in self.grantable,
                    "granted_by": entry["by"].get(role.key),
                }
                for role in role_columns
            ]
            entry["sports"] = sorted({ROLES[k].sport.value for k in entry["roles"]})
            people_rows.append(entry)
        defaults = set(default_role_keys_for(tournament, self.request.user))
        # Only the roles the caller may give get a box; the others stay blank, so the columns
        # still line up with the table above.
        invite_cells = [
            {
                "role": role,
                "offered": role.key in self.grantable,
                "checked": role.key in self.grantable and role.key in defaults,
            }
            for role in role_columns
        ]
        known_accounts = _known_accounts(tournament)
        ctx.update(
            {
                "known_accounts": known_accounts,
                "known_emails": {account.email for account in known_accounts},
                "is_host": is_host,
                "memberships": memberships,
                "inherited_admins": inherited,
                "grant_rows": grant_rows,
                "option_groups": option_groups,
                "default_keys": set(default_role_keys_for(tournament, self.request.user)),
                "filter_roles": sorted({row["role"].label for row in grant_rows}),
                "capability_rows": [
                    {
                        "label": CAP_LABELS[cap],
                        "cells": [
                            cap in role.caps for group in role_groups for role in group["roles"]
                        ],
                    }
                    for cap in Cap
                ],
                "email": kwargs.get("email", ""),
                "join_panel": self._join_panel()
                if Cap.TOURNAMENT_SETTINGS in self.staff.caps()
                else None,
                "volunteer_requests": self._waiting_requests(),
                "people_rows": people_rows,
                "invite_cells": invite_cells,
                "reviewer_rows": [r for r in grant_rows if r["kind"] == "reviewer"],
                "sport_pick": [(sport.value, sport.value.title()) for sport in SPORTS_ORDERED],
                "role_pick": [
                    (PickGroup(group["sport"]), [(r.key, r.label) for r in group["roles"]])
                    for group in role_groups
                ],
                "role_groups": role_groups,
            }
        )
        return ctx

    def _join_panel(self) -> dict:
        """How people join (hosts only): the join links, the volunteer request link
        and who approves. The wizard's "Participants" step is this page."""
        tournament = self.tournament
        # First visit: one link per discipline (P-V1). Idempotent by label.
        if not tournament.is_archived:
            ensure_default_join_links(tournament, self.request.user)
        links = join_links(self.request, tournament, only_active=False)
        allowed = assignable_keys(self.request.user, tournament)
        for entry in links:
            entry["ticks"] = link_role_ticks(
                tournament, self.request.user, entry["link"], allowed=allowed
            )
        raw_links = list(tournament.join_links.all())
        summary = join_summary(tournament, raw_links)
        dismissed = (
            bool(summary["warning"])
            and TodoDismissal.objects.filter(
                tournament=tournament, key=summary["dismissed_key"]
            ).exists()
        )
        model = {
            "sentences": SENTENCES,
            "is_public": tournament.is_public,
            "is_archived": tournament.is_archived,
            "links": [
                {
                    "label": lk.label,
                    "live": lk.active and not lk.is_revoked,
                    "at_once": lk.approves_at_once,
                    "has_roles": bool(lk.role_keys),
                    "roles": _role_names(lk),
                }
                for lk in raw_links
            ],
        }
        return {
            "summary": summary,
            "summary_dismissed": dismissed,
            "join_model": model,
            "join_links": links,
            "volunteer_link": volunteer_link(self.request, tournament),
            "tournament": tournament,
            "pending_requests": tournament.volunteer_requests.filter(status="pending").count(),
        }

    def _waiting_requests(self):
        """People who applied and wait for a decision (VA-02): decided here, with a count in the
        sidebar. Roles they would get are ticked from the join link they came by."""
        already_referee = Exists(self.tournament.referees.filter(user=OuterRef("user")))
        return add_role_ticks(
            self.request.user,
            self.tournament,
            self.staff,
            self.tournament.volunteer_requests.filter(status=VolunteerRequest.Status.PENDING)
            .annotate(already_referee=already_referee)
            .select_related("user", "join_link")
            .prefetch_related("leagues", "can_leagues")
            .order_by("created_at", "id"),
        )

    # -- writes ---------------------------------------------------------

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "grant":
            return self._grant(request)
        if action == "revoke":
            return self._revoke(request)
        if action == "set_roles":
            return self._set_roles(request)
        return redirect(self.url("tournament:staff_roles"))

    def _grant(self, request):
        tournament = self.tournament
        # A typed email wins over the account list (both are sent when JavaScript is off).
        account = request.POST.get("account", "")
        if account == "other":
            account = ""
        email = (request.POST.get("email") or account).strip().lower()
        # The role checkboxes; the older single "assignment" select still works.
        choices = request.POST.getlist("roles") or [request.POST.get("assignment", "")]
        make_host = HOST_OPTION in choices
        role_keys = sorted({c for c in choices if c != HOST_OPTION})

        # Authorise and validate everything before an account is created for the email.
        if make_host and Cap.TOURNAMENT_HOSTS_MANAGE not in self.staff.caps():
            raise PermissionDenied("Only organizers can add organizers.")
        if (not make_host and not role_keys) or any(k not in ROLES for k in role_keys):
            messages.error(request, "Pick a role.")
            return self.render_to_response(self.get_context_data(email=email), status=400)
        if any(k not in self.grantable for k in role_keys):
            raise PermissionDenied("You cannot grant this role.")

        with transaction.atomic():
            person = _get_or_create_user(email) if email else None
            if person is None:
                messages.error(request, "Enter a valid email address.")
                return self.render_to_response(self.get_context_data(email=email), status=400)
            # Inactive accounts hold no rights (core.scopes); a grant would only wake on reactivation.
            if not person.is_active:
                messages.error(request, f"{person.email} is deactivated. Pick an active account.")
                return self.render_to_response(self.get_context_data(email=email), status=400)
            labels = []
            if make_host:
                _, created = TournamentMembership.objects.update_or_create(
                    user=person,
                    tournament=tournament,
                    defaults={"role": TournamentMembership.Role.HOST},
                )
                if created:
                    labels.append("an organizer")
            for key in role_keys:
                _, created = add_grant(tournament, person, key, request.user)
                if created:
                    labels.append(ROLES[key].label)
        if make_host:
            messages.success(request, f"{person.email} is now an organizer.")
        if labels:
            # Newly granted roles only: with Host new and every other role already held, the
            # list is empty and only "is now a host" is said.
            roles = [ROLES[k].label for k in role_keys if ROLES[k].label in labels]
            if roles:
                messages.success(request, f"{person.email} is now {_join(roles)}.")
            notify_grant(request, person, tournament, labels)
        elif not make_host:
            names = _join([ROLES[k].label for k in role_keys])
            messages.info(request, f"{person.email} already is {names}.")
        return redirect(self.url("tournament:staff_roles"))

    def _revoke(self, request):
        from rescue.models import DocumentReviewer

        tournament = self.tournament
        kind = request.POST.get("kind")
        pk = request.POST.get("pk", "")
        if kind not in ("grant", "reviewer", "membership"):
            return HttpResponseBadRequest("Unknown kind of permission.")
        if not pk.isdigit():
            raise Http404
        if kind == "grant":
            grant = get_object_or_404(StaffGrant, pk=pk, tournament=tournament)
            if grant.role not in self.grantable:
                raise PermissionDenied("You cannot revoke this role.")
            remove_grant(tournament, grant)
        elif kind == "reviewer":
            reviewer = get_object_or_404(
                DocumentReviewer, pk=pk, league__tournament=tournament, via_grant=False
            )
            if Cap.DOCS_CONFIGURE not in self.staff.caps(reviewer.league):
                raise PermissionDenied("You cannot revoke this role.")
            reviewer.delete()
        else:
            membership = get_object_or_404(TournamentMembership, pk=pk, tournament=tournament)
            if Cap.TOURNAMENT_HOSTS_MANAGE not in self.staff.caps():
                raise PermissionDenied("Only organizers can remove organizers.")
            if membership.user_id == request.user.pk:
                messages.error(request, "You cannot remove your own organizer permissions.")
                return redirect(self.url("tournament:staff_roles"))
            membership.delete()
        messages.success(request, "Permissions removed.")
        return redirect(self.url("tournament:staff_roles"))

    def _set_roles(self, request):
        """Advanced view: replace one person's staff roles with the checked set.

        The table autosaves (``static/js/staff_roles.js``): every change posts the row and
        wants JSON back. Without JS the row's Save button posts and gets a redirect.
        """
        tournament = self.tournament
        user_id = request.POST.get("user", "")
        held = {}
        if user_id.isdigit():
            held = {
                g.role: g
                for g in StaffGrant.objects.filter(
                    tournament=tournament, user_id=user_id
                ).select_related("user")
                if g.role in ROLES
            }
        if not held:
            return self._roles_saved(
                request, "This person holds no role here any more. Reload the page.", status=404
            )
        person = next(iter(held.values())).user
        wanted = {key for key in request.POST.getlist("roles") if key in ROLES}
        added = wanted - held.keys()
        removed = held.keys() - wanted
        if any(key not in self.grantable for key in added | removed):
            return self._roles_saved(request, "You cannot change one of these roles.", status=403)
        # Same rule as _grant; removing a deactivated person's roles stays allowed.
        if added and not person.is_active:
            return self._roles_saved(
                request, f"{person.email} is deactivated. Roles can only be removed.", status=400
            )

        newly_granted = []
        with transaction.atomic():
            for key in sorted(added):
                _, created = add_grant(tournament, person, key, request.user)
                if created:
                    newly_granted.append(key)
            for key in sorted(removed):
                remove_grant(tournament, held[key])
        if newly_granted:
            notify_grant(request, person, tournament, [ROLES[k].label for k in newly_granted])
        if not wanted:
            message = f"{person.email} holds no roles here any more."
        elif added or removed:
            message = f"Roles updated for {person.email}."
        else:
            message = ""
        return self._roles_saved(request, message, gone=not wanted)

    def _roles_saved(self, request, message: str, *, status: int = 200, gone: bool = False):
        """Answer a ``set_roles`` POST: JSON for the autosave, else the no-JS redirect.

        ``gone``: the person lost their last role, so the table drops their row.
        """
        if request.headers.get("X-Requested-With") == "fetch":
            return JsonResponse(
                {"ok": status == 200, "message": message, "gone": gone}, status=status
            )
        if status == 404:
            raise Http404
        if status == 403:
            raise PermissionDenied(message)
        if status != 200:
            messages.error(request, message)
        elif message:
            messages.success(request, message)
        return redirect(self.url("tournament:staff_roles"))


class JoinSettingsView(CapabilityRequiredMixin, View):
    """POST of the "How people join" panel on Users & roles: who sees the referee join link,
    whether volunteer requests are taken, and whether volunteers may decide them. The four
    boxes are always sent together (``panel=join``), so an unticked box means off."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    FIELDS = (
        "accept_volunteer_requests",
        "volunteers_may_decide_requests",
        "referees_may_decide_requests",
        "show_join_link_to_members",
    )

    def post(self, request, *args, **kwargs):
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                for name in self.FIELDS:
                    setattr(tournament, name, name in request.POST)
                tournament.save(update_fields=[*self.FIELDS, "updated_at"])
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        messages.success(request, "Saved how people join.")
        return redirect(safe_next_url(request) or self.url("tournament:staff_roles"))


class JoinWarningDoneView(CapabilityRequiredMixin, View):
    """POST: mark the "volunteers cannot pass the link on" warning as done, like a to-do.

    The key names the exact state (switches and links), so the warning comes back when any of
    them changes.
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        summary = join_summary(tournament, list(tournament.join_links.all()))
        if request.POST.get("key") != summary["dismissed_key"] or not summary["warning"]:
            messages.info(request, "That warning has changed. Check it again.")
        else:
            TodoDismissal.objects.get_or_create(
                tournament=tournament,
                key=summary["dismissed_key"],
                defaults={"dismissed_by": request.user},
            )
            messages.success(
                request, "Marked as done. It comes back if the switches or links change."
            )
        return redirect(safe_next_url(request) or self.url("tournament:staff_roles"))
