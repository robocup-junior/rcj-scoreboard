"""Accommodation (Shape 4): the confirmers' overview and decision page, the Blocks tab, the
volunteer's request page and the proof files. The rules are in ``core.people.accommodation``."""

from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext, pgettext_lazy
from django.views import View
from django.views.generic import TemplateView

from core.forms.accommodation import (
    AccommodationSettingsForm,
    ConfirmForm,
    VolunteerAccommodationForm,
    block_formset,
    night_days,
)
from core.ids import parse_pk
from core.mail.models import MailTemplate
from core.mixins import (
    CapabilityRequiredMixin,
    LoginRequiredVisibleMixin,
    RoleRequiredMixin,
    TournamentLockedPostMixin,
)
from core.people.accommodation import (
    CONFIRMED_STATES,
    MAX_FILE_MB,
    MAX_FILES,
    Ledger,
    NeedsConfirm,
    Refused,
    State,
    astray_where,
    beds_astray,
    confirm,
    confirm_side,
    current_nights,
    decline,
    has_proof,
    held,
    may_ask,
    night_words,
    offered_nights,
    prefilled_nights,
    request_of,
    roles_label,
    save_request,
    send_back,
    to_confirm,
    undo,
    withdraw,
)
from core.people.accommodation_change import confirm_change, final_at
from core.people.accommodation_models import AccommodationRequest, ProofFile
from core.people.approval_models import Side
from core.people.models import Person
from core.roles import Cap
from core.web.nav import safe_next_url
from core.web.ui import tab_items
from documents.file_serving import serve_file

#: A request's state on the confirmers' page: (pill tone, label).
STATE_PILLS = {
    State.ASKED: ("mute", pgettext_lazy("bed request", "asked")),
    State.CONFIRMED_INTERNATIONAL: ("warn", gettext_lazy("confirmed by the international side")),
    State.CONFIRMED_LOCAL: ("warn", gettext_lazy("confirmed by the LOC")),
    State.CONFIRMED: ("ok", pgettext_lazy("bed request", "confirmed")),
    State.REWORK: ("warn", pgettext_lazy("bed request", "sent back")),
    State.DECLINED: ("danger", pgettext_lazy("bed request", "declined")),
}
PROVISIONAL_STATES = (State.CONFIRMED_LOCAL, State.CONFIRMED_INTERNATIONAL)
#: A bed confirmed by all it needs whose change by the LOC waits for the international side.
CHANGE_PILL = ("warn", gettext_lazy("change by the LOC"))

_TABS = [
    ("overview", gettext_lazy("Overview"), "tournament:accommodation"),
    ("blocks", gettext_lazy("Blocks"), "tournament:accommodation_blocks"),
]


def _tabs(view, active):
    """Overview, and Blocks for those who manage all volunteers."""
    spec = [tab for tab in _TABS if tab[0] == "overview" or view.manages]
    return tab_items(view.request, spec, active, slug=view.tournament.slug)


def _changing(request) -> bool:
    """Whether a change the LOC made to ``request`` waits for the international side."""
    return request.state == State.CONFIRMED and request.changed_at is not None


def _waits(ledger, request) -> str:
    """Whom a bed one side confirmed, or a change of the LOC, waits for; empty for any other."""
    if _changing(request):
        return _("the international side")
    if request.state not in PROVISIONAL_STATES:
        return ""
    if ledger.waits_for(request, Side.LOCAL):
        return _("the LOC")
    return _("the international side")


def _said(request, done, name, side, *, hold_hours=None):
    """Tell the confirmer what :func:`confirm` did; ``hold_hours`` when it changed a bed
    confirmed by all it needs."""
    if not done.final and hold_hours is not None:
        messages.success(
            request,
            _(
                "Saved the change to %(name)s's bed. It waits for the international side and is "
                "final on its own after %(hours)s hours."
            )
            % {"name": name, "hours": hold_hours},
        )
    elif not done.final:
        if side == Side.LOCAL:
            text = _("Saved your approval of %(name)s's bed. It waits for the international side.")
        else:
            text = _("Saved your approval of %(name)s's bed. It waits for the LOC.")
        messages.success(request, text % {"name": name})
    elif done.mailed is False:
        messages.warning(
            request,
            _("Confirmed %(name)s's bed, but the e-mail could not be sent.") % {"name": name},
        )
    else:
        messages.success(request, _("Confirmed %(name)s's bed.") % {"name": name})


