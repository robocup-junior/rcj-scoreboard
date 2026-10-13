"""Field + FieldAvailability views. Reads are public-or-member; mutations are host-only.

Fields are reached through the URL league's M2M *and* filtered by tournament,
so universal (no-league) fields stay hidden and a corrupt cross-tournament
M2M row cannot leak a foreign field.
"""

import datetime
from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import ListView, TemplateView, View
from django.views.generic.edit import CreateView, UpdateView

from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.field import FieldAvailabilityForm, FieldForm
from core.mixins import HostRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import Field, Tournament
from core.nav import NextUrlMixin, safe_next_url
from soccer.models import FieldAvailability


class _FieldScopedMixin(LeagueScopedMixin):
    def league_fields(self):
        return self.league.fields.filter(tournament_id=self.tournament.pk)

    @cached_property
    def field(self) -> Field:
        return get_object_or_404(self.league_fields(), pk=self.kwargs["pk"])

    def field_detail_url(self) -> str:
        return self.url("tournament:field_detail", pk=self.field.pk)


class FieldListView(NextUrlMixin, PublicOrMemberMixin, _FieldScopedMixin, ListView):
    template_name = "field/list.html"
    context_object_name = "fields"

    def get_queryset(self):
        return self.league_fields().annotate(availability_count=Count("availability"))

    def get_context_data(self, **kwargs):
        return super().get_context_data(time_window=self.league.time_window(), **kwargs)


#: Fill availability refuses longer tournaments: a mistyped end date (a year or
#: a century out) would otherwise insert a window for every day of it.
MAX_FILL_DAYS = 31


class FieldFillAvailabilityView(HostRequiredMixin, _FieldScopedMixin, View):
    """POST: give each of this league's fields the league's daily window on every
    tournament day it has no window yet. Repeating it adds nothing new.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        list_url = self.url("tournament:field_list")
        window = self.league.time_window()
        if window is None:
            messages.error(request, "Set the daily hours on the tournament or this league first.")
            return redirect(list_url)
        with transaction.atomic():
            # The tournament row lock serialises double submits; reading the
            # dates under it also picks up an edit made since the page loaded.
            tournament = Tournament.objects.select_for_update().get(pk=self.tournament.pk)
            span = (tournament.end_date - tournament.start_date).days + 1
            if span > MAX_FILL_DAYS:
                messages.error(
                    request,
                    f"This tournament runs {span} days, and filling works for up to "
                    f"{MAX_FILL_DAYS}. Check its dates, or add the windows by hand.",
                )
                return redirect(list_url)
            days = [tournament.start_date + datetime.timedelta(days=n) for n in range(span)]
            fields = list(self.league_fields())
            taken = set(
                FieldAvailability.objects.filter(
                    field__in=fields, date__range=(tournament.start_date, tournament.end_date)
                ).values_list("field_id", "date")
            )
            new = [
                FieldAvailability(
                    field=field, date=day, starts_at=window.starts_at, ends_at=window.ends_at
                )
                for day in days
                for field in fields
                if (field.pk, day) not in taken
            ]
            FieldAvailability.objects.bulk_create(new)
        if not fields:
            messages.info(request, "This league has no fields yet.")
            return redirect(list_url)
        skipped = len(days) * len(fields) - len(new)
        text = f"Added {len(new)} availability window(s) of {window}."
        if skipped:
            text += f" Skipped {skipped} field-day(s) that already had a window."
        messages.success(request, text)
        return redirect(list_url)


class FieldDetailView(NextUrlMixin, PublicOrMemberMixin, _FieldScopedMixin, TemplateView):
    template_name = "field/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["field"] = self.field
        ctx["availability"] = self.field.availability.order_by("date", "starts_at")
        return ctx


class _FieldFormMixin(UniqueRaceMixin, FormPageMixin, NextUrlMixin, HostRequiredMixin):
    form_class = FieldForm
    integrity_error_message = (
        "A field with this name already exists in this tournament. Try a different name."
    )

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "league": self.league}

    def get_cancel_url(self):
        return self.with_next(self.url("tournament:field_list"))


class FieldCreateView(_FieldFormMixin, _FieldScopedMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New field in {self.league.abbrev}"

    def get_success_url(self):
        # Mid round-trip, the new field still needs a window: go to its detail page.
        if self.get_next_url():
            return self.with_next(self.url("tournament:field_detail", pk=self.object.pk))
        return self.url("tournament:field_list")


class FieldUpdateView(_FieldFormMixin, _FieldScopedMixin, UpdateView):
    def get_object(self, queryset=None):
        return self.field

    def get_form_title(self):
        return f"Edit field: {self.object.name}"

    def get_success_url(self):
        return self.with_next(self.field_detail_url())


class FieldDeleteView(HostRequiredMixin, _FieldScopedMixin, ConfirmDeleteView):
    def get_object(self, queryset=None):
        return self.field

    def get_success_url(self):
        return self.url("tournament:field_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        windows = self.object.availability.count()
        if windows:
            warning = (
                f"This field has {windows} availability window(s); "
                "they will be removed along with the field."
            )
        else:
            warning = "This field has no availability windows."
        ctx.update(
            confirm_heading=f"Delete field: {self.object.name}",
            confirm_warning=warning,
            submit_label="Delete field",
        )
        return ctx


class _AvailabilityMixin(HostRequiredMixin, _FieldScopedMixin):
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
        ctx.update(
            confirm_heading=(
                f"Delete availability window on {window.date:%Y-%m-%d} "
                f"({window.starts_at:%H:%M}-{window.ends_at:%H:%M})"
            ),
            confirm_warning="The field will lose this window of availability.",
            submit_label="Delete window",
        )
        return ctx
