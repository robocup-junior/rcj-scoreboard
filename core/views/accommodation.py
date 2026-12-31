"""Accommodation (Shape 4): the overview, where the organizers and the LOC open the form for
accepted volunteers and decide on the answers, one request's page, the email about no bed, the
organizers' Blocks tab and the proof files. The rules are in ``core.people.accommodation`` and
``core.people.bed_decisions``; the volunteer answers on a page of their own
(``core.views.volunteer_accommodation``)."""

from functools import cached_property

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.utils.dateparse import parse_date
from django.utils.translation import pgettext_lazy
from django.views import View
from django.views.generic import TemplateView

from core.concurrency import Stale, posted_token_matches, token_for
from core.forms.accommodation import (
    AccommodationSettingsForm,
    ConfirmForm,
    block_formset,
    night_days,
)
from core.ids import parse_pk
from core.mail.models import MailTemplate
from core.mail.volunteer_texts import address
from core.mixins import (
    CapabilityRequiredMixin,
    LoginRequiredVisibleMixin,
    RoleRequiredMixin,
    TournamentLockedPostMixin,
)
from core.people.accommodation import (
    MAX_FILE_MB,
    MAX_FILES,
    UNANSWERED,
    Ledger,
    NeedsConfirm,
    Refused,
    State,
    astray_where,
    awaits_registration,
    beds_astray,
    confirm,
    confirms_beds,
    current_nights,
    deadline_passed,
    form_candidates,
    has_proof,
    held,
    kept_beds,
    lacks_proof,
    move_deadline,
    needs_look,
    night_words,
    not_yet,
    offered_nights,
    open_forms,
    open_requests,
    remind,
    roles_label,
    unanswered,
    withdraw,
)
from core.people.accommodation_models import ProofFile
from core.people.bed_decisions import (
    NONE,
    WAITING_LIST,
    confirm_many,
    draft,
    give_none,
    may_become,
    reopen,
    send_back,
)
from core.people.groups import group_label
from core.people.registration import offered as registration_offered
from core.people.registration import registers_with_team, today_at
from core.roles import Cap
from core.web.nav import safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.ui import tab_items
from documents.file_serving import serve_file

#: A request's state: (pill tone, label), as the volunteer reads it too.
STATE_PILLS = {
    State.FORM: ("warn", pgettext_lazy("bed request", "waits for the answer")),
    State.ASKED: ("accent", pgettext_lazy("bed request", "to confirm")),
    State.CONFIRMED: ("ok", pgettext_lazy("bed request", "confirmed")),
    State.REWORK: ("warn", pgettext_lazy("bed request", "sent back")),
    State.WAITLISTED: ("warn", pgettext_lazy("bed request", "on the waiting list")),
    State.DECLINED: ("danger", pgettext_lazy("bed request", "no bed")),
    State.NOT_NEEDED: ("mute", pgettext_lazy("bed request", "not needed")),
}

#: What the volunteer reads of their own request, where the organizer's word says who acts next.
OWN_PILLS = STATE_PILLS | {
    State.FORM: ("warn", pgettext_lazy("bed request", "Please answer")),
    State.ASKED: ("accent", pgettext_lazy("bed request", "Waiting for confirmation")),
}

#: The status in the list, where the whole words are too long for the column.
SHORT_LABELS = {State.FORM: "no answer yet", State.WAITLISTED: "waiting list"}

_TABS = [
    ("overview", "Overview", "tournament:accommodation"),
    ("blocks", "Blocks", "tournament:accommodation_blocks"),
]


#: The Registration filter of the requests.
REGISTRATION_CHOICES = {
    "open": "Not registered yet",
    "team": "Registers with their team",
    "done": "Registered, or not needed",
}


def _registration(person) -> str:
    """The key of :data:`REGISTRATION_CHOICES` for ``person``."""
    if awaits_registration(person):
        return "open"
    return "team" if registers_with_team(person) else "done"


def _tabs(view, active):
    """Overview and Blocks; the Blocks tab sets the tournament up, which the LOC does not."""
    sets_up = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in view.staff.caps()
    tabs = _TABS if sets_up else _TABS[:1]
    return tab_items(view.request, tabs, active, slug=view.tournament.slug)


def _said(request, sent, text):
    """Tell the organizer what happened, and when the e-mail did not go out."""
    if sent:
        messages.success(request, f"{text}.")
    else:
        messages.warning(request, f"{text}, but the email could not be sent.")


