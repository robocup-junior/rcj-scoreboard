"""The People area's Join links page (organizers) and, until the Volunteer applications page
replaces it, the list of people waiting for approval.

Who holds which role is the Everyone page (``core.views.people``); what each role may do is the
Roles page.
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from core.archive import TournamentArchived, lock_tournament
from core.default_roles import assignable_keys
from core.join_links import ensure_default_join_links
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import TodoDismissal
from core.models_people import Person, share_leagues
from core.nav import safe_next_url
from core.people import role_names
from core.roles import Cap
from core.views.join import join_links, link_role_ticks
from core.views.volunteer_request import volunteer_link
from core.volunteer_requests import SENTENCES, _role_names, add_role_ticks, join_summary


class JoinLinksView(CapabilityRequiredMixin, TemplateView):
    """How people join (organizers): the join links, the volunteer request link and who
    approves. The wizard's People step is this page. The sidebar's Join links item has the
    same gate (``core.context_processors.people_links``)."""

    template_name = "people/join_links.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["join_panel"] = self._join_panel()
        return ctx

    def _join_panel(self) -> dict:
        tournament = self.tournament
        # First visit: one link per discipline (P-V1). Idempotent by label.
        if not tournament.is_archived:
            ensure_default_join_links(tournament, self.request.user)
        links = join_links(self.request, tournament, only_active=False)
        allowed = assignable_keys(self.request.user, tournament)
        names = role_names(tournament)
        for entry in links:
            entry["ticks"] = link_role_ticks(
                tournament, self.request.user, entry["link"], allowed=allowed, names=names
            )
        raw_links = list(tournament.join_links.prefetch_related("roles"))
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
                    "has_roles": bool(lk.roles.all()),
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
            "pending_requests": tournament.people.filter(status=Person.Status.APPLIED).count(),
        }


class ApplicationsView(CapabilityRequiredMixin, TemplateView):
    """People who applied and wait for a decision (VA-02), with a count in the sidebar. The
    roles they would get are ticked from the join link they came by. The Volunteer applications
    page and its three tabs replace this list."""

    template_name = "staff/applications.html"
    required_caps = Cap.STAFF_GRANT

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["volunteer_requests"] = add_role_ticks(
            self.request.user,
            self.tournament,
            self.staff,
            share_leagues(
                self.tournament.people.filter(status=Person.Status.APPLIED)
                .select_related("user", "join_link")
                .prefetch_related("join_link__roles")
                .order_by("applied_at", "id"),
                self.tournament,
            ),
        )
        return ctx


class JoinSettingsView(CapabilityRequiredMixin, View):
    """POST of the "How people join" panel on Join links: who sees the referee join link,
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
        return redirect(safe_next_url(request) or self.url("tournament:join_links"))


class JoinWarningDoneView(CapabilityRequiredMixin, View):
    """POST: mark the "volunteers cannot pass the link on" warning as done, like a to-do.

    The key names the exact state (switches and links), so the warning comes back when any of
    them changes.
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        summary = join_summary(tournament, list(tournament.join_links.prefetch_related("roles")))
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
        return redirect(safe_next_url(request) or self.url("tournament:join_links"))