class BedConfirmersGate(RoleRequiredMixin):
    """Those who manage all volunteers, and the approver groups' members while the tournament
    offers beds (``core.people.accommodation.confirm_side``)."""

    required_role = "the bed confirmers"  # not translated

    def has_required_role(self, user, tournament) -> bool:
        return confirm_side(user, tournament, self.staff) is not None

    @property
    def side(self) -> str:
        return confirm_side(self.request.user, self.tournament, self.staff)

    @property
    def manages(self) -> bool:
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()


class AccommodationView(TournamentLockedPostMixin, BedConfirmersGate, TemplateView):
    """``people/accommodation/``: the beds per night, the alerts and the requests; decline,
    undo and the international side's "Confirm now" of a change post here, a confirmation on
    the request's own page."""

    template_name = "people/accommodation.html"

    def get_context_data(self, **kwargs):
        ledger = Ledger(self.tournament)
        side = self.side
        rows = []
        for request in ledger.requests:
            changing = _changing(request)
            tone, label = CHANGE_PILL if changing else STATE_PILLS[request.state]
            locked = side != Side.LOCAL and request.state == State.CONFIRMED
            nights = current_nights(request)
            by, at = (
                (request.changed_by, request.changed_at)
                if changing
                else (request.decided_by, request.decided_at)
            )
            rows.append(
                {
                    "request": request,
                    "roles": roles_label(request.person),
                    "block": ledger.names.get(ledger.block_of[request.pk], ""),
                    "nights": night_words(nights),
                    "asked": night_words(request.nights) if nights != request.nights else "",
                    "confirmed_now": night_words(request.confirmed_nights) if changing else "",
                    "final_at": final_at(request, self.tournament) if changing else None,
                    "by": by,
                    "at": at,
                    "files": list(request.files.all()),
                    "proof": has_proof(request),
                    "tone": tone,
                    "label": label,
                    "full": night_words(ledger.full_nights(request))
                    if request.state != State.DECLINED
                    else "",
                    "waits": _waits(ledger, request),
                    "can_confirm": not locked
                    and (
                        ledger.waits_for(request, side)
                        or request.state in (State.REWORK, State.DECLINED)
                    ),
                    "can_change": side == Side.LOCAL and request.state == State.CONFIRMED,
                    "can_confirm_change": changing and side == Side.INTERNATIONAL,
                    "can_decline": not locked and request.state != State.DECLINED,
                    "can_undo": not locked
                    and request.state != State.ASKED
                    and not (side != Side.LOCAL and request.state == State.CONFIRMED_LOCAL),
                }
            )
        kwargs.update(
            tabs=_tabs(self, "overview"),
            ledger=ledger,
            night_rows=ledger.rows(),
            alerts=ledger.alerts(),
            rows=rows,
            waiting=to_confirm(ledger, side),
            side=side,
            max_files=MAX_FILES,
            max_file_mb=MAX_FILE_MB,
        )
        return super().get_context_data(**kwargs)

    def locked_post(self, request, *args, **kwargs):
        back = redirect(safe_next_url(request) or self.url("tournament:accommodation"))
        bed = (
            AccommodationRequest.objects.filter(
                person__tournament=self.tournament, pk=parse_pk(request.POST.get("request"))
            )
            .select_related("person")
            .first()
        )
        if bed is None:
            messages.error(request, _("Pick a request."))
            return back
        name, action, side = bed.person.full_name, request.POST.get("action"), self.side
        try:
            if action == "decline":
                decline(bed, side=side, by=request.user)
                messages.success(request, _("Declined %(name)s's bed.") % {"name": name})
            elif action == "undo":
                undo(bed, side=side)
                messages.success(request, _("%(name)s's request is open again.") % {"name": name})
            elif action == "confirm_change":
                done = confirm_change(bed, side=side, by=request.user)
                if done.mailed is False:
                    messages.warning(
                        request,
                        _(
                            "Confirmed the change to %(name)s's bed, but the e-mail could not be "
                            "sent."
                        )
                        % {"name": name},
                    )
                else:
                    messages.success(
                        request, _("Confirmed the change to %(name)s's bed.") % {"name": name}
                    )
            else:
                messages.error(request, _("Nothing to record."))
        except Refused as exc:
            messages.error(request, str(exc))
        return back


