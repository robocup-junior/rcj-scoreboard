"""A person's page: the one page of a person (``PersonUpdateView``). Organizers open anyone's, a
sport's committee the people of its sport; a referee's Referee card is on it for whoever manages
referees (``core.views.person_referee``)."""

from functools import cached_property

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.views.generic.edit import UpdateView

from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.people.applications import person_in_scope, scope_sports, shown_wishes, wishes_changed
from core.people.consent import consent_record
from core.people.models import Person, Role
from core.people.names import shown_role_label
from core.people.referee_answers import keep_decided, may_see_answers
from core.people.retract import application_email, markers_by_email, retractable
from core.people.role_rules import role_warnings
from core.people.role_shortfalls import decides_on
from core.people.updates import (
    application_rows,
    change_line,
    note_unread,
    read_note,
    settle_application,
    shown_state,
)
from core.roles import Cap
from core.views.application_panels import person_panels
from core.views.people import SPORT_LIST_URLS, _notify, _PersonFormMixin
from core.views.person_referee import PersonRefereeCardMixin
from soccer.models import Referee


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
        return _("Edit person: %(name)s") % {"name": self.object.full_name}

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
        _notify([(self.object, granted)])
        self.finish_referee()
        if form.unassigned:
            codes = ", ".join(match.code for match in form.unassigned)
            messages.info(
                self.request,
                _("Unassigned %(name)s from %(matches)s.")
                % {"name": self.object.full_name, "matches": codes},
            )
        self.show_warnings(form)
        return redirect(self.get_success_url())

    def shown(self) -> dict[str, str]:
        """The tokens of what the page showed (:func:`core.people.updates.shown_state`)."""
        post = self.request.POST
        return {part: post.get(f"shown_{part}", "") for part in ("wishes", "answers", "note")}

    def locked_post(self, request, *args, **kwargs):
        """*Mark as read* on the volunteer's note saves nothing else; any other post is the form.
        The person is read again under the tournament lock: a re-send that committed while this
        post waited is neither written over nor taken for seen."""
        for name in ("person", "referee", "referee_form", "referee_update_rows"):
            self.__dict__.pop(name, None)
        if "mark_note_read" in request.POST:
            if read_note(self.person, self.shown()):
                messages.success(
                    request,
                    _("Marked the note from %(name)s as read.") % {"name": self.person.full_name},
                )
            else:
                messages.warning(
                    request,
                    _(
                        "%(name)s sent the note again while you had the page open: read it now "
                        "and mark it as read."
                    )
                    % {"name": self.person.full_name},
                )
            return redirect(self.get_success_url())
        return PersonRefereeCardMixin.post(self, request, *args, **kwargs)

    def settle_updates(self, person) -> None:
        """The save counts as the decision on what the page showed and the user may decide: the
        wishes are seen and the mark clears, and for organizers and the Soccer committee the
        referee answers are seen too (``core.people.updates``); anyone else leaves those rows
        for them. What was sent again since the page was shown stays pending."""
        shown = self.shown()
        reader = may_see_answers(self.staff)
        settle_application(person, by=self.request.user, shown=shown, referee_reader=reader)
        if reader and shown["answers"] == shown_state(person)["answers"]:
            keep_decided(person)

    @cached_property
    def application_update_rows(self) -> list:
        return application_rows(self.person)

    def update_rows(self) -> list:
        """Every updated field the viewer may settle, in the order the page lists them."""
        return [*self.application_update_rows, *self.referee_update_rows]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        person = self.person
        rows = self.update_rows()
        unread = note_unread(person)
        copy = person.application_decided or {}
        seen_wishes = {(wish["role_name"], wish.get("league")) for wish in copy.get("wishes", [])}
        wishes = shown_wishes(person)
        if self.request.method == "POST":
            # Shown again after an error: the tokens stay the ones the first page posted, so the
            # next save is still judged against what was shown then (``person`` carries the
            # posted fields now, so a token the post lacks is the stored state's).
            stored_person = Person.objects.get(pk=person.pk)
            stored = shown_state(stored_person)
            shown = {
                part: self.request.POST.get(f"shown_{part}", token)
                for part, token in stored.items()
            }
        else:
            stored_person = person
            shown = shown_state(person)
        ctx.update(
            person=person,
            change_line=change_line(person, referee_reader=may_see_answers(self.staff)),
            update_rows={row.key: row for row in rows},
            update_count=len(rows) + unread,
            first_update=rows[0] if rows else None,
            note_unread=bool(unread),
            seen_note=copy.get("note", ""),
            shown=shown,
            updated=bool(rows) or unread or wishes_changed(person),
            wishes=[
                {
                    **wish,
                    "new": "wishes" in copy
                    and (wish["role_name"], wish.get("league")) not in seen_wishes,
                }
                for wish in wishes
            ],
            requested_roles=(
                [shown_role_label(role, self.tournament) for role in person.join_link.roles.all()]
                if person.join_link_id
                else []
            ),
            is_referee=Referee.objects.filter(person=person).first(),
            consent=consent_record(person),
        )
        ctx.update(self.referee_context())
        # As stored, like the panels below: what they hold now against what they have now.
        held_roles = Role.objects.filter(assignments__person=person).select_related("league")
        ctx["held_role_warnings"] = role_warnings(
            stored_person, filter(decides_on(self.staff), held_roles)
        )
        # The approvers' decisions and comments: their forms decide the application as stored,
        # not the fields a failed save posted.
        ctx.update(person_panels(self, stored_person), stored_person=stored_person)
        # The organizers' own: the retraction reason, deleting an application and the markers
        # of earlier ones.
        ctx["is_organizer"] = self.is_organizer
        if self.is_organizer:
            email = application_email(person)
            ctx["application_markers"] = markers_by_email(self.tournament, [email]).get(email, [])
            if retractable(person):
                ctx["delete_application_url"] = self.url(
                    "tournament:application_delete", pk=person.pk
                )
        return ctx
