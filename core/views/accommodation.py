"""Accommodation (Shape 4): the confirmers' overview and decision page, the Blocks tab, the
volunteer's request page and the proof files. The rules are in ``core.people.accommodation``."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.calendar.hours import day_label
from core.forms.accommodation import (
    AccommodationSettingsForm,
    ConfirmForm,
    VolunteerAccommodationForm,
    block_formset,
)
from core.mail.models import MailTemplate
from core.mixins import CapabilityRequiredMixin, LoginRequiredVisibleMixin, RoleRequiredMixin
from core.people.accommodation import (
    CONFIRMED_STATES,
    MAX_FILE_MB,
    MAX_FILES,
    Ledger,
    NeedsConfirm,
    Refused,
    State,
    beds_astray,
    confirm,
    confirm_side,
    current_nights,
    decline,
    has_proof,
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
from core.people.accommodation_models import AccommodationRequest, ProofFile
from core.people.approval_models import Side
from core.people.models import Person
from core.roles import Cap
from core.web.nav import safe_next_url
from core.web.ui import tab_items
from documents.file_serving import serve_file

#: A request's state on the confirmers' page: (pill tone, label).
STATE_PILLS = {
    State.ASKED: ("mute", "asked"),
    State.CONFIRMED_INTERNATIONAL: ("warn", "confirmed by the international side"),
    State.CONFIRMED_LOCAL: ("warn", "confirmed by the LOC"),
    State.CONFIRMED: ("ok", "confirmed"),
    State.REWORK: ("warn", "sent back"),
    State.DECLINED: ("danger", "declined"),
}

_TABS = [
    ("overview", "Overview", "tournament:accommodation"),
    ("blocks", "Blocks", "tournament:accommodation_blocks"),
]


def _int(value) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _tabs(view, active):
    """Overview, and Blocks for those who manage all volunteers."""
    spec = [tab for tab in _TABS if tab[0] == "overview" or view.manages]
    return tab_items(view.request, spec, active, slug=view.tournament.slug)


def _waits(ledger, request) -> str:
    """Whom a bed one side confirmed waits for; empty for any other."""
    if request.state not in (State.CONFIRMED_LOCAL, State.CONFIRMED_INTERNATIONAL):
        return ""
    return "the LOC" if ledger.waits_for(request, Side.LOCAL) else "the international side"


def _said(request, done, name, side):
    """Tell the confirmer what :func:`confirm` did."""
    if not done.final:
        other = "the international side" if side == Side.LOCAL else "the LOC"
        messages.success(request, f"Confirmed {name}'s bed. It waits for {other}.")
    elif done.mailed is False:
        messages.warning(request, f"Confirmed {name}'s bed, but the e-mail could not be sent.")
    else:
        messages.success(request, f"Confirmed {name}'s bed.")


class BedConfirmersGate(RoleRequiredMixin):
    """Those who manage all volunteers, and the approver groups' members while the tournament
    offers beds (``core.people.accommodation.confirm_side``)."""

    required_role = "the bed confirmers"

    def has_required_role(self, user, tournament) -> bool:
        return confirm_side(user, tournament, self.staff) is not None

    @property
    def side(self) -> str:
        return confirm_side(self.request.user, self.tournament, self.staff)

    @property
    def manages(self) -> bool:
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()


class AccommodationView(TournamentLockedPostMixin, BedConfirmersGate, TemplateView):
    """``people/accommodation/``: the beds per night, the alerts and the requests; decline and
    undo post here, a confirmation on the request's own page."""

    template_name = "people/accommodation.html"

    def get_context_data(self, **kwargs):
        ledger = Ledger(self.tournament)
        side = self.side
        rows = []
        for request in ledger.requests:
            tone, label = STATE_PILLS[request.state]
            locked = side != Side.LOCAL and request.state == State.CONFIRMED
            nights = current_nights(request)
            rows.append(
                {
                    "request": request,
                    "roles": roles_label(request.person),
                    "block": ledger.names.get(ledger.block_of[request.pk], ""),
                    "nights": night_words(nights),
                    "asked": night_words(request.nights) if nights != request.nights else "",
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
                person__tournament=self.tournament, pk=_int(request.POST.get("request"))
            )
            .select_related("person")
            .first()
        )
        if bed is None:
            messages.error(request, "Pick a request.")
            return back
        name, action, side = bed.person.full_name, request.POST.get("action"), self.side
        try:
            if action == "decline":
                decline(bed, side=side, by=request.user)
                messages.success(request, f"Declined {name}'s bed.")
            elif action == "undo":
                undo(bed, side=side)
                messages.success(request, f"{name}'s request is open again.")
            else:
                messages.error(request, "Nothing to record.")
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
        messages.info(self.request, "This volunteer has not asked for a bed.")
        return redirect(self.url("tournament:accommodation"))

    def get_context_data(self, *, bed, ledger, ask=(), **kwargs):
        block_id = ledger.block_of[bed.pk]
        local = self.side == Side.LOCAL
        kwargs.update(
            bed=bed,
            roles=roles_label(bed.person),
            nights=night_words(bed.nights),
            confirmed=night_words(bed.confirmed_nights)
            if bed.state in CONFIRMED_STATES and bed.confirmed_nights != bed.nights
            else "",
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
                (names for _bed, _block, names in beds_astray(self.tournament, [bed.person])),
                None,
            ),
        )
        return super().get_context_data(**kwargs)

    def locked_post(self, request, *args, **kwargs):
        bed = self.bed()
        if bed is None:
            return self._none()
        ledger = Ledger(self.tournament)
        form = ConfirmForm(request.POST, tournament=self.tournament, blocks=ledger.blocks)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))
        data, name, side = form.cleaned_data, bed.person.full_name, self.side
        try:
            if data["decision"] == ConfirmForm.REWORK:
                send_back(bed, side=side, by=request.user, note=data["note"])
                messages.success(request, f"Sent {name}'s request back.")
            elif data["decision"] == ConfirmForm.CHANGE:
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
                _said(request, done, name, side)
            else:
                done = confirm(
                    bed,
                    side=side,
                    by=request.user,
                    note=data["note"],
                    ledger=ledger,
                    override=data["override"],
                )
                _said(request, done, name, side)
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


