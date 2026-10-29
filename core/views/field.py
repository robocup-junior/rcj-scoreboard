"""Field + FieldAvailability views. Reads are public-or-member; mutations are host-only.

A league's fields are the ones it may use (``Field.usable_by``, shared with the
scheduler): those listing it, plus the shared ones that list no league. The
tournament filter keeps a corrupt cross-tournament M2M row from leaking a
foreign field.

The tournament-level Fields page (``fields/``) lists every field of the tournament and runs
the same list, detail, create, edit, delete and window views through
``_TournamentFieldScope`` instead of ``_LeagueFieldScope``. Reading is open to everyone who
can see the tournament; a write there needs the fields capability for the whole tournament
(hosts and admins) or in every league the field serves, so a role scoped to one sport cannot
change another sport's table, or move one into or out of a league it does not run.
"""

from functools import cached_property

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.field_routes import FIELD_ROUTES
from core.forms.field import FieldAvailabilityForm, FieldForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    TournamentScopedMixin,
)
from core.models import Field, League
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


class _FieldScope:
    """What the field views need from the page they run on (a league's, or the tournament's).

    ``field_urls`` names the routes of that page for ``{% field_url %}``.
    """

    all_fields = False

    def scope_fields(self):
        raise NotImplementedError

    @cached_property
    def field(self) -> Field:
        return get_object_or_404(self.scope_fields(), pk=self.kwargs["pk"])

    @property
    def form_league(self):
        """The league whose page the form was opened from, if any."""
        return None

    def field_list_url(self) -> str:
        return self.url(self.route("list"))

    def field_detail_url(self) -> str:
        return self.url(self.route("detail"), pk=self.field.pk)

    def route(self, kind: str) -> str:
        return FIELD_ROUTES[self.all_fields][kind]

    def scope_context(self) -> dict:
        return {**super().scope_context(), "fields_all": self.all_fields}

    def may_write(self, field: Field) -> bool:
        """Whether the caller may change ``field`` from this page."""
        raise NotImplementedError

    def writable_leagues(self):
        """The leagues a form may put a field in, or ``None`` for no limit."""
        return None


class _LeagueFieldScope(_FieldScope, LeagueScopedMixin):
    def scope_fields(self):
        return Field.usable_by(self.league)

    def may_write(self, field: Field) -> bool:
        return Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps(self.league)

    @property
    def form_league(self):
        return self.league


class _TournamentFieldScope(_FieldScope, TournamentScopedMixin):
    all_fields = True

    def scope_fields(self):
        return Field.objects.filter(tournament=self.tournament)

    @cached_property
    def _tournament_leagues(self) -> list[League]:
        return list(self.tournament.leagues.all())

    @cached_property
    def _controlled_league_ids(self) -> frozenset[int]:
        """Leagues in which the caller holds the fields capability."""
        return frozenset(
            lg.pk
            for lg in self._tournament_leagues
            if Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps(lg)
        )

    def may_write(self, field: Field) -> bool:
        # Hosts and admins hold every capability tournament-wide. Anyone else needs it in every
        # league the field serves (a field with no league serves all of them).
        if self.staff.everything:
            return True
        if Cap.TOURNAMENT_FIELDS_MANAGE not in self.staff.caps():
            return False
        serves = {lg.pk for lg in field.leagues.all()} or {lg.pk for lg in self._tournament_leagues}
        return serves <= self._controlled_league_ids

    def writable_leagues(self):
        if self.staff.everything:
            return None
        return [lg for lg in self._tournament_leagues if lg.pk in self._controlled_league_ids]


def _sorted_fields(queryset):
    """Annotated fields in number order ("Table 2" before "Table 10")."""
    fields = (
        queryset.annotate(availability_count=Count("availability"))
        .prefetch_related("leagues")
        # Meta.ordering is dropped from GROUP BY queries; the Python sort below orders them.
        .order_by("id")
    )
    return sorted(fields, key=natural_name_key)


class _FieldListBase(NextUrlMixin, PublicOrMemberMixin):
    template_name = "field/list.html"
    context_object_name = "fields"

    def get_queryset(self):
        return _sorted_fields(self.scope_fields())


class FieldListView(_FieldListBase, _LeagueFieldScope, ListView):
    pass


class TournamentFieldListView(_FieldListBase, _TournamentFieldScope, ListView):
    template_name = "field/list_all.html"

    def get_queryset(self):
        fields = super().get_queryset()
        for field in fields:
            field.writable = self.may_write(field)
        return fields


class _FieldDetailBase(NextUrlMixin, PublicOrMemberMixin):
    template_name = "field/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["field"] = self.field
        ctx["can_write_field"] = self.may_write(self.field)
        ctx["availability"] = self.field.availability.order_by("date", "starts_at")
        return ctx


class FieldDetailView(_FieldDetailBase, _LeagueFieldScope, TemplateView):
    pass


class TournamentFieldDetailView(_FieldDetailBase, _TournamentFieldScope, TemplateView):
    pass


class _FieldWriteGate(CapabilityRequiredMixin):
    """The fields capability, and on the tournament-level pages also for this field's leagues.

    A create has no field yet: its form limits the leagues to the ones the caller controls.
    """

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE

    def holds(self, cap) -> bool:
        if not super().holds(cap):
            return False
        return "pk" not in self.kwargs or self.may_write(self.field)


