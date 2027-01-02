"""The Referee card of a person's page.

A person with a referee record has one page, ``person_page.PersonUpdateView``: the person's own fields
and, for whoever may manage referees (organizers and the Soccer committee), the Referee card:
``core.forms.referee.RefereeCardForm`` in the same ``<form>`` (prefix ``referee``), saved in the
same transaction as the person, plus the conflicts, past events and "Updated in their
application" parts below the form. :class:`PersonRefereeCardMixin` is the card's half of that
view.
"""

from functools import cached_property

from django.db import transaction

from core.forms.referee import RefereeCardForm
from core.models import Team
from core.people.updates import referee_rows
from core.roles import Cap, Sport
from soccer.models import Referee
from soccer.referees.assignments import UnassignNeedsConfirmation
from soccer.referees.conflict_alerts import notify_new_conflicts
from soccer.referees.conflicts import KIND_NOTE, conflict_map
from soccer.referees.past_events import counts_for


def derived_conflicts(tournament, referee) -> list[dict]:
    """Teams this referee conflicts with through a shared organization or region.

    Derived when read, as the planner and the picker see them (the switches on the
    schedule settings apply); the recorded ones are listed on their own.
    """
    teams = list(
        Team.objects.filter(league__tournament=tournament)
        .select_related("league")
        .order_by("league__order", "league__abbrev", "name")
    )
    found = conflict_map([referee.pk], [t.pk for t in teams], tournament_id=tournament.pk).get(
        referee.pk, {}
    )
    rows = []
    for team in teams:
        kinds = found.get(team.pk, frozenset())
        notes = [str(KIND_NOTE[kind]) for kind in KIND_NOTE if kind in kinds]
        if notes:
            rows.append({"team": team, "why": ", ".join(notes)})
    return rows


class PersonRefereeCardMixin:
    """For a view of one person (``self.person``, ``self.staff``, ``self.tournament``): the
    Referee card of the person's referee record, for whoever has ``referees.manage`` in Soccer.
    Anyone else gets a page without it, and what they post for it is not read."""

    @cached_property
    def referee(self) -> Referee | None:
        if Cap.REFEREES_MANAGE not in self.staff.caps(None, Sport.SOCCER):
            return None
        return Referee.objects.filter(person=self.person).select_related("person").first()

    @cached_property
    def referee_form(self) -> RefereeCardForm | None:
        if self.referee is None:
            return None
        kwargs = {"tournament": self.tournament, "recorded_by": self.request.user}
        if self.request.method == "POST":
            if "token" in self.request.POST and not any(
                key.startswith("referee-") for key in self.request.POST
            ):
                # A referee role granted after the page opened had no card to edit.
                return None
            kwargs |= {"data": self.request.POST, "files": self.request.FILES}
        return RefereeCardForm(instance=self.referee, **kwargs)

    def post(self, request, *args, **kwargs):
        """Both forms are checked, so one page shows every error; nothing is saved unless both
        are valid."""
        self.object = self.get_object()
        form = self.get_form()
        valid = form.is_valid()
        card = self.referee_form
        if card is not None:
            if valid:
                # Schedule emails go to the sign-in account: the one the person stays linked to,
                # else the address posted (which may link or create one).
                person = self.object
                stays_linked = person.user_id and (
                    form.account_locked or form.cleaned_data.get("link_account")
                )
                card.email = (
                    (person.user.email if stays_linked else form.cleaned_data.get("email") or "")
                    .strip()
                    .lower()
                )
            valid = card.is_valid() and valid
        if valid:
            return self.form_valid(form)
        response = self.form_invalid(form)
        if card is not None and card.stale:
            response.status_code = 409
        return response

    def save_referee(self, person) -> None:
        """Save the card after the person (the caller's transaction, the tournament locked),
        before the person's roles: taking the referee role away deletes the record the card
        would write. Raises ``UnassignNeedsConfirmation`` until the unassigning is confirmed:
        nothing is kept then."""
        card = self.referee_form
        if card is None:
            return
        card.instance.person = person  # the saved one: its account may have just been linked
        referee = card.save()
        card.sync_eligibility(referee)
        card.sync_conflicts(referee)
        card.sync_affiliation(referee)
        card.record_notification_choice(referee)

    def save_person_and_referee(self, form) -> list[str] | None:
        """Save the person and the Referee card, or ask to confirm unassigning (then None).
        Returns the permission keys newly granted."""
        try:
            with transaction.atomic():
                self.object = form.save()
                self.save_referee(self.object)
                granted = form.sync_related(self.object, granted_by=self.request.user)
                self.settle_updates(self.object)
                return granted
        except UnassignNeedsConfirmation as exc:
            # Nothing was saved: show the matches and ask before unassigning.
            self.referee_form.ask_unassign(exc)
            return None

    def settle_updates(self, person) -> None:
        """Hook, in the save's transaction: the rows of the page the user settled."""

    def finish_referee(self) -> None:
        """After the commit: the alerts for conflicts the save made."""
        if self.referee_form is not None:
            notify_new_conflicts(self.tournament)

    @cached_property
    def referee_update_rows(self) -> list:
        """The updated fields of the referee's answers (``core.people.updates.referee_rows``)."""
        return referee_rows(self.referee) if self.referee is not None else []

    def referee_context(self) -> dict:
        """The Referee card's context: the form and the parts below the page's form."""
        referee = self.referee
        if referee is None:
            return {}
        reasons = Cap.TOURNAMENT_REFEREE_CONFLICT_REASONS in self.staff.caps(None, Sport.SOCCER)
        counts = counts_for(referee)
        return {
            "referee": referee,
            "referee_form": self.referee_form,
            "past_events": counts,
            # A stored number that differs from our records: ask which to take, never replace.
            "past_events_choices": (
                [counts.suggested]
                if referee.past_events is not None
                and counts.suggested is not None
                and counts.suggested != referee.past_events
                else []
            ),
            "derived_conflicts": derived_conflicts(self.tournament, referee),
            "can_see_reasons": reasons,
            "conflicts": referee.conflicts.select_related("team__league").order_by(
                "team__league__order", "team__league__abbrev", "team__name", "id"
            ),
        }