class ConfirmerGate(RoleRequiredMixin):
    """Whoever confirms beds: the organizers, and the LOC of an international event."""

    required_role = "the organizers and the LOC"

    @cached_property
    def _opens(self) -> bool:
        user = self.request.user
        return user.is_active and confirms_beds(user, self.staff, self.tournament)

    def ensure_visible(self, request):
        # A seat on the LOC opens these pages, not the rest of a private tournament.
        if not self._opens:
            super().ensure_visible(request)

    def has_required_role(self, user, tournament) -> bool:
        return self._opens


class AccommodationView(TournamentLockedPostMixin, ConfirmerGate, TemplateView):
    """``people/accommodation/``: the beds per night, the volunteers to open the form for, the
    answers and the waiting list for a bed (longest wait first), with one saved filter for both.
    A post about a request that changed since the page was loaded does nothing and gets the page
    as it is now, saying who changed it."""

    rechecks_rights = True
    rights_read = ("_opens",)
    template_name = "people/accommodation.html"

    @cached_property
    def registers(self) -> bool:
        return registration_offered(self.tournament)

    def _filter_choices(self, ledger) -> tuple:
        choices = [
            ("state", "Status", {state.value: state.label for state in State}),
            ("block", "Block", {str(pk): name for pk, name in ledger.names.items()}),
            ("night", "Night", {night.key: night.label for night in ledger.nights}),
        ]
        if self.registers:
            choices.append(("registration", "Registration", REGISTRATION_CHOICES))
        return tuple(choices)

    @staticmethod
    def _matches(ledger, row, values) -> bool:
        """Each picked list matches when any of its values does; a block stands for those inside
        it too."""
        bed = row["request"]
        blocks = {str(pk) for pk in ledger.chain(ledger.block_of[bed.pk])}
        found = {
            "state": {bed.state},
            "block": blocks,
            "night": set(current_nights(bed)),
            "registration": {_registration(bed.person)},
        }
        return all(found[name] & set(picked) for name, picked in values.items())

    def _row(self, ledger, bed) -> dict:
        waits = bed.state in (State.ASKED, State.WAITLISTED)
        why_not = not_yet(bed.person)
        nights = current_nights(bed)
        tone, label = STATE_PILLS[bed.state]
        here = bed.person.status == bed.person.Status.APPROVED
        return {
            "request": bed,
            "token": token_for(bed),
            "league": group_label(bed.person),
            "roles": roles_label(bed.person),
            "short": SHORT_LABELS.get(bed.state, label),
            "block": ledger.names.get(ledger.block_of[bed.pk], ""),
            "nights": night_words(nights),
            "asked": night_words(bed.nights) if nights != bed.nights else "",
            "files": list(bed.files.all()),
            "proof": has_proof(bed),
            "needs_proof": lacks_proof(bed),
            "tone": tone,
            "label": label,
            "full": night_words(ledger.full_nights(bed)) if bed.nights else "",
            "not_yet": "" if bed.state in (State.DECLINED, State.NOT_NEEDED) else why_not,
            "with_team": self.registers and registers_with_team(bed.person),
            "can_tick": bed.state == State.ASKED and not why_not and not needs_look(bed),
            "late": bed.state in UNANSWERED
            and bed.due_on is not None
            and bed.due_on < today_at(self.tournament),
            "can_move_deadline": bed.state in UNANSWERED,
            "can_confirm": waits,
            "can_change": here and bed.state == State.CONFIRMED,
            "can_waitlist": here and may_become(bed, WAITING_LIST),
            "can_release": here and may_become(bed, NONE),
            "left": "" if here else ("No-show" if hasattr(bed.person, "no_show") else "Withdrawn"),
            "past_day": deadline_passed(bed),
            "can_reopen": here and bed.state in (State.CONFIRMED, State.DECLINED, State.NOT_NEEDED),
        }

    def get_context_data(self, **kwargs):
        ledger = Ledger(self.tournament)
        every = [self._row(ledger, bed) for bed in ledger.requests]
        choices = self._filter_choices(ledger)
        spec = FilterSpec(
            key="accommodation",
            fields={name: multi_cleaner(set(texts)) for name, _label, texts in choices},
            multi=frozenset(name for name, _label, _texts in choices),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        rows = [row for row in every if self._matches(ledger, row, state.values)]
        kwargs.update(
            filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=len(every),
                noun="request",
                choices=choices,
                league_field=None,
            )
        )
        listed = [row for row in rows if row["request"].state == State.WAITLISTED]
        listed.sort(key=lambda row: row["request"].decided_at)
        order = [State.ASKED, State.REWORK, State.FORM, State.CONFIRMED]
        rest = [row for row in rows if row["request"].state != State.WAITLISTED]
        rest.sort(
            key=lambda row: (
                order.index(row["request"].state) if row["request"].state in order else len(order)
            )
        )
        candidates = form_candidates(self.tournament)
        for person in candidates:
            person.group_words = group_label(person)
        kwargs.update(
            tabs=_tabs(self, "overview"),
            ledger=ledger,
            night_rows=ledger.rows(),
            alerts=ledger.alerts(),
            rows=rest,
            listed=listed,
            total=len(every),
            registers=self.registers,
            filters=[
                (name, label, list(texts.items()), state.values.get(name, ()))
                for name, label, texts in choices
            ],
            can_tick=any(row["can_tick"] for row in rest),
            sets_up=Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps(),
            waiting=sum(row["request"].state == State.ASKED for row in every),
            unanswered=[row for row in every if row["request"].state in UNANSWERED],
            asked_support=[person for person in candidates if person.accommodation_support],
            others=[person for person in candidates if not person.accommodation_support],
            max_files=MAX_FILES,
            max_file_mb=MAX_FILE_MB,
        )
        return super().get_context_data(**kwargs)

    def locked_post(self, request, *args, **kwargs):
        back = redirect(safe_next_url(request) or self.url("tournament:accommodation"))
        action = request.POST.get("action")
        if action == "open":
            self._open(request)
            return back
        if action == "remind":
            queued = remind(self.tournament)
            messages.success(request, f"Queued {queued} reminder{'' if queued == 1 else 's'}.")
            return back
        if action == "confirm_many":
            return self._confirm_many(request) or back
        if action == "move_deadlines":
            return self._move_deadlines(request) or back
        if action == "free":
            return self._free(request) or back
        bed = (
            open_requests(self.tournament)
            .filter(pk=parse_pk(request.POST.get("request")))
            .select_related("person")
            .first()
        )
        if bed is None:
            messages.error(request, "Pick a request.")
            return back
        if not posted_token_matches(token_for(bed), request.POST):
            return self.render_to_response(self.get_context_data(stale=Stale(bed)), status=409)
        name = bed.person.full_name
        try:
            if action == "reopen":
                freed = bed.state == State.CONFIRMED
                due_on = self._posted_day(request) if deadline_passed(bed) else None
                if due_on or not deadline_passed(bed):
                    reopen(bed, by=request.user, due_on=due_on)
                    told = "their bed is free until you confirm it again" if freed else ""
                    messages.success(
                        request,
                        f"{name} can change their form again{', and ' + told if told else ''}. "
                        "They got no email about this, so please tell them.",
                    )
            elif action == "move_deadline":
                if due_on := self._posted_day(request):
                    move_deadline([bed], due_on=due_on)
                    messages.success(request, f"{name} can answer until {due_on:%-d %b %Y}.")
            else:
                messages.error(request, "Nothing to record.")
        except Refused as exc:
            messages.error(request, str(exc))
        return back

    def _free(self, request):
        """Free the bed of someone who is no accepted volunteer any more (a no-show)."""
        wanted = parse_pk(request.POST.get("request"))
        bed = kept_beds(self.tournament).filter(pk=wanted).select_related("person").first()
        if bed is None:
            messages.error(request, "Pick a request.")
            return None
        if not posted_token_matches(token_for(bed), request.POST):
            return self.render_to_response(self.get_context_data(stale=Stale(bed)), status=409)
        withdraw(bed.person)
        messages.success(request, f"The bed of {bed.person.full_name} is free.")
        return None

    def _confirm_many(self, request):
        """Confirm the ticked requests as asked; those that need a look of their own are named.
        A request that changed since the page was loaded refuses them all."""
        ledger = Ledger(self.tournament)
        ticked = {parse_pk(value) for value in request.POST.getlist("bed")}
        beds = [bed for bed in ledger.requests if bed.pk in ticked]
        if not beds:
            messages.error(request, "Select at least one request.")
            return None
        for bed in beds:
            if not posted_token_matches(token_for(bed), request.POST, f"token_{bed.pk}"):
                context = self.get_context_data(stale=Stale(bed), ticked=ticked)
                return self.render_to_response(context, status=409)
        done, left = confirm_many(beds, by=request.user, ledger=ledger)
        if done:
            messages.success(
                request,
                f"Confirmed {len(done)} bed{'' if len(done) == 1 else 's'}. The emails are on "
                "their way.",
            )
        if left:
            messages.warning(request, f"Please look at these one by one: {' '.join(left)}")
        return None

    def _posted_day(self, request):
        """The posted day to answer by; None, with the reason said, when it is no day to come."""
        try:
            due_on = parse_date(request.POST.get("due_on") or "")
        except ValueError:
            due_on = None
        if due_on is None or due_on < today_at(self.tournament):
            messages.error(request, "Choose the day to answer by, from today on.")
            return None
        return due_on

    def _move_deadlines(self, request):
        """A new day to answer by for every form without an answer. One that changed since the
        page was loaded refuses them all."""
        due_on = self._posted_day(request)
        if due_on is None:
            return None
        beds = list(unanswered(self.tournament))
        for bed in beds:
            if not posted_token_matches(token_for(bed), request.POST, f"token_{bed.pk}"):
                context = self.get_context_data(stale=Stale(bed))
                return self.render_to_response(context, status=409)
        moved = move_deadline(beds, due_on=due_on)
        messages.success(
            request,
            f"{moved} form{'' if moved == 1 else 's'} can be answered until {due_on:%-d %b %Y}.",
        )
        return None

    def _open(self, request):
        """Open the form for the ticked volunteers, to be answered by ``due_on``."""
        if not self.tournament.accommodation_enabled:
            messages.error(request, "Accommodation is off: the organizers turn it on first.")
            return
        due_on = self._posted_day(request)
        if due_on is None:
            return
        ticked = {parse_pk(value) for value in request.POST.getlist("people")}
        people = [person for person in form_candidates(self.tournament) if person.pk in ticked]
        if not people:
            messages.error(request, "Tick at least one volunteer.")
            return
        opened = open_forms(people, due_on=due_on, by=request.user)
        messages.success(
            request,
            f"Opened the form for {opened} volunteer{'' if opened == 1 else 's'}. They get an "
            "email.",
        )


