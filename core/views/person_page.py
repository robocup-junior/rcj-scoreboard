"""A person's page: the one page of a person (``PersonUpdateView``). Organizers open anyone's, a
sport's committee the people of its sport; a referee's Referee card is on it for whoever manages
referees (``core.views.person_referee``)."""

from functools import cached_property

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.views.generic.edit import UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.people.applications import person_in_scope, scope_sports
from core.people.models import Person
from core.roles import Cap
from core.views.people import SPORT_LIST_URLS, _notify, _PersonFormMixin
from core.views.person_referee import PersonRefereeCardMixin


class _PersonPageMixin(CapabilityRequiredMixin):
    """A person's page: organizers open anyone's, a sport's committee the people of its sport
    (``core.people.applications.person_in_scope``): anyone who manages the people of some sport
    gets past the gate, the person decides the rest."""

    required_caps = Cap.VOLUNTEERS_MANAGE

    @cached_property
    def person(self) -> Person:
        # Scoped to the URL tournament so a foreign person pk 404s.
        return get_object_or_404(self.tournament.people, pk=self.kwargs["pk"])

    def get_object(self, queryset=None):
        return self.person

    def has_required_role(self, user, tournament) -> bool:
        return super().has_required_role(user, tournament) and person_in_scope(
            self.staff, self.person
        )

    @cached_property
    def is_organizer(self) -> bool:
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()

    @cached_property
    def person_sport(self) -> str:
        """The sport a committee edits the person in (the first of theirs the person belongs to);
        "" for organizers, who see everything."""
        return "" if self.is_organizer else scope_sports(self.staff, self.person)[0]


class PersonUpdateView(
    TournamentLockedPostMixin,
    PersonRefereeCardMixin,
    _PersonFormMixin,
    _PersonPageMixin,
    UpdateView,
):
    """The one page of a person: their fields, and for a referee the Referee card."""

    @property
    def form_sport(self) -> str:
        return self.person_sport

    def get_form_title(self):
        return f"Edit person: {self.object.full_name}"

    def back_url(self) -> str:
        if self.person_sport:
            return self.url(SPORT_LIST_URLS[self.person_sport])
        return super().back_url()

    def form_valid(self, form):
        try:
            granted = self.save_person_and_referee(form)
        except ValidationError as exc:
            form.add_error("assigned_roles", exc)
            return self.form_invalid(form)
        if granted is None:
            return self.render_to_response(self.get_context_data(form=form))
        _notify(self.request, [(self.object, granted)])
        self.finish_referee()
        if warning := form.discipline_warning():
            messages.warning(self.request, warning)
        return redirect(self.get_success_url())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["is_organizer"] = self.is_organizer
        ctx.update(self.referee_context())
        return ctx