def _beds_map(ledger, bed) -> dict:
    """What ``js/accommodation_confirm.js`` needs to ask the LOC before ``bed`` goes over the
    beds, counted as ``Ledger.over`` counts them."""
    keys = [night.key for night in ledger.nights]
    held = bed.confirmed_nights if bed.state in CONFIRMED_STATES else []
    return {
        "question": f"Confirming {bed.person.full_name}'s bed goes over the beds:",
        "blocks": {
            pk: {"name": name, "beds": ledger.beds[pk], "parent": ledger.parent[pk]}
            for pk, name in ledger.names.items()
        },
        "taken": {f"{pk} {key}": ledger.taken[pk, key] for pk in ledger.names for key in keys},
        "total": {key: ledger.total[key] for key in keys},
        "totalBeds": ledger.total_beds,
        "labels": {night.key: day_label(night.day) for night in ledger.nights},
        "held": {"blocks": ledger.chain(bed.block_id) if held else [], "nights": held},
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
            "formset", block_formset(tournament, inside=_int(self.request.GET.get("inside")))
        )
        text = MailTemplate.objects.filter(
            tournament=tournament, purpose=MailTemplate.Purpose.ACCOMMODATION_CONFIRMED
        ).first()
        kwargs.update(
            tabs=_tabs(self, "blocks"),
            nights=offered_nights(tournament),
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
        formset = block_formset(tournament, request.POST, inside=_int(request.GET.get("inside")))
        if not (settings_form.is_valid() and formset.is_valid()):
            return self.render_to_response(
                self.get_context_data(settings_form=settings_form, formset=formset)
            )
        settings_form.instance.save(update_fields=list(settings_form.fields))
        formset.save_blocks(tournament)
        messages.success(request, "Saved the accommodation.")
        return redirect(self.url("tournament:accommodation_blocks"))


class VolunteerAccommodationView(
    TournamentLockedPostMixin, LoginRequiredVisibleMixin, TemplateView
):
    """``volunteer/accommodation/``: the signed-in volunteer's request for a bed and their proof
    of travel. Someone who may not ask sees why."""

    template_name = "people/volunteer_accommodation.html"

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)  # a private tournament is a 404 before the sign-in
        return super().dispatch(request, *args, **kwargs)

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
        kwargs.update(
            person=person,
            bed=bed,
            form=form,
            files=list(bed.files.all()) if bed else [],
            proof=bool(bed) and has_proof(bed),
            pill=STATE_PILLS[bed.state] if bed else None,
            confirmed=night_words(bed.confirmed_nights, short=False)
            if bed and bed.state in CONFIRMED_STATES and bed.confirmed_nights != bed.nights
            else "",
            asked=night_words(bed.nights, short=False) if bed else "",
            approved=person is not None and person.status == Person.Status.APPROVED,
        )
        return super().get_context_data(**kwargs)

    def get(self, request, *args, **kwargs):
        return self.render_to_response(self.get_context_data(person=self.person()))

    def locked_post(self, request, *args, **kwargs):
        person = self.person()
        back = redirect(self.url("tournament:volunteer_accommodation"))
        if not may_ask(person):
            messages.error(request, "You cannot ask for a bed at this tournament.")
            return back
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
                    request, "You need no bed: your request and its proof are deleted."
                )
            else:
                messages.info(request, 'Nothing saved. Tick "I need a bed" to ask for one.')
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
            remove=[int(pk) for pk in data["remove"]],
        )
        messages.success(
            request,
            "Saved. It goes to the organizers again." if reopened else "Saved your request.",
        )
        if not has_proof(bed):
            messages.warning(
                request,
                "Your proof of travel is missing. The organizers see this when they confirm "
                "your bed.",
            )
        return back


class AccommodationFileView(LoginRequiredVisibleMixin, View):
    """``volunteer/accommodation/files/<file_pk>/``: one proof file, for the volunteer and the
    bed confirmers only (a 404 for everyone else); never a public media address."""

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        return super().dispatch(request, *args, **kwargs)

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
            raise Http404("The file is missing from storage.") from exc
        return serve_file(request, file, stored.file.name, stored.original_name)