def _all_nights(bed) -> set:
    """Every night ``bed`` names, asked or given: offered even if the days changed since."""
    return {*bed.nights, *current_nights(bed)}


class AccommodationConfirmView(TournamentLockedPostMixin, ConfirmerGate, TemplateView):
    """``people/<pk>/accommodation/``: one request with its proof, and the decision on it."""

    rechecks_rights = True
    rights_read = ("_opens",)
    template_name = "people/accommodation_confirm.html"

    def bed(self):
        return (
            open_requests(self.tournament)
            .filter(person__pk=self.kwargs["pk"])
            .exclude(nights=[])
            .select_related("person__tournament")
            .first()
        )

    def get(self, request, *args, **kwargs):
        bed = self.bed()
        if bed is None:
            return self._none()
        ledger = Ledger(self.tournament)
        form = ConfirmForm(
            tournament=self.tournament,
            blocks=ledger.blocks,
            asked=_all_nights(bed),
            past_day=deadline_passed(bed),
            initial={"nights": current_nights(bed), "block": str(ledger.block_of[bed.pk] or "")},
        )
        return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))

    def _none(self):
        messages.info(self.request, "This volunteer has not answered the accommodation form.")
        return redirect(self.url("tournament:accommodation"))

    def get_context_data(self, *, bed, ledger, ask=(), **kwargs):
        block_id = ledger.block_of[bed.pk]
        final = bed.state == State.CONFIRMED
        kwargs.update(
            bed=bed,
            # After a refused save the form still names what it was opened on.
            token=self.request.POST.get("token") or token_for(bed),
            roles=roles_label(bed.person) or group_label(bed.person),
            nights=night_words(bed.nights),
            confirmed=night_words(bed.confirmed_nights)
            if final and bed.confirmed_nights != bed.nights
            else "",
            days=night_days(
                kwargs["form"]["nights"], {} if final else dict.fromkeys(bed.nights, "asked")
            ),
            final_nights=bed.confirmed_nights if final else [],
            block_name=ledger.names.get(block_id, ""),
            full=[] if final else ledger.over(bed, block_id, current_nights(bed)),
            not_yet=not_yet(bed.person),
            with_team=registration_offered(self.tournament) and registers_with_team(bed.person),
            ask=ask,
            beds_map=None if ask else _beds_map(ledger, bed),
            files=list(bed.files.all()),
            proof=has_proof(bed),
            pill=STATE_PILLS[bed.state],
            astray=next(
                (
                    (astray_where(found, block), names)
                    for found, block, names in beds_astray(self.tournament, [bed.person])
                ),
                None,
            ),
        )
        return super().get_context_data(**kwargs)

    def locked_post(self, request, *args, **kwargs):
        bed = self.bed()
        if bed is None:
            return self._none()
        ledger = Ledger(self.tournament)
        given = {
            "tournament": self.tournament,
            "blocks": ledger.blocks,
            "asked": _all_nights(bed),
            "past_day": deadline_passed(bed),
        }
        form = ConfirmForm(request.POST, **given)
        if not posted_token_matches(token_for(bed), request.POST):
            # The volunteer or another confirmer changed it meanwhile: keep what was typed.
            form.is_valid()
            context = self.get_context_data(bed=bed, ledger=ledger, form=form, stale=Stale(bed))
            return self.render_to_response(context, status=409)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))
        data, name = form.cleaned_data, bed.person.full_name
        changes = {}
        if data["decision"] == ConfirmForm.CHANGE:
            changes = {"nights": data["nights"], "block": form.block_id}
        try:
            if data["decision"] == ConfirmForm.REWORK:
                sent = send_back(bed, by=request.user, note=data["note"], due_on=data.get("due_on"))
                _said(request, sent, f"Sent the form back to {name}")
            else:
                sent = confirm(
                    bed,
                    by=request.user,
                    note=data["note"],
                    ledger=ledger,
                    override=data["override"],
                    **changes,
                )
                _said(request, sent, f"Confirmed {name}'s bed")
        except NeedsConfirm as exc:
            # Nothing is saved: the same decision again, with the beds over to say yes to.
            post = request.POST.copy()
            post["override"] = exc.text
            form = ConfirmForm(post, **given)
            form.is_valid()
            context = self.get_context_data(bed=bed, ledger=ledger, form=form, ask=exc.lines)
            return self.render_to_response(context)
        except Refused as exc:
            form.add_error(None, str(exc))
            return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))
        return redirect(self.url("tournament:accommodation"))


