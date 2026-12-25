"""Accommodation for the bed confirmers: the overview, the decision page and the Blocks tab. The
volunteer's own page is ``core.views.volunteer_accommodation``."""

from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import Stale, posted_token_matches
from core.forms.accommodation import (
    AccommodationSettingsForm,
    ConfirmForm,
    block_formset,
    night_days,
)
from core.ids import parse_pk
from core.mail.models import MailTemplate
from core.mixins import CapabilityRequiredMixin, RoleRequiredMixin
from core.people.accommodation import (
    CONFIRMED_STATES,
    MAX_FILE_MB,
    MAX_FILES,
    State,
    confirm_side,
    current_nights,
    has_proof,
    night_words,
    offered_nights,
)
from core.people.accommodation_beds import (
    Ledger,
    astray_where,
    beds_astray,
    decision_token,
    roles_label,
    to_confirm,
)
from core.people.accommodation_decisions import (
    NeedsConfirm,
    Refused,
    confirm,
    confirm_change,
    decline,
    final_at,
    moves,
    send_back,
    undo,
)
from core.people.accommodation_models import AccommodationRequest
from core.people.approval_models import Side
from core.roles import Cap
from core.web.nav import safe_next_url
from core.web.ui import tab_items

#: A request's state on the confirmers' page: (pill tone, label).
STATE_PILLS = {
    State.ASKED: ("mute", "asked"),
    State.CONFIRMED_INTERNATIONAL: ("warn", "confirmed by the international side"),
    State.CONFIRMED_LOCAL: ("warn", "confirmed by the LOC"),
    State.CONFIRMED: ("ok", "confirmed"),
    State.REWORK: ("warn", "sent back"),
    State.DECLINED: ("danger", "declined"),
}
PROVISIONAL_STATES = (State.CONFIRMED_LOCAL, State.CONFIRMED_INTERNATIONAL)
#: A bed confirmed by all it needs whose change by the LOC waits for the international side.
CHANGE_PILL = ("warn", "change by the LOC")

