"""A region's elections and motions: calling one, its page, standing, opening and closing."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from regional import access, electorate, leagues
from regional.ballot import service
from regional.bylaws import template as bylaws_template
from regional.forms.elections import CallForm, StandForm
from regional.models import Election, KeyCopy, Option
from regional.views.base import RegionMixin

_WHO_VOTES = {
    Election.Kind.LEAGUE_REP: (
        "Every confirmed {league} team of a confirmed institution has one vote, cast by its mentor."
    ),
    Election.Kind.CHAIR: "Every {branch} board member has one vote.",
    Election.Kind.MOTION: "Every board member has one vote.",
}


def who_votes(election: Election) -> str:
    return _WHO_VOTES[election.kind].format(
        league=leagues.league_name(election.league) if election.league else "",
        branch=leagues.BRANCH_NAMES.get(election.branch, ""),
    )


def urls_for(election: Election) -> dict:
    """The addresses the page's script talks to."""
    slug, pk, uid = election.region.slug, election.pk, election.uid
    return {
        "roll": reverse("regional:ballot_roll", args=[uid]),
        "cast": reverse("regional:ballot_cast", args=[uid]),
        "ballots": reverse("regional:ballot_list", args=[uid]),
        "register": reverse("regional:election_key_register", args=[slug, pk]),
        "copy": reverse("regional:election_key_copy", args=[slug, pk]),
        "key": reverse("regional:election_key", args=[slug, pk]),
        "election": reverse("regional:election", args=[slug, pk]),
    }


def _votes(election: Election, user) -> list[dict]:
    """The votes of the person looking, each with the key that counts for it, if any.

    Once the election is closed these are read off the roll: who would have a vote today no
    longer matters, only whose keys were on it.
    """
    if not user.is_authenticated:
        return []
    if election.is_closed:
        mine = election.roll.filter(user=user, revoked_seq__isnull=True)
        return [
            {
                "slot": entry.slot,
                "name": entry.voter_name,
                "key": entry.public_key,
                "seq": entry.seq,
                "copy": False,
            }
            for entry in mine
        ]
    votes = []
    for slot in electorate.slots_of(election, user):
        entry = service.entry_of(election, slot)
        votes.append(
            {
                "slot": slot.key,
                "name": slot.name,
                "key": entry.public_key if entry else None,
                "seq": entry.seq if entry else None,
                "copy": bool(entry and KeyCopy.objects.filter(entry=entry).exists()),
            }
        )
    return votes


def page_data(election: Election, user) -> dict:
    """What the page's script needs: the election, and the votes of the person looking."""
    return {
        "election": str(election.uid),
        # Names the key in the browser's storage, so two voters sharing a browser keep apart.
        "voter": user.pk if user.is_authenticated else None,
        "title": election.title,
        "state": election.state,
        "urls": urls_for(election),
        "options": [{"id": option.pk, "label": option.label} for option in election.options.all()],
        "votes": _votes(election, user),
    }


def election_of(region, pk) -> Election:
    return get_object_or_404(
        Election.objects.select_related("region", "bylaws"), region=region, pk=pk
    )


class _ElectionMixin(RegionMixin):
    """A page of one election. People outside the region only ever see a closed one."""

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.election = None

    def get_election(self) -> Election:
        if self.election is None:
            self.election = election_of(self.region, self.kwargs["pk"])
            if not self.standing.participant and not self.election.is_closed:
                raise Http404
        return self.election


class NewView(RegionMixin, FormView):
    """A founder or chair calls an election or puts a motion to the board."""

    need = access.MANAGER
    template_name = "regional/election_new.html"
    form_class = CallForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "region": self.region}

    def form_valid(self, form):
        called = form.called()
        try:
            if called["kind"] == Election.Kind.MOTION:
                election = service.call_motion(
                    self.region,
                    title=form.cleaned_data["title"],
                    text=form.cleaned_data["text"],
                    user=self.request.user,
                )
            else:
                election = service.call_election(self.region, user=self.request.user, **called)
        except service.Refused as refused:
            form.add_error(None, refused.message)
            return self.form_invalid(form)
        messages.success(self.request, f"“{election.title}” is announced.")
        return redirect("regional:election", self.region.slug, election.pk)