def _beds_map(ledger, bed) -> dict:
    """What ``js/accommodation_confirm.js`` needs to ask before ``bed`` goes over the
    beds, counted as ``Ledger.over`` counts them."""
    keys = [night.key for night in ledger.nights]
    taking = held(bed)
    return {
        "question": f"Confirming {bed.person.full_name}'s bed goes over the beds:",
        "blocks": {
            pk: {
                "name": name,
                "beds": {key: ledger.beds_on(pk, key) for key in keys},
                "parent": ledger.parent[pk],
            }
            for pk, name in ledger.names.items()
        },
        "taken": {f"{pk} {key}": ledger.taken[pk, key] for pk in ledger.names for key in keys},
        "total": {key: ledger.total[key] for key in keys},
        "totalBeds": {key: ledger.total_on(key) for key in keys},
        "labels": {night.key: night.label for night in ledger.nights},
        "held": {
            "blocks": ledger.chain(taking[0]) if taking and taking[1] else [],
            "nights": taking[1] if taking else [],
        },
        "asIs": {"block": ledger.block_of[bed.pk], "nights": current_nights(bed)},
    }


class AccommodationNoBedView(TournamentLockedPostMixin, ConfirmerGate, TemplateView):
    """``people/<pk>/accommodation/no-bed/?as=``: put a request on the waiting list for a bed, or
    give it no bed. The email about it can be changed first, or left out."""

    rechecks_rights = True
    rights_read = ("_opens",)
    template_name = "people/accommodation_no_bed.html"

    def bed(self):
        return (
            open_requests(self.tournament)
            .filter(person__pk=self.kwargs["pk"])
            .select_related("person__tournament", "person__user")
            .first()
        )

    def _editor(self, bed, state, typed=None, *, status=200, **kwargs):
        language, *text = draft(bed, state)
        subject, body = typed or text
        context = self.get_context_data(
            bed=bed,
            state=state,
            waits=state == WAITING_LIST,
            # After a refused save the form still names what it was opened on.
            token=self.request.POST.get("token") or token_for(bed),
            to=address(bed.person),
            language=language,
            subject=subject,
            body=body,
            **kwargs,
        )
        return self.render_to_response(context, status=status)

    def _gone(self):
        messages.info(self.request, "This request has changed. Look at it again.")
        return redirect(self.url("tournament:accommodation"))

    def get(self, request, *args, **kwargs):
        bed, state = self.bed(), request.GET.get("as")
        if bed is None or not may_become(bed, state):
            return self._gone()
        return self._editor(bed, state)

    def locked_post(self, request, *args, **kwargs):
        bed, state = self.bed(), request.POST.get("as")
        if bed is None or state not in (WAITING_LIST, NONE):
            return self._gone()
        typed = request.POST.get("subject", ""), request.POST.get("body", "")
        if not posted_token_matches(token_for(bed), request.POST):
            return self._editor(bed, state, typed, status=409, stale=Stale(bed))
        text = None
        if request.POST.get("action") != "silent":
            text = " ".join(typed[0].split()), typed[1].strip()
            if not all(text):
                return self._editor(bed, state, typed, error="An email needs a subject and a text.")
        try:
            sent = give_none(bed, state, by=request.user, text=text)
        except Refused as exc:
            messages.error(request, str(exc))
            return redirect(self.url("tournament:accommodation"))
        name = bed.person.full_name
        done = f"Put {name} on the waiting list" if state == WAITING_LIST else f"No bed for {name}"
        if text is None:
            messages.success(request, f"{done}. No email was sent.")
        else:
            _said(request, sent, done)
        return redirect(self.url("tournament:accommodation"))