class _FieldFormMixin(UniqueRaceMixin, FormPageMixin, NextUrlMixin, _FieldWriteGate):
    form_class = FieldForm
    template_name = "field/form.html"
    integrity_error_message = (
        "A field with this name already exists in this tournament. Try a different name."
    )

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "league": self.form_league,
            "writable_leagues": self.writable_leagues(),
        }

    def get_cancel_url(self):
        return self.with_next(self.field_list_url())

    def form_valid(self, form):
        response = super().form_valid(form)
        # A lost name race re-renders the form with an error: nothing was saved.
        if not form.errors and self.left_league:
            abbrevs = ", ".join(lg.abbrev for lg in form.chosen_leagues())
            messages.info(self.request, self.left_league_message(abbrevs))
        return response

    @cached_property
    def left_league(self) -> bool:
        """Whether the saved field is no longer one of this page's (so not listed on it)."""
        return not self.scope_fields().filter(pk=self.object.pk).exists()

    def left_league_message(self, abbrevs: str) -> str:
        raise NotImplementedError

    def left_league_url(self) -> str:
        # The field's pages under this league would 404 now: go back, or to the list.
        return safe_next_url(self.request) or self.field_list_url()


class _FieldCreateBase(TournamentLockedPostMixin, _FieldFormMixin):
    submit_label = "Create"

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        # Mid round-trip, the new field still needs a window: go to its detail page.
        if self.get_next_url():
            return self.with_next(self.url(self.route("detail"), pk=self.object.pk))
        return self.field_list_url()


class _FieldUpdateBase(TournamentLockedPostMixin, _FieldFormMixin):
    """The tournament lock keeps the form's "no unplayed matches of a removed league" check
    and the save on the same schedule, and re-checks the archive on the locked row."""

    def get_object(self, queryset=None):
        return self.field

    def get_form_title(self):
        return f"Edit field: {self.object.name}"

    def get_success_url(self):
        if self.left_league:
            return self.left_league_url()
        return self.with_next(self.field_detail_url())


# Create, edit and delete re-check the archive on the locked tournament row (#213).
class FieldCreateView(_FieldCreateBase, _LeagueFieldScope, CreateView):
    def get_form_title(self):
        return f"New field in {self.league.abbrev}"

    def left_league_message(self, abbrevs):
        return (
            f"{self.object.name} was created for {abbrevs}, so it is not listed on "
            f"{self.league.abbrev}'s Fields page. Find it on {_fields_pages(abbrevs)}."
        )


class FieldUpdateView(_FieldUpdateBase, _LeagueFieldScope, UpdateView):
    def left_league_message(self, abbrevs):
        return (
            f"{self.object.name} no longer plays in {self.league.abbrev}, so it is not "
            f"listed here any more. Find it on {_fields_pages(abbrevs)}."
        )


class TournamentFieldCreateView(_FieldCreateBase, _TournamentFieldScope, CreateView):
    def get_form_title(self):
        return "New field"


class TournamentFieldUpdateView(_FieldUpdateBase, _TournamentFieldScope, UpdateView):
    pass


class _FieldDeleteBase(TournamentLockedPostMixin, _FieldWriteGate):
    def get_object(self, queryset=None):
        return self.field

    def get_success_url(self):
        return self.field_list_url()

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


class FieldDeleteView(_FieldDeleteBase, _LeagueFieldScope, ConfirmDeleteView):
    pass


class TournamentFieldDeleteView(_FieldDeleteBase, _TournamentFieldScope, ConfirmDeleteView):
    pass


# Window create, edit and delete re-check the archive on the locked tournament row (#213).
class _AvailabilityMixin(TournamentLockedPostMixin, _FieldWriteGate):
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


class _AvailabilityCreateBase(NextUrlMixin, _AvailabilityFormMixin):
    submit_label = "Create"

    def get_form_title(self):
        return f"New window for {self.field.name}"

    def get_cancel_url(self):
        return self.with_next(self.field_detail_url())

    def get_success_url(self):
        # Adding a window completes the round-trip: consume ``next``.
        return safe_next_url(self.request) or self.field_detail_url()


class _AvailabilityUpdateBase(_AvailabilityFormMixin):
    def get_form_title(self):
        return f"Edit window on {self.object.date}"


class _AvailabilityDeleteBase(_AvailabilityMixin):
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


class AvailabilityCreateView(_AvailabilityCreateBase, _LeagueFieldScope, CreateView):
    pass


class AvailabilityUpdateView(_AvailabilityUpdateBase, _LeagueFieldScope, UpdateView):
    pass


class AvailabilityDeleteView(_AvailabilityDeleteBase, _LeagueFieldScope, ConfirmDeleteView):
    pass


class TournamentAvailabilityCreateView(_AvailabilityCreateBase, _TournamentFieldScope, CreateView):
    pass


class TournamentAvailabilityUpdateView(_AvailabilityUpdateBase, _TournamentFieldScope, UpdateView):
    pass


class TournamentAvailabilityDeleteView(
    _AvailabilityDeleteBase, _TournamentFieldScope, ConfirmDeleteView
):
    pass
