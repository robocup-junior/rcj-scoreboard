"""The People area's Join links page (organizers).

Who holds which role is the Everyone page (``core.views.people``); what each role may do is the
Roles page; the applications are the Volunteer applications page (``core.views.applications``).
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.archive import TournamentArchived, lock_tournament
from core.forms.join import JoinLinkForm, JoinSettingsForm
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import JoinLink, TodoDismissal
from core.people.applications import SENTENCES, WAITING, _role_names, join_summary, link_sports
from core.people.join_links import ensure_default_join_links
from core.people.slot_manager import NoJoinLinksMixin
from core.roles import Cap
from core.views.join import join_link_context, join_links, link_role_groups
from core.views.volunteer_form import volunteer_link
from core.web.nav import safe_next_url


class JoinLinksView(CapabilityRequiredMixin, NoJoinLinksMixin, TemplateView):
    """How people join (organizers): General (the volunteer form switch and link), the join
    links as a list (each row opens :class:`JoinLinkEditView`) and who approves. The wizard's
    People step is this page. The sidebar's Join links item has the same gate
    (``core.web.context_processors.people_links``). When the tournament's people come from the slot
    manager it only shows a notice pointing there (:class:`core.people.slot_manager.NoJoinLinksMixin`)."""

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
        links = join_links(self.request, tournament)
        raw_links = list(tournament.join_links.prefetch_related("roles__league"))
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
            # Switches set on Volunteer applications, Settings, not on this page.
            "saved": {
                "volunteers_may_decide_requests": tournament.volunteers_may_decide_requests,
            },
            "links": [
                {
                    "label": lk.label,
                    "live": lk.active and not lk.is_revoked,
                    "at_once": lk.approves_at_once,
                    "has_roles": bool(lk.roles.all()),
                    "sports": len(link_sports(lk)),
                    "roles": _role_names(lk),
                }
                for lk in raw_links
            ],
        }
        return {
            "application_switch": JoinSettingsForm(
                instance=tournament, fields=["accept_volunteer_requests"]
            ),
            "visibility_switch": JoinSettingsForm(
                instance=tournament, fields=["show_join_link_to_members"]
            ),
            "summary": summary,
            "summary_dismissed": dismissed,
            "join_model": model,
            "join_links": links,
            "volunteer_link": volunteer_link(self.request, tournament),
            "tournament": tournament,
            "pending_requests": tournament.people.filter(status__in=WAITING).count(),
        }


class JoinLinkEditView(CapabilityRequiredMixin, NoJoinLinksMixin, TemplateView):
    """One join link's page (organizers): label, roles, auto-approve and on/off, with the QR
    code and the link to copy; Turn off / Turn on, New code and Delete. Without ``pk`` it is
    the empty form for a new link. The form posts to ``core.views.join.JoinLinkActionView``."""

    template_name = "people/join_link_edit.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tournament, user = self.tournament, self.request.user
        link = None
        if "pk" in self.kwargs:
            link = get_object_or_404(
                tournament.join_links.prefetch_related("roles"), pk=self.kwargs["pk"]
            )
            ctx["entry"] = join_link_context(self.request, link)
        ctx["link"] = link
        ctx["role_groups"] = link_role_groups(tournament, user, link)
        ctx["link_form"] = JoinLinkForm(
            instance=link or JoinLink(tournament=tournament), role_groups=ctx["role_groups"]
        )
        return ctx


class JoinSettingsView(CapabilityRequiredMixin, View):
    """POST of the switches on Join links and Volunteer applications, Settings: who sees the
    join links, whether volunteer requests are taken, and who may decide them. A form names the
    boxes it shows in ``fields``; without it all three were sent. Every shown box is sent, so an
    unticked one means off. A form posts the ``token`` of the boxes it showed
    (``JoinSettingsForm``): one opened before someone else changed those boxes saves nothing, as
    its unticked boxes would turn off what they turned on, and gets the conflict page."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        shown = request.POST.getlist("fields")
        names = [name for name in JoinSettingsForm.Meta.fields if not shown or name in shown]
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                form = JoinSettingsForm(request.POST, instance=tournament, fields=names)
                if form.stale:
                    return render(
                        request,
                        "crud/conflict.html",
                        {
                            "form": form,
                            "latest_url": safe_next_url(request)
                            or self.url("tournament:join_links"),
                        },
                        status=409,
                    )
                for name in names:
                    setattr(tournament, name, name in request.POST)
                tournament.save(update_fields=[*names, "updated_at"])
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
        summary = join_summary(
            tournament, list(tournament.join_links.prefetch_related("roles__league"))
        )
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
