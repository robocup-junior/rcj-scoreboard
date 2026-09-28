"""Stage create / edit / delete / reorder views (host-only)."""

from django.urls import reverse
from django.views import View
from django.views.generic.edit import CreateView, UpdateView

from core.crud import ConfirmDeleteView, FormPageMixin
from core.forms.tournament import StageForm
from core.mixins import HostRequiredMixin, LeagueScopedMixin, StageScopedMixin
from core.models import Stage
from core.views.ordering import AppendOrderMixin, ReorderMixin


class _StageOrderMixin:
    def order_parent(self):
        return self.league

    def order_siblings(self):
        return self.league.stages.all()


def _league_url(view) -> str:
    kwargs = {"slug": view.tournament.slug, "abbrev": view.league.abbrev}
    return reverse("tournament:league_detail", kwargs=kwargs)


class _StageFormMixin(FormPageMixin):
    form_class = StageForm
    template_name = "stage/form.html"

    def get_success_url(self):
        return _league_url(self)


class StageCreateView(
    HostRequiredMixin,
    LeagueScopedMixin,
    _StageOrderMixin,
    AppendOrderMixin,
    _StageFormMixin,
    CreateView,
):
    submit_label = "Create"

    def get_form_title(self):
        return f"New stage in {self.league.abbrev}"

    def form_valid(self, form):
        form.instance.league = self.league
        form.instance.league_app = "soccer"
        return super().form_valid(form)


class StageUpdateView(HostRequiredMixin, StageScopedMixin, _StageFormMixin, UpdateView):
    def get_object(self, queryset=None):
        return self.stage

    def get_form_title(self):
        return f"Edit stage: {self.object.name}"


class StageDeleteView(HostRequiredMixin, StageScopedMixin, ConfirmDeleteView):
    submit_label = "Delete stage"
    protected_message = (
        "This stage cannot be deleted because another stage's seed source points at it. "
        "Reassign or delete the dependent stage first."
    )

    def get_object(self, queryset=None):
        return self.stage

    def get_confirm_heading(self):
        return f"Delete stage: {self.object.name}"

    def get_confirm_warning(self):
        warning = (
            "Only draft stages with no entered teams can be deleted. If the stage has any "
            "entries or is already open/complete, the delete is refused to protect "
            "tournament history."
        )
        if hasattr(self.object, "soccer_config"):
            warning += " Deleting this stage also removes its soccer configuration."
        return warning

    def check_deletable(self):
        # Runs under the stage row lock, so an entry cannot be added between
        # this check and the cascade.
        stage = self.object
        if stage.status != Stage.Status.DRAFT:
            return (
                f"This stage is {stage.get_status_display().lower()}, not draft. Stages that "
                "have been opened or completed cannot be deleted; archive the tournament "
                "instead."
            )
        entry_count = stage.entries.count()
        if entry_count:
            return (
                f"This stage has {entry_count} entered team(s). "
                "Remove entries first before deleting the stage."
            )
        return None

    def get_success_url(self):
        return _league_url(self)


class StageReorderView(HostRequiredMixin, LeagueScopedMixin, _StageOrderMixin, ReorderMixin, View):
    pass
