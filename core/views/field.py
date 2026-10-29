"""Field + FieldAvailability views. Reads are public-or-member; mutations are host-only.

A league's fields are the ones it may use (``Field.usable_by``, shared with the
scheduler): those listing it, plus the shared ones that list no league. The
tournament filter keeps a corrupt cross-tournament M2M row from leaking a
foreign field.
"""

from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.field import FieldAvailabilityForm, FieldForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    archived_response,
)
from core.models import Field, Tournament
from core.nav import NextUrlMixin, safe_next_url
from core.numbering import natural_name_key
from core.roles import Cap

SHARED_FIELD_WARNING = "This field is shared by every league in this tournament."


def shared_field_warning(field, consequence: str) -> str:
    """The delete-page warning for a field several leagues use, "" for a single-league one."""
    abbrevs = [lg.abbrev for lg in field.leagues.all()]
    if not abbrevs:
        return f"{SHARED_FIELD_WARNING} {consequence}"
    if len(abbrevs) > 1:
        return f"This field is shared by {', '.join(abbrevs)}. {consequence}"
    return ""


def _fields_pages(abbrevs: str) -> str:
    return f"the Fields {'pages' if ',' in abbrevs else 'page'} of {abbrevs}"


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
        fields = (
            self.league_fields()
            .annotate(availability_count=Count("availability"))
            .prefetch_related("leagues")
            .order_by("id")
        )
        # "Table 2" before "Table 10": the database can only sort the names as text.
        return sorted(fields, key=natural_name_key)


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
    template_name = "field/form.html"
    integrity_error_message = (
        "A field with this name already exists in this tournament. Try a different name."
    )

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament, "league": self.league}

    def get_cancel_url(self):
        return self.with_next(self.url("tournament:field_list"))

    def form_valid(self, form):
        response = super().form_valid(form)
        # A lost name race re-renders the form with an error: nothing was saved.
        if not form.errors and self.left_league:
            abbrevs = ", ".join(lg.abbrev for lg in form.chosen_leagues())
            messages.info(self.request, self.left_league_message(abbrevs))
        return response

    @cached_property
    def left_league(self) -> bool:
        """Whether the saved field is no longer one of this league's (so not on this page)."""
        return not self.league_fields().filter(pk=self.object.pk).exists()

    def left_league_message(self, abbrevs: str) -> str:
        raise NotImplementedError

    def left_league_url(self) -> str:
        # The field's pages under this league would 404 now: go back, or to the list.
        return safe_next_url(self.request) or self.url("tournament:field_list")


# Create, edit and delete re-check the archive on the locked tournament row (#213).
class FieldCreateView(TournamentLockedPostMixin, _FieldFormMixin, _FieldScopedMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New field in {self.league.abbrev}"

    def left_league_message(self, abbrevs):
        return (
            f"{self.object.name} was created for {abbrevs}, so it is not listed on "
            f"{self.league.abbrev}'s Fields page. Find it on {_fields_pages(abbrevs)}."
        )

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        # Mid round-trip, the new field still needs a window: go to its detail page.
        if self.get_next_url():
            return self.with_next(self.url("tournament:field_detail", pk=self.object.pk))
        return self.url("tournament:field_list")


class FieldUpdateView(TournamentLockedPostMixin, _FieldFormMixin, _FieldScopedMixin, UpdateView):
    def get_object(self, queryset=None):
        return self.field

    def get_form_title(self):
        return f"Edit field: {self.object.name}"

    def post(self, request, *args, **kwargs):
        # Schedule writers hold the tournament row while placing matches, so the
        # form's "no unplayed matches of a removed league" check and the save see
        # the same schedule.
        # The archive toggle takes the same lock, so re-check it on the locked row: an
        # archive that committed after dispatch's check must still refuse the edit.
        with transaction.atomic():
            locked = Tournament.objects.select_for_update().get(pk=self.tournament.pk)
            if locked.is_archived:
                return archived_response(request, locked)
            return super().post(request, *args, **kwargs)

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        return self.with_next(self.field_detail_url())

    def left_league_message(self, abbrevs):
        return (
            f"{self.object.name} no longer plays in {self.league.abbrev}, so it is not "
            f"listed here any more. Find it on {_fields_pages(abbrevs)}."
        )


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
        if warning := shared_field_warning(field, "Deleting it removes it for all of them."):
            parts.append(warning)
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
        if shared := shared_field_warning(
            self.field, "Every league loses this window of availability."
        ):
            warning = shared
        ctx.update(
            confirm_heading=(
                f"Delete availability window on {window.date:%Y-%m-%d} "
                f"({window.starts_at:%H:%M}-{window.ends_at:%H:%M})"
            ),
            confirm_warning=warning,
            submit_label="Delete window",
        )
        return ctx