class AccommodationBlocksView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    """``people/accommodation/blocks/``: the switch, the total beds per night, the blocks (nested,
    one the default) with their roles, and the e-mail sent when a bed is confirmed.
    ``?inside=<block pk>`` puts the new row inside that block."""

    rechecks_rights = True
    template_name = "people/accommodation_blocks.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        kwargs.setdefault("settings_form", AccommodationSettingsForm(instance=tournament))
        kwargs.setdefault(
            "formset", block_formset(tournament, inside=parse_pk(self.request.GET.get("inside")))
        )
        text = MailTemplate.objects.filter(
            tournament=tournament, purpose=MailTemplate.Purpose.ACCOMMODATION_CONFIRMED
        ).first()
        nights = offered_nights(tournament)
        kwargs.update(
            tabs=_tabs(self, "blocks"),
            nights=nights,
            offered=night_words([night.key for night in nights], long=True),
            night_labels={
                night.key: night.label
                for form in (kwargs["settings_form"], *kwargs["formset"])
                for night in form.nights
            },
            rules_url=self.url("tournament:applications_form") + "#form-settings",
            mail_url=self.url("tournament:mail_template_edit", pk=text.pk)
            if text
            else self.url("tournament:mail_template_list"),
            edits_mail=Cap.MAIL_TEMPLATES_MANAGE in self.staff.caps(),
        )
        return super().get_context_data(**kwargs)

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        settings_form = AccommodationSettingsForm(request.POST, instance=tournament)
        formset = block_formset(
            tournament, request.POST, inside=parse_pk(request.GET.get("inside"))
        )
        settings_ok = settings_form.is_valid()
        blocks_ok = formset.is_valid()
        if not (settings_ok and blocks_ok):
            stale = settings_form.stale or any(form.stale for form in formset)
            return self.render_to_response(
                self.get_context_data(settings_form=settings_form, formset=formset),
                status=409 if stale else 200,
            )
        settings_form.save()
        formset.save_blocks(tournament)
        messages.success(request, "Saved the accommodation.")
        return redirect(self.url("tournament:accommodation_blocks"))


class AccommodationFileView(LoginRequiredVisibleMixin, View):
    """``volunteer/accommodation/files/<file_pk>/``: one proof file, for the volunteer and
    whoever confirms beds only (a 404 for everyone else); never a public media address."""

    @cached_property
    def _confirms(self) -> bool:
        user = self.request.user
        return user.is_active and confirms_beds(user, self.staff, self.tournament)

    def ensure_visible(self, request):
        if not self._confirms:
            super().ensure_visible(request)

    def get(self, request, *args, **kwargs):
        stored = (
            ProofFile.objects.filter(
                pk=kwargs["file_pk"], request__person__tournament=self.tournament
            )
            .select_related("request__person")
            .first()
        )
        if stored is None:
            raise Http404
        own = stored.request.person.user_id == request.user.pk
        if not own and not self._confirms:
            raise Http404
        try:
            file = stored.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("The file is missing from storage.") from exc  # not translated
        return serve_file(request, file, stored.file.name, stored.original_name)