class AccommodationConfirmView(TournamentLockedPostMixin, BedConfirmersGate, TemplateView):
    """``people/<pk>/accommodation/``: one request with its proof, and the decision on it."""

    template_name = "people/accommodation_confirm.html"

    def bed(self):
        return (
            AccommodationRequest.objects.filter(
                person__tournament=self.tournament, person__pk=self.kwargs["pk"]
            )
            .select_related("person")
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
            initial={"nights": current_nights(bed), "block": str(ledger.block_of[bed.pk] or "")},
        )
        return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))

    def _none(self):
        messages.info(self.request, _("This volunteer has not asked for a bed."))
        return redirect(self.url("tournament:accommodation"))

    def get_context_data(self, *, bed, ledger, ask=(), **kwargs):
        block_id = ledger.block_of[bed.pk]
        local = self.side == Side.LOCAL
        final = bed.state == State.CONFIRMED
        changing = _changing(bed)
        different = bed.confirmed_nights != bed.nights
        form = kwargs["form"]
        kwargs.update(
            bed=bed,
            roles=roles_label(bed.person),
            nights=night_words(bed.nights),
            confirmed=night_words(bed.confirmed_nights)
            if final and (changing or different)
            else "",
            proposed=night_words(bed.confirmed_nights)
            if bed.state in PROVISIONAL_STATES and different
            else "",
            change=night_words(bed.change_nights) if changing else "",
            change_block=ledger.names.get(bed.change_block_id, "") if changing else "",
            final_at=final_at(bed, self.tournament) if changing else None,
            change_rule=self._change_rule(bed, ledger, block_id) if final and local else "",
            days=night_days(
                form["nights"],
                {} if final else dict.fromkeys(bed.nights, pgettext("bed request", "asked")),
            ),
            final_nights=bed.confirmed_nights if final else [],
            block_name=ledger.names.get(block_id, ""),
            full=[]
            if bed.state == State.CONFIRMED
            else ledger.over(bed, block_id, current_nights(bed)),
            local=local,
            ask=ask,
            beds_map=_beds_map(ledger, bed) if local and not ask else None,
            waits=_waits(ledger, bed),
            files=list(bed.files.all()),
            proof=has_proof(bed),
            pill=STATE_PILLS[bed.state],
            frozen=bed.state in CONFIRMED_STATES,
            astray=next(
                (
                    (astray_where(found, block), names)
                    for found, block, names in beds_astray(self.tournament, [bed.person])
                ),
                None,
            ),
        )
        return super().get_context_data(**kwargs)

    def _change_rule(self, bed, ledger, block_id) -> str:
        """What saving a change of a bed confirmed by all it needs does."""
        if ledger.loc_alone(bed, block_id):
            text = _(
                "%(name)s's bed is confirmed. A change you save here is final at once. When the "
                'nights change, %(name)s gets the text "Accommodation confirmed" with the new '
                "ones. A change of only the block is final at once and sends no e-mail; you can "
                "then write to %(name)s yourself."
            )
        else:
            text = _(
                "%(name)s's bed is confirmed by both sides. A change of its nights you save here "
                "takes its beds at once and goes to the international side, which can confirm it "
                "early but cannot stop it. It is final on its own after the hold time "
                "(%(hours)s hours). Until then %(name)s's own page shows the nights confirmed "
                'now. %(name)s then gets the text "Accommodation confirmed" with the new ones. A '
                "change of only the block is final at once and sends no e-mail; you can then "
                "write to %(name)s yourself."
            )
        return text % {
            "name": bed.person.first_name or bed.person.full_name,
            "hours": self.tournament.approval_hold_hours,
        }

    def locked_post(self, request, *args, **kwargs):
        bed = self.bed()
        if bed is None:
            return self._none()
        ledger = Ledger(self.tournament)
        form = ConfirmForm(request.POST, tournament=self.tournament, blocks=ledger.blocks)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))
        data, name, side = form.cleaned_data, bed.person.full_name, self.side
        hold_hours = self.tournament.approval_hold_hours if bed.state == State.CONFIRMED else None
        try:
            if data["decision"] == ConfirmForm.REWORK:
                send_back(bed, side=side, by=request.user, note=data["note"])
                messages.success(request, _("Sent %(name)s's request back.") % {"name": name})
            elif data["decision"] == ConfirmForm.CHANGE:
                was = bed.block_id
                done = confirm(
                    bed,
                    side=side,
                    by=request.user,
                    nights=data["nights"],
                    block=form.block_id,
                    note=data["note"],
                    ledger=ledger,
                    override=data["override"],
                )
                if done.moved:
                    return self._moved(bed, was)
                _said(request, done, name, side, hold_hours=hold_hours)
            else:
                done = confirm(
                    bed,
                    side=side,
                    by=request.user,
                    note=data["note"],
                    ledger=ledger,
                    override=data["override"],
                )
                _said(request, done, name, side, hold_hours=hold_hours)
        except NeedsConfirm as exc:
            # Nothing is saved: the same decision again, with the beds over to say yes to.
            post = request.POST.copy()
            post["override"] = exc.text
            form = ConfirmForm(post, tournament=self.tournament, blocks=ledger.blocks)
            form.is_valid()
            context = self.get_context_data(bed=bed, ledger=ledger, form=form, ask=exc.lines)
            return self.render_to_response(context)
        except Refused as exc:
            form.add_error(None, str(exc))
            return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))
        return redirect(self.url("tournament:accommodation"))

    def _moved(self, bed, was):
        """After a change of only the block (final, no e-mail): to "Send a message" with a
        message to the volunteer saying where the bed was and is now. Only the LOC changes a
        bed, and it may write to volunteers (``core.mail.compose_views._LocMailMixin``)."""
        name, first = bed.person.full_name, bed.person.first_name or bed.person.full_name
        if was is None:
            messages.success(
                self.request,
                _("Moved %(name)s's bed. No e-mail went out: tell %(first_name)s yourself.")
                % {"name": name, "first_name": first},
            )
            return redirect(self.url("tournament:accommodation"))
        messages.success(
            self.request,
            _(
                "Moved %(name)s's bed. No e-mail went out: send %(first_name)s the message below "
                "if you like, or leave the page."
            )
            % {"name": name, "first_name": first},
        )
        query = urlencode({"bed_moved": bed.pk, "was": was})
        return redirect(f"{self.url('tournament:mail_compose')}?{query}")