_TABS = [
    ("overview", "Overview", "tournament:accommodation"),
    ("blocks", "Blocks", "tournament:accommodation_blocks"),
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
        return "the international side"
    if request.state not in PROVISIONAL_STATES:
        return ""
    return "the LOC" if ledger.waits_for(request, Side.LOCAL) else "the international side"


def _said(request, done, name, side, *, hold_hours=None):
    """Tell the confirmer what :func:`confirm` did; ``hold_hours`` when it changed a bed
    confirmed by all it needs. One that sends an e-mail is told by :func:`_mail_said`."""
    if not done.final and hold_hours is not None:
        messages.success(
            request,
            f"Saved the change to {name}'s bed. It waits for the international side and is "
            f"final on its own after {hold_hours} hours.",
        )
    elif not done.final:
        other = "the international side" if side == Side.LOCAL else "the LOC"
        messages.success(request, f"Saved your approval of {name}'s bed. It waits for {other}.")
    elif not done.mails:
        messages.success(request, f"Confirmed {name}'s bed.")


def _mail_said(request, what):
    """The ``then`` of a confirmation: once its e-mail went out (after the commit) or could not
    be sent, tell the confirmer ``what`` they did."""

    def then(sent):
        if sent:
            messages.success(request, f"{what}.")
        else:
            messages.warning(request, f"{what}, but the e-mail could not be sent.")

    return then


class BedConfirmersGate(RoleRequiredMixin):
    """Those who manage all volunteers, and the approver groups' members while the tournament
    offers beds (``core.people.accommodation.confirm_side``)."""

    required_role = "the bed confirmers"

    def has_required_role(self) -> bool:
        return confirm_side(self.request.user, self.tournament, self.staff) is not None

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
            nights = current_nights(request)
            by, at = (
                (request.changed_by, request.changed_at)
                if changing
                else (request.decided_by, request.decided_at)
            )
            rows.append(
                {
                    "request": request,
                    "token": decision_token(request, ledger),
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
                    "moves": moves(request, side, ledger),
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
            messages.error(request, "Pick a request.")
            return back
        if not posted_token_matches(decision_token(bed, Ledger(self.tournament)), request.POST):
            # The page again, with the request as it is now to decide on.
            messages.error(request, str(Stale(bed)))
            return self.render_to_response(self.get_context_data(), status=409)
        name, action, side = bed.person.full_name, request.POST.get("action"), self.side
        try:
            if action == "decline":
                decline(bed, side=side, by=request.user)
                messages.success(request, f"Declined {name}'s bed.")
            elif action == "undo":
                undo(bed, side=side)
                messages.success(request, f"{name}'s request is open again.")
            elif action == "confirm_change":
                what = f"Confirmed the change to {name}'s bed"
                done = confirm_change(
                    bed, side=side, by=request.user, then=_mail_said(request, what)
                )
                if not done.mails:
                    messages.success(request, f"{what}.")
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
            initial={
                "nights": current_nights(bed),
                "block": str(ledger.block_of[bed.pk] or ""),
                "token": decision_token(bed, ledger),
            },
        )
        return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))

    def _none(self):
        messages.info(self.request, "This volunteer has not asked for a bed.")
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
            days=night_days(form["nights"], {} if final else dict.fromkeys(bed.nights, "asked")),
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
        name = bed.person.first_name or bed.person.full_name
        moved = (
            f" A change of only the block is final at once and sends no e-mail; you can then "
            f"write to {name} yourself."
        )
        if ledger.loc_alone(bed, block_id):
            return (
                f"{name}'s bed is confirmed. A change you save here is final at once. When the "
                f'nights change, {name} gets the text "Accommodation confirmed" with the new '
                f"ones.{moved}"
            )
        return (
            f"{name}'s bed is confirmed by both sides. A change of its nights you save here "
            "takes its beds at once and goes to the international side, which can confirm it "
            f"early but cannot stop it. It is final on its own after the hold time "
            f"({self.tournament.approval_hold_hours} hours). Until then {name}'s own page shows "
            f'the nights confirmed now. {name} then gets the text "Accommodation confirmed" '
            f"with the new ones.{moved}"
        )

    def locked_post(self, request, *args, **kwargs):
        bed = self.bed()
        if bed is None:
            return self._none()
        ledger = Ledger(self.tournament)
        form = ConfirmForm(request.POST, tournament=self.tournament, blocks=ledger.blocks)
        if not posted_token_matches(decision_token(bed, ledger), request.POST):
            form.add_error(None, str(Stale(bed)))
            context = self.get_context_data(bed=bed, ledger=ledger, form=form, stale=True)
            return self.render_to_response(context, status=409)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(bed=bed, ledger=ledger, form=form))
        data, name, side = form.cleaned_data, bed.person.full_name, self.side
        hold_hours = self.tournament.approval_hold_hours if bed.state == State.CONFIRMED else None
        then = _mail_said(request, f"Confirmed {name}'s bed")
        try:
            if data["decision"] == ConfirmForm.REWORK:
                send_back(bed, side=side, by=request.user, note=data["note"])
                messages.success(request, f"Sent {name}'s request back.")
            else:
                was, picked = bed.block_id, {}
                if data["decision"] == ConfirmForm.CHANGE:
                    picked = {"nights": data["nights"], "block": form.block_id}
                done = confirm(
                    bed,
                    side=side,
                    by=request.user,
                    note=data["note"],
                    ledger=ledger,
                    override=data["override"],
                    then=then,
                    **picked,
                )
                if done.moved:
                    return self._moved(bed, was)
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
                self.request, f"Moved {name}'s bed. No e-mail went out: tell {first} yourself."
            )
            return redirect(self.url("tournament:accommodation"))
        messages.success(
            self.request,
            f"Moved {name}'s bed. No e-mail went out: send {first} the message below if you "
            "like, or leave the page.",
        )
        query = urlencode({"bed_moved": bed.pk, "was": was})
        return redirect(f"{self.url('tournament:mail_compose')}?{query}")


def _beds_map(ledger, bed) -> dict:
    """What ``js/accommodation_confirm.js`` needs to ask the LOC before ``bed`` goes over the
    beds: ``over`` has the levels of ``Ledger.over_by_level`` for each block ("": none)."""
    as_is = {"block": ledger.block_of[bed.pk] or "", "nights": current_nights(bed)}
    nights = sorted({night.key for night in ledger.nights} | set(as_is["nights"]))
    return {
        "question": f"Confirming {bed.person.full_name}'s bed goes over the beds:",
        "over": {
            block_id or "": ledger.over_by_level(bed, block_id, nights)
            for block_id in (*ledger.names, None)
        },
        "asIs": as_is,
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
        if not (settings_form.is_valid() and formset.is_valid()):
            stale = settings_form.stale or any(form.stale for form in formset)
            return self.render_to_response(
                self.get_context_data(settings_form=settings_form, formset=formset),
                status=409 if stale else 200,
            )
        settings_form.save()
        formset.save_blocks(tournament)
        messages.success(request, "Saved the accommodation.")
        return redirect(self.url("tournament:accommodation_blocks"))
