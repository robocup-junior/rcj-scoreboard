"""Field + FieldAvailability views. Reads are public-or-member; mutations are host-only.

A league's fields are the ones it may use (``Field.usable_by``, shared with the
scheduler): those listing it, plus the shared ones that list no league. The
tournament filter keeps a corrupt cross-tournament M2M row from leaking a
foreign field.
"""

from functools import cached_property

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.field import FieldAvailabilityForm, FieldForm
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import Field
from core.nav import NextUrlMixin, safe_next_url
from core.roles import Cap

SHARED_FIELD_WARNING = "This field is shared by every league in this tournament."


class _FieldScopedMixin(LeagueScopedMixin):
    def league_fields(self):
        return Field.usable_by(self.league)

    @cached_property
    def field(self) -> Field:
        return get_object_or_404(self.league_fields(), pk=self.kwargs["pk"])

    def field_detail_url(self) -> str:
        return self.url("tournament:field_detail", pk=self.field.pk)


class FieldListView(NextUrlMixin, PublicOrMemberMixin, _FieldScopedMixin, ListView):
    template_name = "field/list.html"
    context_object_name = "fields"

    def get_queryset(self):
        return (
            self.league_fields()
            .annotate(availability_count=Count("availability"))
            .prefetch_related("leagues")
            # Meta.ordering is dropped from GROUP BY queries.
            .order_by("name", "id")
        )


class FieldDetailView(NextUrlMixin, PublicOrMemberMixin, _FieldScopedMixin, TemplateView):
    template_name = "field/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["field"] = self.field
        ctx["availability"] = self.field.availability.order_by("date", "starts_at")
        return ctx


class _FieldFormMixin(UniqueRaceMixin, FormPageMixin, NextUrlMixin, CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
    form_class = FieldForm
    integrity_error_message = (
        "A field with this name already exists in this tournament. Try a different name."
    )

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "league": self.league}

    def get_cancel_url(self):
        return self.with_next(self.url("tournament:field_list"))


# Create, edit and delete re-check the archive on the locked tournament row (#213).
class FieldCreateView(TournamentLockedPostMixin, _FieldFormMixin, _FieldScopedMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New field in {self.league.abbrev}"

    def get_success_url(self):
        # Mid round-trip, the new field still needs a window: go to its detail page.
        if self.get_next_url():
            return self.with_next(self.url("tournament:field_detail", pk=self.object.pk))
        return self.url("tournament:field_list")


class FieldUpdateView(TournamentLockedPostMixin, _FieldFormMixin, _FieldScopedMixin, UpdateView):
    def get_object(self, queryset=None):
        return self.field

    def get_form_title(self):
        return f"Edit field: {self.object.name}"

    def get_success_url(self):
        return self.with_next(self.field_detail_url())


class FieldDeleteView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, _FieldScopedMixin, ConfirmDeleteView
):
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE

    def get_object(self, queryset=None):
        return self.field

    def get_success_url(self):
        return self.url("tournament:field_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        field = self.object
        parts = []
        if not field.leagues.exists():
            parts.append(f"{SHARED_FIELD_WARNING} Deleting it removes it for all of them.")
        windows = field.availability.count()
        if windows:
            parts.append(
                f"This field has {windows} availability window(s); "
                "they will be removed along with the field."
            )
        else:
            parts.append("This field has no availability windows.")
        matches = field.matches.count()
        if matches:
            parts.append(f"{matches} match(es) on this field will lose their field.")
        else:
            parts.append("No matches are scheduled on this field.")
        ctx.update(
            confirm_heading=f"Delete field: {self.object.name}",
            confirm_warning=" ".join(parts),
            submit_label="Delete field",
        )
        return ctx


# Window create, edit and delete re-check the archive on the locked tournament row (#213).
class _AvailabilityMixin(TournamentLockedPostMixin, CapabilityRequiredMixin, _FieldScopedMixin):
    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.field.availability.all()

    def get_success_url(self):
        return self.field_detail_url()

    def get_context_data(self, **kwargs):
        return super().get_context_data(field=self.field, **kwargs)


class _AvailabilityFormMixin(FormPageMixin, _AvailabilityMixin):
    form_class = FieldAvailabilityForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "field": self.field}

    def get_cancel_url(self):
        return self.field_detail_url()

    def form_valid(self, form):
        response = super().form_valid(form)
        for warning in form.warnings:
            messages.warning(self.request, warning)
        return response


class AvailabilityCreateView(NextUrlMixin, _AvailabilityFormMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New window for {self.field.name}"

    def get_cancel_url(self):
        return self.with_next(self.field_detail_url())

    def get_success_url(self):
        # Adding a window completes the round-trip: consume ``next``.
        return safe_next_url(self.request) or self.field_detail_url()


class AvailabilityUpdateView(_AvailabilityFormMixin, UpdateView):
    def get_form_title(self):
        return f"Edit window on {self.object.date}"


class AvailabilityDeleteView(_AvailabilityMixin, ConfirmDeleteView):
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        window = self.object
        warning = "The field will lose this window of availability."
        if not self.field.leagues.exists():
            warning = f"{SHARED_FIELD_WARNING} Every league loses this window of availability."
        ctx.update(
            confirm_heading=(
                f"Delete availability window on {window.date:%Y-%m-%d} "
                f"({window.starts_at:%H:%M}-{window.ends_at:%H:%M})"
            ),
            confirm_warning=warning,
            submit_label="Delete window",
        )
        return ctx
