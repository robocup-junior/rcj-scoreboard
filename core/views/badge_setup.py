"""Badge setup: the badge and paper size, the badge kinds and the other badges (hosts).

The print itself is on Teams and People (``core.views.badges``); this page sets what it starts
from and what each kind looks like. A built-in kind can be renamed and restyled, not deleted; a
kind an other badge uses can't be deleted either.
"""

from django.contrib import messages
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, View
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.badges import kinds as badge_kinds
from core.badges.pdf import Sheet, render
from core.forms.badges import BadgeKindForm, BadgeLayoutForm, CustomBadgeForm
from core.mixins import CapabilityRequiredMixin
from core.models import BadgeKind, CustomBadge
from core.roles import Cap
from core.views.badges import Badge, layout_of
from core.web.crud import ConfirmDeleteView, FormPageMixin


class _SetupMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_success_url(self):
        return self.url("tournament:badge_setup")

    def get_object(self, queryset=None):
        return get_object_or_404(self.model, pk=self.kwargs["pk"], tournament=self.tournament)


class BadgeSetupView(_SetupMixin, TournamentLockedPostMixin, TemplateView):
    """The size form, the kinds and the other badges. Its POST saves the size."""

    template_name = "badges/setup.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        kinds = badge_kinds.kinds_of(self.tournament)
        names = {kind.key: kind.name for kind in kinds}
        counts = {}
        for key in self.tournament.custom_badges.values_list("kind", flat=True):
            counts[key] = counts.get(key, 0) + 1
        ctx.update(
            form=kwargs.get("form") or BadgeLayoutForm(instance=layout_of(self.tournament)),
            kinds=[(kind, counts.get(kind.key, 0)) for kind in kinds],
            others=[
                (badge, names.get(badge.kind, badge.kind))
                for badge in self.tournament.custom_badges.all()
            ],
            can_edit=not self.tournament.is_archived,
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        form = BadgeLayoutForm(request.POST, instance=layout_of(self.tournament))
        if not form.is_valid():
            return self.render_to_response(
                self.get_context_data(form=form), status=form.invalid_status
            )
        form.save()
        messages.success(request, "Saved the badge size.")
        return redirect(self.get_success_url())


class BadgeSampleView(_SetupMixin, View):
    """A PDF with one sample badge of each kind, at the saved size."""

    def get(self, request, *args, **kwargs):
        kinds = badge_kinds.kinds_of(self.tournament)
        badges = [Badge("Alex Example", "", "Sample badge", kind.key, kind.key) for kind in kinds]
        try:
            pdf = render(
                badges,
                {kind.key: kind for kind in kinds},
                Sheet.of(layout_of(self.tournament)),
                self.tournament.name,
            )
        except ValueError as exc:  # a kind's artwork file is missing (core.artwork_files.read)
            return HttpResponseBadRequest(str(exc), content_type="text/plain")
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = 'inline; filename="badge-kinds.pdf"'
        return response


class _FormMixin(FormPageMixin, TournamentLockedPostMixin, _SetupMixin):
    noun = ""

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_form_title(self):
        return f"Edit {self.noun}: {self.object}" if self.object else f"New {self.noun}"

    def form_valid(self, form):
        # A write: a tournament without stored kinds gets the seed before a kind is added or used.
        badge_kinds.ensure(self.tournament)
        response = super().form_valid(form)
        messages.success(self.request, f"Saved {self.object}.")
        return response


class BadgeKindCreateView(_FormMixin, CreateView):
    model = BadgeKind
    form_class = BadgeKindForm
    noun = "badge kind"
    submit_label = "Create"


class BadgeKindUpdateView(_FormMixin, UpdateView):
    model = BadgeKind
    form_class = BadgeKindForm
    noun = "badge kind"


class CustomBadgeCreateView(_FormMixin, CreateView):
    model = CustomBadge
    form_class = CustomBadgeForm
    noun = "other badge"
    submit_label = "Create"


class CustomBadgeUpdateView(_FormMixin, UpdateView):
    model = CustomBadge
    form_class = CustomBadgeForm
    noun = "other badge"


class BadgeKindDeleteView(_SetupMixin, ConfirmDeleteView):
    model = BadgeKind

    def get_confirm_heading(self):
        return f"Delete the badge kind {self.object}?"

    def check_deletable(self):
        if self.object.built_in:
            return f"{self.object} is built in: rename or restyle it instead."
        used = badge_kinds.in_use(self.object)
        if used:
            return (
                f"{used} other badge{'s' if used != 1 else ''} still use{'s' if used == 1 else ''} "
                f"{self.object}. Give them another kind first."
            )
        return None


class CustomBadgeDeleteView(_SetupMixin, ConfirmDeleteView):
    model = CustomBadge

    def get_confirm_heading(self):
        return f"Delete the badge for {self.object}?"
