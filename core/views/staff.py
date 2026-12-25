"""The People area's Join links page (organizers).

Who holds which role is the Everyone page (``core.views.people``); what each role may do is the
Roles page; the applications are the Volunteer applications page (``core.views.applications``).
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.archive import lock_tournament
from core.forms.join import JoinLinkForm, JoinSettingsForm
from core.mixins import CapabilityRequiredMixin
from core.models import TodoDismissal
from core.people.applications import WAITING
from core.people.join_links import ensure_default_join_links, join_summary
from core.people.slot_manager import NoJoinLinksMixin
from core.roles import Cap
from core.views.join import join_link_context, join_links
from core.views.volunteer_form import volunteer_link
from core.web.nav import safe_next_url


class JoinLinksView(CapabilityRequiredMixin, NoJoinLinksMixin, TemplateView):
    """How people join (organizers): General (the volunteer form switch and link), the join
    links as a list (each row opens :class:`JoinLinkEditView`) and who approves. The wizard's
    People step is this page. The sidebar's Join links item has the same gate
    (``core.web.shell``). When the tournament's people come from the slot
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
        # What the box says for each state of the page's two switches, before they are saved.
        states = {
            f"{accept:d}{show:d}": join_summary(
                tournament,
                raw_links,
                accept_volunteer_requests=accept,
                show_join_link_to_members=show,
            )
            for accept in (False, True)
            for show in (False, True)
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
            "states": states,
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
        tournament, link = self.tournament, None
        if "pk" in self.kwargs:
            link = get_object_or_404(
                tournament.join_links.prefetch_related("roles"), pk=self.kwargs["pk"]
            )
            ctx["entry"] = join_link_context(self.request, link)
        ctx["link"] = link
        form = JoinLinkForm(instance=link, tournament=tournament, actor=self.request.user)
        ctx["link_form"], ctx["role_groups"] = form, form.role_groups
        return ctx


class JoinSettingsView(CapabilityRequiredMixin, View):
    """POST of the switches on Join links and Volunteer applications, Settings: who sees the
    join links, whether volunteer requests are taken, and who may decide them. A form names the
    boxes it shows in ``fields``; without it all three were sent. It posts the ``token`` of those
    boxes (``JoinSettingsForm``): one opened before someone else changed them saves nothing, as
    its unticked boxes would turn off what they turned on, and gets the conflict page."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        shown = request.POST.getlist("fields") or JoinSettingsForm.Meta.fields
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            form = JoinSettingsForm(request.POST, instance=tournament, fields=shown)
            if not form.is_valid():  # only a conflict refuses switches
                return render(
                    request,
                    "crud/conflict.html",
                    {
                        "form": form,
                        "latest_url": safe_next_url(request) or self.url("tournament:join_links"),
                    },
                    status=409,
                )
            form.save()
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
