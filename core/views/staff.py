"""Users & roles: hosts and committee members hand out the hardcoded staff roles.

Hosts (and site/region admins) grant any role, including tournament host; a committee
member grants the non-committee roles of their own sport. The reviewer role is written to
``rescue.RescueDocumentReviewer`` because review assignments hang off that row.
"""

import logging
import smtplib

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin
from core.models import RegionAdmin, StaffGrant, TournamentMembership
from core.roles import CAP_LABELS, REVIEWER_ROLE, ROLES, Cap, Sport, roles_for_sport
from core.scopes import can_manage_members, can_revoke_role, grantable_roles
from core.views.auth import _get_or_create_user

HOST_OPTION = "host"

logger = logging.getLogger(__name__)


def _notify(request, person, tournament, label: str) -> None:
    """Tell a newly added person what they got and where to sign in.

    Login links only work in the browser that requested them, so this mail points at
    the sign-in page instead of carrying a link. A mail failure never undoes the grant.
    """
    sign_in = request.build_absolute_uri(reverse("accounts:login"))
    dashboard = request.build_absolute_uri(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    )
    try:
        send_mail(
            subject=f"You are now {label} at {tournament.name}",
            message=(
                f"{request.user.email} made you {label} at {tournament.name}.\n\n"
                f"Sign in with this email address at {sign_in}\n"
                f"then open {dashboard}\n"
            ),
            from_email=None,
            recipient_list=[person.email],
            fail_silently=False,
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        logger.warning("send_mail failed for role notification: %s", exc)


def _known_accounts(tournament) -> list:
    """Accounts that already work in this tournament or another of its region.

    Suggestions for the grant form; not every user on the site, so committee members
    don't get a directory of everyone's email.
    """
    from django.contrib.auth import get_user_model
    from django.db.models import Q

    from rescue.models import RescueDocumentReviewer
    from soccer.models import Referee

    in_scope = Q(tournament=tournament)
    reviewer_scope = Q(league__tournament=tournament)
    if tournament.region_id:
        in_scope |= Q(tournament__region_id=tournament.region_id)
        reviewer_scope |= Q(league__tournament__region_id=tournament.region_id)
    ids = (
        set(TournamentMembership.objects.filter(in_scope).values_list("user", flat=True))
        | set(StaffGrant.objects.filter(in_scope).values_list("user", flat=True))
        | set(RescueDocumentReviewer.objects.filter(reviewer_scope).values_list("user", flat=True))
        | set(Referee.objects.filter(in_scope, user__isnull=False).values_list("user", flat=True))
        | set(
            RegionAdmin.objects.filter(region_id=tournament.region_id).values_list(
                "user", flat=True
            )
        )
    )
    return list(
        get_user_model()
        .objects.filter(pk__in=ids, is_active=True)
        .order_by("email")
        .only("email", "first_name", "last_name")
    )


class StaffRolesView(CapabilityRequiredMixin, TemplateView):
    template_name = "staff/roles.html"
    required_caps = Cap.STAFF_GRANT

    # -- context --------------------------------------------------------

    def get_context_data(self, **kwargs):
        from rescue.models import RescueDocumentReviewer

        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        tournament = self.tournament
        grantable = grantable_roles(user, tournament)
        grantable_keys = {role.key for role in grantable}
        is_host = can_manage_members(user, tournament)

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
                    "can_revoke": grant.role in grantable_keys,
                }
            )
        # Per-league reviewer rows the host added on the league's Reviewers page; rows
        # mirrored from a reviewer grant are covered by that grant's own row.
        for reviewer in (
            RescueDocumentReviewer.objects.filter(league__tournament=tournament, via_grant=False)
            .select_related("user", "league")
            .order_by("league__order", "user__email")
        ):
            grant_rows.append(
                {
                    "kind": "reviewer",
                    "pk": reviewer.pk,
                    "user": reviewer.user,
                    "role": ROLES[REVIEWER_ROLE],
                    "league": reviewer.league,
                    "granted_by": None,
                    "can_revoke": Cap.RESCUE_DOCS_CONFIGURE in self.staff.caps(reviewer.league),
                }
            )
        grant_rows.sort(key=lambda r: (r["role"].sport, not r["role"].committee, r["role"].label))

        memberships = (
            TournamentMembership.objects.filter(tournament=tournament)
            .select_related("user")
            .order_by("user__email")
        )
        inherited = RegionAdmin.objects.filter(region_id=tournament.region_id).select_related(
            "user"
        )

        option_groups = []
        if is_host:
            option_groups.append(("Tournament", [(HOST_OPTION, "Host — whole tournament")]))
        for sport in Sport:
            roles = [r for r in grantable if r.sport == sport]
            if roles:
                option_groups.append((sport.value.title(), [(r.key, r.label) for r in roles]))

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
                "filter_roles": sorted({row["role"].label for row in grant_rows}),
                "catalogue": [
                    {
                        "sport": sport.value.title(),
                        "roles": [
                            {
                                "role": role,
                                "caps": [CAP_LABELS[c] for c in Cap if c in role.caps],
                            }
                            for role in roles_for_sport(sport)
                        ],
                    }
                    for sport in Sport
                ],
                "email": kwargs.get("email", ""),
            }
        )
        return ctx

    # -- writes ---------------------------------------------------------

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "grant":
            return self._grant(request)
        if action == "revoke":
            return self._revoke(request)
        return redirect(self.url("tournament:staff_roles"))

    def _grant(self, request):
        from rescue.documents import sync_reviewer_rows

        tournament = self.tournament
        # A typed email wins over the account list (both are sent when JavaScript is off).
        account = request.POST.get("account", "")
        if account == "other":
            account = ""
        email = (request.POST.get("email") or account).strip().lower()
        choice = request.POST.get("assignment", "")

        # Authorise and validate everything before an account is created for the email.
        role_key = None
        if choice == HOST_OPTION:
            if not can_manage_members(request.user, tournament):
                raise PermissionDenied("Only hosts can add hosts.")
        else:
            role_key = choice
            if role_key not in ROLES:
                messages.error(request, "Pick a role.")
                return self.render_to_response(self.get_context_data(email=email), status=400)
            if role_key not in {role.key for role in grantable_roles(request.user, tournament)}:
                raise PermissionDenied("You cannot grant this role.")

        with transaction.atomic():
            person = _get_or_create_user(email) if email else None
            if person is None:
                messages.error(request, "Enter a valid email address.")
                return self.render_to_response(self.get_context_data(email=email), status=400)
            if role_key is None:
                _, created = TournamentMembership.objects.update_or_create(
                    user=person,
                    tournament=tournament,
                    defaults={"role": TournamentMembership.Role.HOST},
                )
                label = "a host"
            else:
                _, created = StaffGrant.objects.get_or_create(
                    user=person,
                    tournament=tournament,
                    role=role_key,
                    defaults={"granted_by": request.user},
                )
                if role_key == REVIEWER_ROLE:
                    sync_reviewer_rows(tournament)
                label = ROLES[role_key].label
        if role_key is None:
            messages.success(request, f"{person.email} is now a host.")
            if created:
                _notify(request, person, tournament, label)
        elif created:
            messages.success(request, f"{person.email} is now {label}.")
            _notify(request, person, tournament, label)
        else:
            messages.info(request, f"{person.email} already is {label}.")
        return redirect(self.url("tournament:staff_roles"))

    def _revoke(self, request):
        from rescue.documents import sync_reviewer_rows
        from rescue.models import RescueDocumentReviewer

        tournament = self.tournament
        kind = request.POST.get("kind")
        pk = request.POST.get("pk", "")
        if kind not in ("grant", "reviewer", "membership"):
            return HttpResponseBadRequest("Unknown kind of access.")
        if not pk.isdigit():
            raise Http404
        if kind == "grant":
            grant = get_object_or_404(StaffGrant, pk=pk, tournament=tournament)
            if not can_revoke_role(request.user, tournament, grant.role):
                raise PermissionDenied("You cannot revoke this role.")
            with transaction.atomic():
                grant.delete()
                if grant.role == REVIEWER_ROLE:
                    sync_reviewer_rows(tournament, revoked=grant)
        elif kind == "reviewer":
            reviewer = get_object_or_404(
                RescueDocumentReviewer, pk=pk, league__tournament=tournament, via_grant=False
            )
            if Cap.RESCUE_DOCS_CONFIGURE not in self.staff.caps(reviewer.league):
                raise PermissionDenied("You cannot revoke this role.")
            reviewer.delete()
        else:
            membership = get_object_or_404(TournamentMembership, pk=pk, tournament=tournament)
            if not can_manage_members(request.user, tournament):
                raise PermissionDenied("Only hosts can remove hosts.")
            if membership.user_id == request.user.pk:
                messages.error(request, "You cannot remove your own host access.")
                return redirect(self.url("tournament:staff_roles"))
            membership.delete()
        messages.success(request, "Access removed.")
        return redirect(self.url("tournament:staff_roles"))