class ElectionView(_ElectionMixin, TemplateView):
    need = access.PUBLIC
    template_name = "regional/election.html"

    def get_template_names(self):
        # The page's script enters the voter's key and then asks for the roll alone, so the
        # page and the message on it stay as they are.
        if self.request.GET.get("part") == "roll" and self.standing.participant:
            return ["regional/_election_roll.html"]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        election = self.get_election()
        member = self.standing.member
        options = list(election.options.select_related("member"))
        slots = electorate.slots(election)
        entries = list(election.roll.all()) if self.standing.participant else []
        keyed = {(entry.user_id, entry.team_id) for entry in entries if not entry.revoked_seq}
        context.update(
            election=election,
            token=token_for(election),
            who_votes=who_votes(election),
            options=options,
            option_choices=[(option.pk, option.label) for option in options],
            voters=len(slots),
            small=len(slots) < service.SMALL_ELECTION,
            min_ring=service.min_ring(election),
            roll=entries,
            without_key=[
                slot.name
                for slot in slots
                if (slot.user_id, slot.team.pk if slot.team else None) not in keyed
            ],
            page_data=page_data(election, self.request.user),
        )
        if election.kind == Election.Kind.MOTION:
            context["majority"] = bylaws_template.MAJORITIES[service.majority_needed(election)]
        if election.is_open:
            context["ballots_so_far"] = election.ballots.count()
        if election.is_closed:
            context.update(result_context(election, options))
        if member and election.state == Election.State.ANNOUNCED:
            mine = next((option for option in options if option.member_id == member.pk), None)
            context.update(
                my_candidacy=mine,
                standing_bar=electorate.standing_bar(election, member),
                stand_form=StandForm(initial={"statement": mine.statement if mine else ""}),
            )
        return context


def result_context(election: Election, options: list[Option]) -> dict:
    """The closed election's outcome, in the shape the result panel shows."""
    outcome = election.outcome
    counts = outcome.get("counts", {})
    rows = [
        {
            "option": option,
            "count": counts.get(str(option.pk), 0),
            "won": outcome.get("winner") == option.pk and outcome.get("decided"),
        }
        for option in options
    ]
    return {
        "outcome": outcome,
        "result_rows": rows,
        "stands": bool(outcome.get("decided") and outcome.get("valid")),
        "seat": election.seats.select_related("member").first(),
    }


class StandView(_ElectionMixin, View):
    """Stand as a candidate, change the statement, or withdraw; only before voting opens."""

    need = access.PARTICIPANT

    def post(self, request, *args, **kwargs):
        election = self.get_election()
        member = self.standing.member
        if member is None:
            raise Http404
        try:
            if "withdraw" in request.POST:
                service.withdraw(election, member)
                messages.success(request, "You no longer stand in this election.")
            else:
                form = StandForm(request.POST)
                if not form.is_valid():
                    messages.error(request, " ".join(form.errors["statement"]))
                else:
                    service.stand(election, member, form.cleaned_data["statement"])
                    messages.success(request, "You stand in this election.")
        except service.Refused as refused:
            messages.error(request, refused.message)
        return redirect("regional:election", self.region.slug, election.pk)


class _ManagerActionView(_ElectionMixin, View):
    """A founder or chair moves the election on. Refused when the page shown was out of date."""

    need = access.MANAGER
    done = ""

    def act(self, election: Election) -> None:
        raise NotImplementedError

    def post(self, request, *args, **kwargs):
        election = self.get_election()
        try:
            with transaction.atomic():
                current = Election.objects.select_for_update().get(pk=election.pk)
                check_token(current, request.POST.get("token"))
                self.act(current)
        except Stale as exc:
            messages.error(request, str(exc))
        except service.Refused as refused:
            messages.error(request, refused.message)
        else:
            messages.success(request, self.done)
        return redirect("regional:election", self.region.slug, election.pk)


class OpenView(_ManagerActionView):
    done = "Voting is open."

    def act(self, election):
        service.open_voting(election)


class CloseView(_ManagerActionView):
    done = "The election is closed and counted."

    def act(self, election):
        service.close(election)
