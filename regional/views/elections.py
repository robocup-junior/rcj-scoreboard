"""A region's votes: calling them, the page of one, standing and endorsing, casting an open
vote, opening and closing."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.text import get_text_list
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from regional import access, electorate, endorsements, leagues
from regional.ballot import open_vote, service
from regional.bylaws import template as bylaws_template
from regional.forms.elections import CallForm, StandForm, how_votes_are_cast
from regional.models import Election, KeyCopy, Member, Option, Region
from regional.views.base import OpenRegionMixin, RegionMixin

_WHO_VOTES = {
    Election.Kind.LEAGUE_REP: (
        "Every confirmed {league} team of a confirmed institution has one vote, cast by its mentor."
    ),
    Election.Kind.CHAIR: "Every {branch} board member has one vote.",
    Election.Kind.MOTION: "Every board member has one vote.",
}
#: What fixing the list of voters means for those who come later, by kind of vote.
_LATER = {
    Election.Kind.LEAGUE_REP: "A team that is confirmed later does not vote in this election.",
    Election.Kind.CHAIR: (
        "A board member whose seat starts later does not vote in this election, and one whose "
        "seat ends during it still does."
    ),
    Election.Kind.MOTION: (
        "A board member whose seat starts later does not vote on this motion, and one whose "
        "seat ends during the vote still does."
    ),
}
#: Above this many votes the question before opening gives their number, not their names.
NAMED_VOTERS = 8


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


def lateness(election: Election, entry) -> dict:
    """What a voter is told about a key that came after voting opened: ``late``, and how many
    ballots were in the box before it (none of them can be this key's)."""
    late = bool(entry and entry.late)
    return {"late": late, "earlier": service.cast_before(election, entry) if late else 0}


def _votes(election: Election, user) -> list[dict]:
    """The votes of the person looking, each with the key that counts for it, if any.

    Once the election is closed these are read off the roll: only whose keys were on it
    matters then.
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
    for slot in service.slots_of(election, user):
        entry = service.entry_of(election, slot)
        votes.append(
            {
                "slot": slot.key,
                "name": slot.name,
                "key": entry.public_key if entry else None,
                "seq": entry.seq if entry else None,
                "copy": bool(entry and KeyCopy.objects.filter(entry=entry).exists()),
                **lateness(election, entry),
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


def shown_to(election: Election, standing, user) -> bool:
    """Whether the person looking may see this vote's page.

    People of the region see every vote. Everybody else sees a closed one. An election of
    people is also shown to anybody with an account while it runs, because anybody with an
    account may endorse a candidate; a motion of the board is not.
    """
    if standing.participant or election.is_closed:
        return True
    return user.is_authenticated and election.kind != Election.Kind.MOTION


class _OneElection:
    """Loads the election of a page whose region and standing are set."""

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.election = None

    def get_election(self) -> Election:
        if self.election is None:
            self.election = election_of(self.region, self.kwargs["pk"])
            if not shown_to(self.election, self.standing, self.request.user):
                raise Http404
        return self.election


class _ElectionMixin(_OneElection, RegionMixin):
    """What somebody does in one election, by the circle of the region it asks for."""


class ElectionPageMixin:
    """The gate of a vote's own page.

    Signed out: what the region shows the public (``access.PUBLIC``). Signed in: every region
    that was not declined, because anybody with an account may endorse a candidate. Which
    votes of the region the person then sees is ``shown_to``.
    """

    def dispatch(self, request, *args, **kwargs):
        self.region = get_object_or_404(Region, slug=kwargs["slug"])
        self.standing = access.standing(self.region, request.user)
        signed_in = request.user.is_authenticated
        if not self.standing.allows(access.PUBLIC, self.region) and (
            not signed_in or self.region.state == Region.State.DECLINED
        ):
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(region=self.region, standing=self.standing, **kwargs)


class NewView(RegionMixin, FormView):
    """A founder or chair calls one vote or several at once."""

    need = access.MANAGER
    template_name = "regional/election_new.html"
    form_class = CallForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "region": self.region}

    def get_context_data(self, **kwargs):
        return super().get_context_data(how_cast=how_votes_are_cast(self.region), **kwargs)

    def form_valid(self, form):
        elections, motion = form.called()
        try:
            called = service.call_votes(
                self.region, user=self.request.user, elections=elections, motion=motion
            )
        except service.Refused as refused:
            form.add_error(None, refused.message)
            return self.form_invalid(form)
        if len(called) == 1:
            messages.success(self.request, f"“{called[0].title}” is announced.")
            return redirect("regional:election", self.region.slug, called[0].pk)
        messages.success(self.request, f"{len(called)} votes are announced.")
        return redirect("regional:region", self.region.slug)


def opening_question(election: Election, slots: list, keyed: int) -> str:
    """What a manager is asked before voting opens: who the voters will be, for good."""
    count = len(slots)
    votes = "1 vote" if count == 1 else f"{count} votes"
    parts = [f"Open voting on “{election.title}”?"]
    if 0 < count <= NAMED_VOTERS:
        names = get_text_list([slot.name for slot in slots], "and")
        parts.append(f"The list of voters is fixed from now on: {names}, {votes}.")
    else:
        parts.append(f"The list of voters is fixed from now on: {votes}.")
    parts.append(_LATER[election.kind])
    if not election.is_secret:
        parts.append("Every vote is shown with the voter's name and written to the log.")
    elif keyed < count:
        parts.append(
            f"{keyed} of the {count} {'has' if keyed == 1 else 'have'} entered a key. The "
            "others can still enter one while the vote is open. Such a ballot may then be "
            "traced, and the voter is warned."
        )
    if election.kind != Election.Kind.MOTION:
        parts.append("Nobody can stand or withdraw after this.")
    return " ".join(parts)


def voter_rows(election: Election, entries: list) -> list[dict]:
    """The fixed voters of a secret ballot, each with who casts the vote and the key that
    counts for it now, if any."""
    current = {entry.voter_id: entry for entry in entries if entry.revoked_seq is None}
    return [
        {"voter": voter, "cast_by": Member(user=voter.user).name, "entry": current.get(voter.pk)}
        for voter in election.voters.select_related("user__regional_profile")
    ]


class ElectionView(_OneElection, ElectionPageMixin, TemplateView):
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
        user = self.request.user
        options = list(election.options.select_related("member__user__regional_profile"))
        slots = service.slots(election)
        context.update(
            election=election,
            token=token_for(election),
            who_votes=who_votes(election),
            options=options,
            voters=len(slots),
            together=[
                other
                for other in self.region.elections.filter(announcement=election.announcement)
                if other.pk != election.pk and shown_to(other, self.standing, user)
            ],
        )
        if election.kind == Election.Kind.MOTION:
            context["majority"] = bylaws_template.MAJORITIES[service.majority_needed(election)]
        else:
            context.update(self._candidates(election, options))
        if election.is_secret:
            context.update(self._secret(election, slots, options))
        elif election.state != Election.State.ANNOUNCED:
            context.update(self._open(election, options))
        if election.state == Election.State.ANNOUNCED and self.standing.manager:
            keyed = len(slots) - len(context.get("without_key", ()))
            context["opening"] = opening_question(election, slots, keyed)
        if election.is_closed:
            context.update(result_context(election, options))
        return context

    def _candidates(self, election: Election, options: list[Option]) -> dict:
        """The candidates with their endorsements, and whether the person looking may stand."""
        user = self.request.user
        endorsed = endorsements.listed(election)
        for option in options:
            option.endorsers = endorsed.get(option.pk, [])
            option.endorsed_by_me = any(row.user_id == user.pk for row in option.endorsers)
            option.is_mine = option.member.user_id == user.pk
        found = {
            "can_endorse": user.is_authenticated and election.state == Election.State.ANNOUNCED,
            # The file is served by the region's own gate, which may be narrower than this page's.
            "show_pictures": self.standing.allows(access.PUBLIC, self.region),
        }
        if user.is_authenticated and election.state == Election.State.ANNOUNCED:
            member = self.standing.member
            mine = next((option for option in options if option.is_mine), None)
            found.update(
                my_candidacy=mine,
                # Somebody without a part in the region is asked about as a member of none.
                standing_bar=electorate.standing_bar(election, member or Member(user=user)),
                stand_form=StandForm(initial={"statement": mine.statement if mine else ""}),
            )
        return found

    def _secret(self, election: Election, slots: list, options: list[Option]) -> dict:
        """The viewer's own votes and keys, and for people of the region the voters and the
        roll."""
        user = self.request.user
        participant = self.standing.participant
        entries = list(election.roll.all()) if participant else []
        keyed = {(entry.user_id, entry.team_id) for entry in entries if not entry.revoked_seq}
        without_key = [
            slot.name
            for slot in slots
            if (slot.user_id, slot.team.pk if slot.team else None) not in keyed
        ]
        data = page_data(election, user)
        mine = {slot.key: slot for slot in slots if slot.user_id == user.pk}
        for vote in data["votes"]:
            if vote["slot"] in mine:
                ordered = service.ballot_order(election, mine[vote["slot"]], options)
                vote["choices"] = [(option.pk, option.label) for option in ordered]
        found = {
            "small": len(slots) < service.SMALL_ELECTION,
            "min_ring": service.min_ring(election),
            "roll": entries,
            "without_key": without_key,
            "page_data": data,
        }
        if participant and election.state != Election.State.ANNOUNCED:
            found["voter_rows"] = voter_rows(election, entries)
        if election.is_open:
            found["ballots_so_far"] = election.ballots.count()
        return found

    def _open(self, election: Election, options: list[Option]) -> dict:
        """Who voted how, and the votes the person looking has still to cast."""
        user = self.request.user
        voters = open_vote.votes(election)
        mine = [voter for voter in voters if voter.user_id == user.pk]
        for voter in mine:
            voter.choices = service.ballot_order(election, voter, options)
        return {
            "open_votes": voters,
            "my_open_votes": mine,
            "cast_so_far": sum(1 for voter in voters if voter.vote),
        }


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


def _posted_option(election: Election, request) -> Option:
    """The option of ``election`` a form names in its ``option`` field."""
    try:
        pk = int(request.POST.get("option", ""))
    except ValueError:
        raise Http404 from None
    return get_object_or_404(election.options.select_related("election", "member"), pk=pk)


class StandView(_ElectionMixin, View):
    """Stand as a candidate, change the statement, or withdraw; only before voting opens.
    The election's rules decide who may: a candidacy they bar is refused, and nobody overrules
    them."""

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


class EndorseView(_OneElection, OpenRegionMixin, View):
    """Endorse a candidate, or take the endorsement back. Open to anybody with an account."""

    def post(self, request, *args, **kwargs):
        election = self.get_election()
        option = _posted_option(election, request)
        try:
            if "take_back" in request.POST:
                endorsements.take_back(option, request.user)
                messages.success(request, f"You no longer endorse {option.label}.")
            else:
                endorsements.endorse(option, request.user)
                messages.success(request, f"You endorse {option.label}.")
        except service.Refused as refused:
            messages.error(request, refused.message)
        return redirect("regional:election", self.region.slug, election.pk)


class VoteView(_ElectionMixin, View):
    """Cast a vote in an open vote. A secret ballot never comes this way: it is signed in the
    browser and sent to the ballot box without the voter's sign-in."""

    need = access.PARTICIPANT

    def post(self, request, *args, **kwargs):
        election = self.get_election()
        option = _posted_option(election, request)
        try:
            vote = open_vote.cast(election, request.user, request.POST.get("slot", ""), option)
        except service.Refused as refused:
            if refused.status == 404:
                raise Http404 from None
            messages.error(request, refused.message)
        else:
            messages.success(request, f"Your vote is cast: {vote.option.label}.")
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
    done = "Voting is open. The list of voters is fixed."

    def act(self, election):
        service.open_voting(election)


class CloseView(_ManagerActionView):
    done = "The election is closed and counted."

    def act(self, election):
        service.close(election)
