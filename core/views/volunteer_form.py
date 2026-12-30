"""The volunteer form: a visitor applies to volunteer at a public tournament. A signed-out one's
application is sent once they confirm their e-mail (``core.views.apply_confirm``).

The application is the visitor's ``Person`` with status ``applied``; the form's page is
the volunteer's page afterwards: the checklist, the sections they sent (each folds open, to change
it), their bed, their questions, Withdraw and Retract. A
join link opens the same form (``core.views.join``). Deciding it is the
Volunteer applications page (``core.views.applications``), through
:func:`core.people.approval.decide`; an auto-approve join link approves with :func:`approve` and
makes a referee with :func:`core.people.approval.make_referee`.
"""

from functools import cached_property, partial

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.generic import View
from django.views.generic.edit import FormView
from django_ratelimit.core import is_ratelimited

from core.archive import lock_tournament
from core.concurrency import posted_token_matches
from core.enquiries.questions import earlier_questions
from core.forms.availability import availability_initial
from core.forms.consent import NOTICE_FIELD
from core.forms.join import VolunteerForm, wish_choices
from core.forms.qualification_fields import initial_values
from core.forms.referee_card import card_initial
from core.forms.retract import RetractRequestForm
from core.i18n import content
from core.mail.volunteer_texts import received_mail, send_now
from core.mixins import LoginRequiredVisibleMixin, refusing_late_archive
from core.models import PendingToast
from core.people.accommodation import may_ask, request_of
from core.people.applications import (
    DETAILS,
    UNDECIDED,
    applicant_person,
    applications_closed,
    record_application,
    wish_role,
    wished_roles,
)
from core.people.approval import (
    Rejected,
    accept_sports,
    decision_toast_text,
    make_referee,
    tell_asker,
)
from core.people.availability import day_picks
from core.people.checklist import DONE, checklist
from core.people.consent import earlier_answers, record_answers
from core.people.default_roles import grant_default_roles
from core.people.drafts import delete_draft, draft_for, save_draft
from core.people.groups import group_value, only_league, set_group
from core.people.models import REFEREE_WISH, Person
from core.people.names import shown_role, shown_role_name
from core.people.profile import application_start, keep_answers, profile_with_names
from core.people.retract import can_retract, helped, retractable
from core.people.service import set_status
from core.people.slot_manager import slot_manager_url
from core.people.updates import application_parts, record_change
from core.people.wish_groups import preferred_leagues
from core.views.apply_confirm import form_url, hold_for_confirmation
from core.views.apply_start import start_page
from core.views.join import notify_hosts, qr_svg, stored_answers, warn_kept_days
from core.views.volunteer_page import (
    bed_context,
    open_question,
    open_sections,
    section_facts,
)
from core.web.nav import append_next
from documents.review_offers import offer_counts

#: An application that can be changed: it waits, or it was accepted.
SENT = (*UNDECIDED, Person.Status.APPROVED)
SUBMIT_RATE = "10/h"
SUBMIT_RATELIMIT_GROUP = "core.volunteer.submit"


def volunteer_link(request, tournament) -> dict | None:
    """Template context for the volunteer form URL and its QR code; None while it is closed."""
    if not tournament.accepts_volunteer_requests:
        return None
    url = request.build_absolute_uri(
        reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})
    )
    return {"url": url, "qr_svg": qr_svg(url, title=_("QR code for the volunteer form link"))}