def _beds_map(ledger, bed) -> dict:
    """What ``js/accommodation_confirm.js`` needs to ask the LOC before ``bed`` goes over the
    beds, counted as ``Ledger.over`` counts them."""
    keys = [night.key for night in ledger.nights]
    taking = held(bed)
    return {
        "question": _("Confirming %(name)s's bed goes over the beds:")
        % {"name": bed.person.full_name},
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


class AccommodationBlocksView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    """``people/accommodation/blocks/``: the switch, the total beds per night, the blocks (nested,
    one the default) with their roles, and the e-mail sent when a bed is confirmed.
    ``?inside=<block pk>`` puts the new row inside that block."""

    template_name = "people/accommodation_blocks.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE
    manages = True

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
            night_labels={night.key: night.label for night in nights},
            rules_url=self.url("tournament:applications_rules"),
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
        messages.success(request, _("Saved the accommodation."))
        return redirect(self.url("tournament:accommodation_blocks"))


class VolunteerAccommodationView(
    TournamentLockedPostMixin, LoginRequiredVisibleMixin, TemplateView
):
    """``volunteer/accommodation/``: the signed-in volunteer's request for a bed and their proof
    of travel. Someone who may not ask sees why."""

    template_name = "people/volunteer_accommodation.html"

    def person(self) -> Person | None:
        return (
            self.tournament.people.filter(user=self.request.user)
            .select_related("tournament")
            .first()
        )

    def get_context_data(self, *, person, form=None, **kwargs):
        bed = request_of(person) if person else None
        if form is None and may_ask(person):
            initial = {"need_bed": bed is not None, "nights": prefilled_nights(person)}
            if bed is not None:
                initial.update(
                    nights=bed.nights,
                    note=bed.note,
                    arrival_at=bed.arrival_at,
                    departure_at=bed.departure_at,
                    proof_link=bed.proof_link,
                    proof_note=bed.proof_note,
                )
            form = VolunteerAccommodationForm(
                tournament=self.tournament, request=bed, initial=initial
            )
        pill = STATE_PILLS[bed.state] if bed else None
        if bed and bed.state in PROVISIONAL_STATES:
            pill = ("warn", pgettext("bed request", "pending confirmation"))
        kwargs.update(
            person=person,
            bed=bed,
            form=form,
            days=night_days(form["nights"]) if form else [],
            files=list(bed.files.all()) if bed else [],
            proof=bool(bed) and has_proof(bed),
            pill=pill,
            # While a change waits, confirmed_nights still holds the last final stay.
            confirmed=night_words(bed.confirmed_nights, long=True)
            if bed and bed.state == State.CONFIRMED and bed.confirmed_nights != bed.nights
            else "",
            asked=night_words(bed.nights, long=True) if bed else "",
            approved=person is not None and person.status == Person.Status.APPROVED,
        )
        return super().get_context_data(**kwargs)

    def get(self, request, *args, **kwargs):
        return self.render_to_response(self.get_context_data(person=self.person()))

    def locked_post(self, request, *args, **kwargs):
        person = self.person()
        back = redirect(self.url("tournament:volunteer_accommodation"))
        if not may_ask(person):
            messages.error(request, _("You cannot ask for a bed at this tournament."))
            return back
        # Read the stored files under the tournament lock so two uploads cannot use one slot.
        bed = request_of(person)
        form = VolunteerAccommodationForm(
            request.POST, request.FILES, tournament=self.tournament, request=bed
        )
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(person=person, form=form))
        data = form.cleaned_data
        if not data["need_bed"]:
            if withdraw(person):
                messages.success(
                    request, _("You need no bed: your request and its proof are deleted.")
                )
            else:
                messages.info(request, _('Nothing saved. Tick "I need a bed" to ask for one.'))
            return back
        bed, reopened = save_request(
            person,
            nights=data["nights"],
            note=data["note"],
            arrival_at=data["arrival_at"],
            departure_at=data["departure_at"],
            proof_link=data["proof_link"],
            proof_note=data["proof_note"],
            uploads=data["files"],
            remove=data["remove"],
        )
        messages.success(
            request,
            _("Saved. It goes to the organizers again.") if reopened else _("Saved your request."),
        )
        if not has_proof(bed):
            messages.warning(
                request,
                _(
                    "Your proof of travel is missing. The organizers see this when they confirm "
                    "your bed."
                ),
            )
        return back


class AccommodationFileView(LoginRequiredVisibleMixin, View):
    """``volunteer/accommodation/files/<file_pk>/``: one proof file, for the volunteer and the
    bed confirmers only (a 404 for everyone else); never a public media address."""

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
        if not own and confirm_side(request.user, self.tournament, self.staff) is None:
            raise Http404
        try:
            file = stored.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("The file is missing from storage.") from exc  # not translated
        return serve_file(request, file, stored.file.name, stored.original_name)