class VolunteerFormView(LoginRequiredVisibleMixin, FormView):
    """``/t/<slug>/volunteer/``: the volunteer form, and what the caller has to do and can change
    once they applied. ``core.views.volunteer_sections`` saves the sections with a form of their
    own and shows this page again with ``bed_form`` or ``retract_form`` when one has errors."""

    template_name = "people/volunteer_form.html"
    form_class = VolunteerForm
    # An archived tournament takes no requests: the page itself answers "closed" (and a
    # request racing the archive is refused under the tournament lock in form_valid).
    allow_when_archived = True
    bed_form = None
    retract_form = None

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)  # first: a missing slug must answer like a private one
        if self.tournament.uses_slot_manager and not request.user.is_authenticated:
            return self._slot_manager()
        if not request.user.is_authenticated:
            if not self.tournament.accepts_volunteer_requests:
                return self._render(status=404, closed=True)
            if request.method == "GET" and "guest" not in request.GET:
                return start_page(request, self.tournament)
            # Past the sign-in gate of the mixins: anybody may fill the form in.
            return refusing_late_archive(request, partial(View.dispatch, self), *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def person(self) -> Person | None:
        """The caller's person here: their application, whatever its status."""
        if not self.request.user.is_authenticated:
            return None
        return self.tournament.people.filter(user=self.request.user).first()

    @cached_property
    def profile(self) -> dict:
        """The answers of the caller's profile, which a new application starts with."""
        return application_start(self.request.user, self.tournament)

    @cached_property
    def applicant(self) -> Person | None:
        """The person this application updates: the caller's own, else one an organizer added
        by hand with their e-mail (``applicant_person``)."""
        if not self.request.user.is_authenticated:
            return None
        return self.person or applicant_person(self.tournament, self.request.user)

    @cached_property
    def referee(self):
        """The caller's referee add-on here (of their approved person), or None."""
        if not self.request.user.is_authenticated:
            return None
        return self.tournament.referees.filter(
            person__user=self.request.user, person__status=Person.Status.APPROVED
        ).first()

    @cached_property
    def as_referee(self) -> bool:
        """Approved as a referee: they offered to, and their referee add-on is active (a decider
        may approve someone who offered without making them a referee)."""
        person, referee = self.person, self.referee
        return bool(person and person.offers_to_referee and referee and referee.active)

    @property
    def takes_part(self) -> bool:
        """The caller has an application here that waits or was accepted."""
        return self.person is not None and self.person.status in SENT

    def _slot_manager(self):
        """Volunteers apply in the slot manager: this page points there, for everyone. Who is in
        already keeps the rest of the page."""
        return self._render(slot_manager=True, slot_manager_url=slot_manager_url())

    def _status_response(self):
        """The page without the form, for a caller who cannot send it now, else None. A volunteer
        who applied may send it again while requests are open, to change anything in it; when
        they are closed, the rest of the page stays."""
        tournament, person = self.tournament, self.person
        status = person.status if person is not None else None
        if tournament.uses_slot_manager:
            return self._slot_manager()
        if status in UNDECIDED:
            if tournament.accepts_volunteer_requests:
                return None
            return self._render(volunteer_request=person)
        if status == Person.Status.APPROVED:
            if tournament.accepts_volunteer_requests or self.referee is not None:
                return None
            if tournament.is_archived and not (may_ask(person) and request_of(person)):
                # The same closed 404 as every other signed-in caller gets (M01). Someone who
                # asked for a bed can still read about it.
                return self._render(status=404, closed=True, approved_request=None)
            # Requests are closed: they still see their application and can retract it, but the
            # form is not offered (a post lands here too and changes nothing).
            return self._render(closed=True)
        if not tournament.accepts_volunteer_requests:
            return self._render(status=404, closed=True)
        if status == Person.Status.DECLINED:
            # Not accepted: the form is not offered, and a post changes nothing (Rejected).
            return self._render(denied_request=person)
        if self.staff.has_role and person is None:
            # VA-03: someone who holds a role without a person here (a host or admin seat) has
            # no use for "Request to volunteer" (the button is hidden for them), so a typed or
            # bookmarked URL says so too.
            messages.info(self.request, _("You already have a role in this tournament."))
            return redirect("tournament:dashboard", slug=tournament.slug)
        return None

    def _render(self, *, status=200, **context):
        return self.render_to_response(self.get_context_data(form=None, **context), status=status)

    def show(self, status=200):
        """The page as it is now."""
        response = self._status_response()
        if response is None:
            response = self.render_to_response(self.get_context_data())
        if status != 200:
            response.status_code = status
        return response

    def get(self, request, *args, **kwargs):
        response = self._status_response()
        if response is None and self._profile_comes_first():
            response = redirect(append_next(reverse("core:profile"), form_url(self.tournament)))
        return response or self.render_to_response(self.get_context_data())

    def _profile_comes_first(self) -> bool:
        """A new applicant fills in their profile once, then this form (which is why it is not
        asked of someone with a draft from before they had one)."""
        return (
            self.request.user.is_authenticated
            and self.applicant is None  # one an organizer added has answers here already
            and not self.profile
            and draft_for(self.tournament, self.request.user) is None
        )

    def post(self, request, *args, **kwargs):
        response = self._status_response()
        if response is not None:
            return response
        if not request.user.is_authenticated:
            if "save_draft" in request.POST:  # signed out since the page opened
                return redirect_to_login(request.get_full_path())
            return super().post(request, *args, **kwargs)
        if "save_draft" in request.POST:
            return self._save_draft(request)
        if is_ratelimited(
            request,
            group=SUBMIT_RATELIMIT_GROUP,
            key="user",
            rate=SUBMIT_RATE,
            method="POST",
            increment=True,
        ):
            return self._render(status=429, rate_limited=True)
        return super().post(request, *args, **kwargs)

    def _save_draft(self, request):
        """Keep what a new applicant typed so far, as typed, to finish later. Someone whose
        application is already here has none: they send their changes."""
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            saved = not tournament.people.filter(user=request.user).exists()
            if saved:
                save_draft(tournament, request.user, _draft_data(self.get_form()))
        if saved:
            messages.success(request, _("Draft saved."))
        return redirect("tournament:volunteer_form", slug=self.tournament.slug)

    def get_initial(self):
        user, person = self.request.user, self.person
        if not user.is_authenticated:
            return {"token": VolunteerForm.application_token(self.tournament, None)}
        initial = self._sent_initial(user, person)
        if person is not None:
            return initial
        # A new applicant picks up where their saved draft left off, and else starts from their
        # profile and ticks the two boxes as they did at their last tournament.
        draft = draft_for(self.tournament, user)
        if draft is not None:
            return {**self.profile, **initial, **draft.data}
        initial = {**self.profile, **initial}
        if self.applicant is not None:
            return initial
        return {**earlier_answers(user, self.tournament), **initial}

    def _sent_initial(self, user, person):
        if person is None:
            # What sending the form untouched would clear on the person this application updates
            # (one an organizer added by hand, found by e-mail): their stored answers and the
            # custom qualification values.
            found = self.applicant
            return {
                "first_name": user.first_name,
                "last_name": user.last_name,
                "token": VolunteerForm.application_token(self.tournament, found),
                **({**stored_answers(found), **initial_values(found)} if found else {}),
            }
        # Changing an application starts from what they sent last time.
        initial = {
            "first_name": person.first_name,
            "last_name": person.last_name,
            "token": VolunteerForm.application_token(self.tournament, person),
        }
        initial["wish_roles"] = wished_roles(person, wish_choices(self.tournament, person))
        initial.update({name: getattr(person, name) for name in DETAILS})
        initial.update(availability_initial(day_picks(person)), **card_initial(person))
        initial.update({f"review_{pk}": count for pk, count in offer_counts(person).items()})
        initial.update(initial_values(person))
        return initial

    def get_form_kwargs(self):
        kwargs = {**super().get_form_kwargs(), "tournament": self.tournament}
        signed_out = not self.request.user.is_authenticated
        return {
            **kwargs,
            "person": self.applicant,
            "signed_out": signed_out,
            "profile": self._profile_to_take(),
        }

    def _profile_to_take(self) -> dict | None:
        """What a new application takes from the profile without asking: not what their draft
        already answers, and nothing once they applied (the application keeps its own copy)."""
        if self.applicant is not None or not self.profile:
            return None
        draft = draft_for(self.tournament, self.request.user)
        # A question the draft left blank is no answer: the profile may have one by now.
        typed = {name for name, value in draft.data.items() if value} if draft is not None else ()
        answers = profile_with_names(self.request.user, self.profile)
        return {name: value for name, value in answers.items() if name not in typed}

    def get_context_data(self, **kwargs):
        person = self.person
        signed_in = self.request.user.is_authenticated
        kwargs.setdefault("can_save_draft", signed_in and person is None)
        kwargs.setdefault("past_closing", applications_closed(self.tournament))
        if person is None and signed_in:
            kwargs.setdefault("draft", draft_for(self.tournament, self.request.user))
            kwargs.setdefault("from_profile", bool(self.profile))
        if person is None:
            kwargs.setdefault("starts_profile", not self.profile)
        if person is not None and person.status == Person.Status.DECLINED:
            kwargs.setdefault("denied_request", person)
        if person is not None and person.status == Person.Status.APPROVED:
            kwargs.setdefault("approved_request", person)
        if person is not None and person.status == Person.Status.WITHDRAWN:
            kwargs.setdefault("withdrawn_request", person)
        shown = (
            kwargs.get("denied_request")
            or kwargs.get("approved_request")
            or kwargs.get("volunteer_request")
        )
        if kwargs.get("volunteer_request") is not None:
            kwargs["wishes"] = _wishes(kwargs["volunteer_request"])
            kwargs["preferred_leagues"] = preferred_leagues(kwargs["volunteer_request"])
        if shown is not None and shown.status not in UNDECIDED:
            self._consume_decision_toast(shown)
        kwargs.setdefault("as_referee", self.as_referee)
        if signed_in:
            kwargs.setdefault("questions", earlier_questions(self.request.user, self.tournament))
        if self.takes_part:
            if kwargs.get("closed") and self.tournament.is_archived:
                kwargs["bed_section"] = bed_context(self.tournament, person)
            else:
                kwargs = {**kwargs, **self._sections(person)}
        if person is not None and person.status in SENT:
            kwargs["question"] = open_question(person)
            kwargs["can_withdraw"] = not self.tournament.is_archived and not helped(person)
        if person is not None and retractable(person):
            kwargs.setdefault("can_retract", can_retract(person))
            kwargs.setdefault("retract_offered", True)
            kwargs.setdefault("retract_person", person)
        return super().get_context_data(**kwargs)

    def _sections(self, person) -> dict:
        """The parts around the form for someone who applied: the checklist, their bed (once
        accepted), Retract; and that the form's sections fold (:meth:`render_to_response`
        says which start open, once the context has the form)."""
        rows = checklist(self.tournament, self.request.user)
        return {
            "sent_request": person,
            "waiting_request": person if person.status in UNDECIDED else None,
            "rows": rows,
            "done": sum(row["state"] == DONE for row in rows),
            "folds": True,
            "said": section_facts(person, _wishes(person)),
            "bed_section": bed_context(self.tournament, person, self.bed_form),
            "retract_form": self.retract_form or RetractRequestForm(),
        }

    def render_to_response(self, context, **kwargs):
        if context.get("folds"):
            context["open_sections"] = open_sections(
                context["rows"], self.person, context.get("form")
            )
            if self.bed_form is not None:
                context["open_sections"].add("accommodation")
            if self.retract_form is not None or self.person.retraction_requested_at:
                context["open_sections"].add("retract")
        return super().render_to_response(context, **kwargs)

    def _consume_decision_toast(self, person):
        """Mark the decision's undelivered toast delivered: this page already says it."""
        PendingToast.objects.filter(
            recipient=self.request.user,
            delivered_at__isnull=True,
            text=decision_toast_text(self.tournament, person.status, referee=self.as_referee),
        ).update(delivered_at=timezone.now())

    def _record(self, form, user) -> Person:
        person = record_application(
            self.tournament,
            user,
            first_name=form.cleaned_data["first_name"],
            last_name=form.cleaned_data["last_name"],
            wishes=form.wishes(),
            details=form.details(),
            review_counts=form.review_counts(),
            referee_answers=form.referee_answers(),
            availability=form.availability_picks(),
            qualifications=form.qualification_values(),
            preference=form.preference(),
        )
        record_answers(person, **form.consent_answers())
        return person

    def _says_the_same(self, form, earlier) -> bool:
        """Whether saving ``form`` would change nothing in ``earlier``: tried and taken back."""
        if earlier.status not in SENT:
            return False
        before = form.application_token(self.tournament, earlier)
        with transaction.atomic():
            person = Person.objects.get(pk=self._record(form, self.request.user).pk)
            same = form.application_token(self.tournament, person) == before
            transaction.set_rollback(True)
        return same

    def form_valid(self, form):
        guest = getattr(self.request, "confirmed_guest", None)  # core.views.apply_confirm
        user, tournament = guest or self.request.user, self.tournament
        try:
            if guest is None and not user.is_authenticated:
                held = hold_for_confirmation(self.request, form, tournament)
                return held or self.form_invalid(form)
            with transaction.atomic():
                lock_tournament(tournament.pk)
                earlier = tournament.people.filter(user=user).first() if guest is None else None
                blank = VolunteerForm.application_token(tournament, None)
                if (
                    earlier is not None
                    and earlier.status in UNDECIDED
                    and posted_token_matches(blank, form.data)
                ):
                    # A double submit: the first POST already left the application.
                    return redirect("tournament:volunteer_form", slug=tournament.slug)
                if not form.check_application(tournament, user):
                    if earlier is not None and self._says_the_same(form, earlier):
                        # A double click on "Send changes": the first POST already saved them.
                        messages.success(self.request, _("Your changes are saved."))
                        return redirect("tournament:volunteer_form", slug=tournament.slug)
                    return self.render_to_response(self.get_context_data(form=form), status=409)
                changing = (
                    earlier is not None
                    and earlier.status in SENT
                    and earlier.applied_at is not None
                )
                before = application_parts(earlier) if changing else None
                person = self._record(form, user)
                if earlier is None and guest is None:
                    keep_answers(user, form.cleaned_data, day=tournament.start_date)
                if guest is None:
                    delete_draft(tournament, user)
                if changing:
                    if record_change(person, before) and person.info_asked_at:
                        tell_asker(  # not translated
                            person,
                            f"{person.full_name} changed the application. Your question is "
                            "still open.",
                        )
                elif person.status in UNDECIDED:
                    notify_hosts(
                        tournament,
                        f"{person.full_name} asked to volunteer "  # not translated
                        f"at {tournament.name}.",
                        exclude=None if guest else user,
                    )
        except Rejected as exc:
            messages.error(self.request, str(exc))
            return redirect("tournament:volunteer_form", slug=tournament.slug)
        if person.status in UNDECIDED and changing:
            messages.success(self.request, _("Your changes are saved."))
            return redirect("tournament:volunteer_form", slug=tournament.slug)
        if person.status in UNDECIDED:
            send_now(received_mail(person))
        if guest is not None:
            return redirect("core:apply_done")
        if person.status == Person.Status.APPROVED:
            # Already approved: they stay so with their roles; changed wishes wait for a decider
            # on their page (Rulings G and AE).
            messages.info(
                self.request,
                _("You are already a volunteer at %(tournament)s. Your details were updated.")
                % {"tournament": tournament.name},
            )
            warn_kept_days(self.request, getattr(person, "availability_kept", None))
            return redirect("tournament:volunteer_form", slug=tournament.slug)
        if person.status == Person.Status.WAITLISTED:
            messages.success(
                self.request,
                _(
                    "Application sent. You applied after the closing date, so you are on the "
                    "waiting list. We write to you if a place opens."
                ),
            )
            return redirect("tournament:volunteer_form", slug=tournament.slug)
        messages.success(
            self.request,
            _(
                "Request sent. The organizers will review it, and you will get an email once "
                "they decide."
            ),
        )
        return redirect("tournament:volunteer_form", slug=tournament.slug)


def _draft_data(form) -> dict:
    """What was typed into the bound ``form``, field by field, as plain JSON: not validated.
    Without the tick under the privacy notice: it is asked when the application is sent."""
    typed = {
        name: field.widget.value_from_datadict(form.data, form.files, form.add_prefix(name))
        for name, field in form.fields.items()
        if name != NOTICE_FIELD
    }
    return {name: value for name, value in typed.items() if value is not None}


def _wishes(person) -> list[dict]:
    """``person``'s wishes, best first, for their page: the role name and the league."""
    wishes = sorted(person.preferred_roles or [], key=lambda wish: wish["rank"])
    leagues, tournament = person.leagues_by_name, person.tournament
    roles = []
    if content.other_languages(tournament):
        roles = list(tournament.roles.select_related("league"))

    def name(wish):
        # The wish to referee names no role: which one they get follows from the league.
        role = None if wish["role_name"] == REFEREE_WISH else wish_role(wish, roles)
        return shown_role(role, tournament) if role else shown_role_name(wish["role_name"])

    return [
        {
            "role_name": name(wish),
            "league": leagues.get((wish["league"] or "").strip().casefold()),
        }
        for wish in wishes
    ]


def approve(person, *, decided_by, disciplines=()) -> None:
    """Approve ``person`` (an application): the sports they help with
    (:func:`core.people.approval.accept_sports`), then the status. An approved person keeps who
    approved them and when; their reviewer roles take effect."""
    accept_sports(person, disciplines)
    set_status(person, Person.Status.APPROVED, by=decided_by)


def approve_without_decider(
    request,
    link,
    first_name,
    last_name,
    can,
    wanted,
    *,
    referee=True,
    offer=False,
    details=None,
    review_counts=None,
    referee_answers=None,
    availability=None,
    qualifications=None,
) -> Person:
    """A join link marked auto-approve (R16): record the application (with its ``details``,
    ``review_counts``, ``referee_answers``, ``availability`` and ``qualifications``,
    :func:`core.people.applications.record_application`; such a link asks for no wishes)
    approved and give the link's preset roles, with nobody deciding (and, if ``referee``, make
    them a referee of the leagues they ``can`` referee, holding the referee role). The host who
    set the link up chose this, and is shown as the granter. Returns their person.

    ``offer``: they offered to referee through a link without the referee role (Ruling AT). They
    are approved without it; the offer waits for a decider on the person's page
    (``wishes_changed_at``)."""
    tournament, user = link.tournament, request.user
    earlier = (
        tournament.people.filter(user=user, status=Person.Status.APPROVED)
        .values_list("wishes_changed_at", flat=True)
        .first()
    )  # the mark of a re-send no decider has read yet
    person = record_application(
        tournament,
        user,
        first_name=first_name,
        last_name=last_name,
        leagues=[*wanted, *(league for league in can if league not in wanted)],
        referee=referee or offer,
        join_link=link,
        details=details,
        review_counts=review_counts,
        referee_answers=referee_answers,
        availability=availability,
        qualifications=qualifications,
    )
    approve(person, decided_by=None, disciplines=link.join_disciplines)
    # The link gives what it gives: nothing else waits on the person's page, except an offer to
    # referee the link cannot give (stamped after the decision, so it counts as changed).
    waiting = timezone.now() if offer and not referee else None
    waiting = earlier or waiting  # the link's own re-send is nothing to decide, an earlier one is
    if person.wishes_changed_at != waiting:
        person.wishes_changed_at = waiting
        person.save(update_fields=["wishes_changed_at"])
    # A referee link's form requires a league whenever it asks: none means it did not ask
    # (a slot manager walk-in), so every soccer league, as on approval.
    given = (
        make_referee(person, can or None, wanted if can else None, by=link.created_by, actor=user)
        if referee
        else []
    )
    grant_default_roles(
        request,
        person,
        granted_by=link.created_by,
        reason=f"joined through the auto-approve join link {link.label!r}",
        roles=list(link.roles.all()),
        skip_committee=True,  # anyone the link reaches: a committee role only ever by hand
        given=given,
    )
    if not group_value(person) and (league := only_league(person)):
        set_group(person, str(league.pk), [league])
    return person
