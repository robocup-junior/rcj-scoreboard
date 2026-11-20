"""Referee self-join: ``/join/`` takes a code, ``/join/<code>/`` signs the caller up.

A valid code is a credential, so only failed lookups count against the caller's IP:
a crowd of referees on the event's shared network never throttles itself, but guessing does.
"""

from functools import cached_property, lru_cache

import segno
from auditlog.models import LogEntry
from django import forms
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.safestring import SafeString, mark_safe
from django.views.generic import TemplateView, View
from django.views.generic.edit import FormView
from django_ratelimit.core import is_ratelimited

from core.archive import TournamentArchived, lock_tournament
from core.audit import created_changes, log_bulk
from core.default_roles import HOST_ADDED, chosen_roles, in_role_order, role_ticks
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import (
    JoinLink,
    PendingToast,
    Tournament,
    TournamentMembership,
    normalize_join_code,
)
from core.models_people import Person
from core.nav import safe_next_url
from core.ratelimit import client_ip
from core.roles import Cap
from core.volunteer_requests import record_application
from core.widgets import PickList
from soccer.models import Referee, RefereeLeagueEligibility
from soccer.models.referee import fill_availability_from_time_window

MISS_RATE = "20/h"
_RATELIMIT_GROUP = "core.join.miss"


@lru_cache(maxsize=128)
def qr_svg(url, *, title) -> SafeString:
    """An inline SVG QR code for ``url``, styled by ``.join-qr-svg``.

    ``title`` is its accessible name; a page can show more than one code, so say
    which link it is. Cached: a public tournament page draws the same code on every view.
    """
    qr = segno.make(url, error="m")
    # Safe: segno emits only path data for the modules plus the title, which it escapes.
    svg = qr.svg_inline(
        scale=4, border=4, light="#fff", omitsize=True, svgclass="join-qr-svg", title=title
    )
    return mark_safe(svg)


def join_link_context(request, link) -> dict:
    """Template context for one join link: its URL, QR code, code and preset roles."""
    url = request.build_absolute_uri(reverse("core:join_code", args=[link.code]))
    return {
        "link": link,
        "url": url,
        "entry_url": request.build_absolute_uri(reverse("core:join")),
        "code": link.code,
        "qr_svg": qr_svg(url, title=f"QR code for the join link {link.label}"),
        "roles": [role.label for role in in_role_order(link.roles.all())],
    }


def join_links(request, tournament, *, only_active=True) -> list[dict]:
    """The tournament's join links as template contexts (active ones unless told otherwise)."""
    links = tournament.join_links.prefetch_related("roles")
    if only_active:
        links = links.filter(active=True)
    return [join_link_context(request, link) for link in links]


class JoinCodeForm(forms.Form):
    code = forms.CharField(
        label="Join code",
        max_length=20,
        help_text="The 8-character code your organizer shared, e.g. 7KQ2M9XA.",
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocapitalize": "characters", "spellcheck": "false"}
        ),
    )

    def clean_code(self):
        code = normalize_join_code(self.cleaned_data["code"])
        if code is None:
            raise forms.ValidationError("A join code is 8 letters and digits.")
        return code


class JoinCodeEntryView(TemplateView):
    """``/join/?code=…`` hops to ``/join/<code>/``; without a code it shows the entry form."""

    template_name = "join/enter_code.html"

    def get(self, request, *args, **kwargs):
        form = JoinCodeForm(request.GET) if "code" in request.GET else JoinCodeForm()
        if form.is_bound and form.is_valid():
            return redirect("core:join_code", code=form.cleaned_data["code"])
        return self.render_to_response(self.get_context_data(form=form))


class JoinForm(forms.Form):
    first_name = forms.CharField(max_length=100)
    last_name = forms.CharField(max_length=100)
    leagues = forms.ModelMultipleChoiceField(
        queryset=None,
        widget=PickList,
        required=False,  # ``clean`` asks for one here or under "Want to referee"
        label="Can referee",
        help_text="Every league you are able to referee. The planner only gives you these.",
    )
    wanted_leagues = forms.ModelMultipleChoiceField(
        queryset=None,
        widget=PickList,
        required=False,
        label="Want to referee",
        help_text=(
            "Of those, the leagues you would prefer. Ticking one here also ticks it under "
            '"Can referee". The planner gives you these first and the others only when it has to.'
        ),
    )

    def __init__(self, *args, tournament, ask_referee=True, **kwargs):
        super().__init__(*args, **kwargs)
        leagues = tournament.leagues.order_by("order", "abbrev")
        if leagues.exists() and ask_referee:
            for name in ("leagues", "wanted_leagues"):
                self.fields[name].queryset = leagues
                # League.__str__ appends the tournament, which the page heading already names.
                self.fields[name].label_from_instance = lambda league: league.name
        else:
            del self.fields["leagues"]
            del self.fields["wanted_leagues"]

    def clean_wanted_leagues(self):
        """Wanting a league implies being able to: ``leagues`` then holds both (R32)."""
        wanted = list(self.cleaned_data.get("wanted_leagues") or [])
        can = list(self.cleaned_data.get("leagues") or [])
        self.cleaned_data["leagues"] = can + [league for league in wanted if league not in can]
        return wanted

    def clean(self):
        cleaned = super().clean()
        # Only the join form has both lists; the volunteer request form has its own rule.
        both = "leagues" in self.fields and "wanted_leagues" in self.fields
        if both and not self.errors and not cleaned.get("leagues"):
            self.add_error("leagues", "Pick at least one league you can or want to referee.")
        return cleaned


class JoinView(FormView):
    """``/join/<code>/``: a join link. Signing up sends a request, unless the link auto-approves.

    The request is decided like any volunteer request: hosts, committees and (if the tournament
    allows it) other volunteers and referees, each limited to the roles they may give. A link
    marked auto-approve skips that: the caller becomes a referee and gets the preset roles now.
    """

    template_name = "join/form.html"
    form_class = JoinForm

    def dispatch(self, request, *args, **kwargs):
        # Before any lookup, so a signed-out caller learns nothing about the code.
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        code = normalize_join_code(kwargs["code"])
        if code is not None and code != kwargs["code"]:
            return redirect("core:join_code", code=code)
        if self._is_limited(increment=False):
            return self._limited()
        if self.link is None:
            if self._is_limited(increment=True):  # this miss went over the limit
                return self._limited()
            return render(request, "join/invalid.html", status=404)
        if self.link.enlists_referee and self.existing_referee is not None:
            messages.info(request, f"You are already a referee in {self.tournament.name}.")
            return self._my_matches()
        pending = self.pending_request
        if pending is not None:
            return render(
                request,
                "join/requested.html",
                {"join_tournament": self.tournament, "link": pending.join_link},
            )
        return super().dispatch(request, *args, **kwargs)

    def _is_limited(self, *, increment):
        return is_ratelimited(
            self.request,
            group=_RATELIMIT_GROUP,
            key=client_ip,
            rate=MISS_RATE,
            increment=increment,
        )

    def _limited(self):
        return render(self.request, "join/invalid.html", {"rate_limited": True}, status=429)

    @cached_property
    def link(self) -> JoinLink | None:
        code = normalize_join_code(self.kwargs["code"])
        if code is None:
            return None
        return (
            JoinLink.objects.filter(code=code, active=True, tournament__is_archived=False)
            .select_related("tournament")
            .first()
        )

    @cached_property
    def tournament(self) -> Tournament | None:
        return self.link.tournament if self.link else None

    @cached_property
    def existing_referee(self) -> Referee | None:
        return self.tournament.referees.filter(user=self.request.user).first()

    @cached_property
    def pending_request(self) -> Person | None:
        """The caller's waiting application here, if any."""
        return (
            self.tournament.people.filter(user=self.request.user, status=Person.Status.APPLIED)
            .select_related("join_link")
            .first()
        )

    def _my_matches(self):
        return redirect("tournament:my_matches", slug=self.tournament.slug)

    def get_initial(self):
        user = self.request.user
        return {"first_name": user.first_name, "last_name": user.last_name}

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            # A link for Rescue or OnStage volunteers asks no "Can referee" (VA-04).
            "ask_referee": self.link.enlists_referee,
        }

    def get_context_data(self, **kwargs):
        # Not ``tournament``: that key draws the sidebar's tournament section, whose nav
        # counts only /t/<slug>/ pages fill, and a join code may open a private tournament.
        return super().get_context_data(join_tournament=self.tournament, link=self.link, **kwargs)

    def form_valid(self, form):
        user, link, tournament = self.request.user, self.link, self.tournament
        data = form.cleaned_data
        can = list(data.get("leagues", []))
        wanted = list(data.get("wanted_leagues", []))
        try:
            with transaction.atomic():
                # Re-checks the archive on the locked row: a tournament archived since the
                # code was looked up takes no new referees.
                lock_tournament(tournament.pk)
                if link.approves_at_once:
                    referee = self._join_at_once(data, can, wanted)
                    notify_hosts(
                        tournament,
                        f"{data['first_name']} {data['last_name']} joined {tournament.name} "
                        + ("as a referee." if referee else "as a volunteer."),
                        exclude=user,
                    )
                elif tournament.people.filter(user=user, status=Person.Status.APPLIED).exists():
                    # A double submit: the first POST already left the application.
                    return redirect("core:join_code", code=link.code)
                else:
                    applicant = self._ask(data, can, wanted)
                    if applicant.status == Person.Status.APPROVED:
                        # Already a volunteer: nothing waits, so the link's sports apply now;
                        # its roles do not (organizers give roles).
                        applicant.set_disciplines(
                            [*applicant.discipline_list, *link.join_disciplines]
                        )
                        applicant.save(update_fields=["league_type", "disciplines"])
                    else:
                        notify_hosts(
                            tournament,
                            f"{applicant.full_name} asked to join {tournament.name} "
                            f"through the link {link.label!r}.",
                            exclude=user,
                        )
        except TournamentArchived:
            return render(self.request, "join/invalid.html", status=404)
        except IntegrityError:
            # A double submit: the first POST already linked this account. Any other clash
            # rolled the join back, so my-matches would 404 on a private tournament.
            if link.enlists_referee and tournament.referees.filter(user=user).exists():
                return self._my_matches()
            raise
        if link.approves_at_once:
            if link.enlists_referee:
                messages.success(self.request, f"You joined {tournament.name} as a referee.")
                return self._my_matches()
            messages.success(self.request, f"You joined {tournament.name} as a volunteer.")
            return redirect("tournament:dashboard", slug=tournament.slug)
        if applicant.status == Person.Status.APPROVED:
            messages.info(
                self.request,
                f"You are already a volunteer at {tournament.name}. Your details were updated.",
            )
            return redirect("tournament:dashboard", slug=tournament.slug)
        messages.success(self.request, "Request sent. You will get an email once it is decided.")
        return redirect("core:join_code", code=link.code)

    def _ask(self, data, can, wanted) -> Person:
        """The application a person who joined through a link leaves for the approvers: the
        wanted leagues ranked before the ones they only can referee."""
        return record_application(
            self.tournament,
            self.request.user,
            first_name=data["first_name"],
            last_name=data["last_name"],
            leagues=[*wanted, *(league for league in can if league not in wanted)],
            wants_referee=self.link.enlists_referee,
            join_link=self.link,
        )

    def _join_at_once(self, data, can, wanted) -> Referee | None:
        """Auto-approve: volunteer, optional referee and preset roles, with no approver."""
        # Imported here: volunteer_request imports this module.
        from core.views.volunteer_request import approve_without_decider

        user, link = self.request.user, self.link
        referee = None
        if link.enlists_referee:
            referee = enlist_referee(
                self.tournament,
                user,
                first_name=data["first_name"],
                last_name=data["last_name"],
                leagues=can,
                wanted=wanted,
            )
        approve_without_decider(
            self.request,
            link,
            data["first_name"],
            data["last_name"],
            can,
            wanted,
            referee=referee is not None,
        )
        return referee


def enlist_referee(
    tournament, user, *, first_name, last_name, leagues, wanted=None, actor=None
) -> Referee:
    """Make ``user`` an active referee of ``tournament`` who can referee ``leagues``.

    ``wanted`` are the leagues they also want to referee (R32); None means all of them.
    The linked referee row is what lets them see their matches (``is_linked_referee``);
    they also get availability from the leagues' time windows. Call it inside the caller's
    transaction; raises ``IntegrityError`` if ``user`` already referees there.
    """
    referee = Referee.objects.create(
        tournament=tournament, user=user, first_name=first_name, last_name=last_name, active=True
    )
    leagues = list(leagues)
    wanted_ids = None if wanted is None else {league.pk for league in wanted}
    eligibilities = RefereeLeagueEligibility.objects.bulk_create(
        RefereeLeagueEligibility(
            referee=referee, league=league, wants=wanted_ids is None or league.pk in wanted_ids
        )
        for league in leagues
    )
    log_bulk(
        eligibilities,
        action=LogEntry.Action.CREATE,
        actor=actor or user,
        changes_for=created_changes,
    )
    fill_availability_from_time_window(referee, leagues, actor=actor or user)
    return referee


def notify_hosts(tournament, text, *, exclude) -> None:
    """Toast ``text`` to the tournament's active hosts, except the ``exclude`` user."""
    hosts = tournament.memberships.filter(
        role=TournamentMembership.Role.HOST, user__is_active=True
    ).exclude(user=exclude)
    PendingToast.objects.bulk_create(
        PendingToast(recipient_id=user_id, level=PendingToast.Level.INFO, text=text)
        for user_id in hosts.values_list("user_id", flat=True)
    )


class JoinLinkActionView(CapabilityRequiredMixin, View):
    """POST ``action=create|save|deactivate|recreate|disable|enable``: hosts manage the tournament's join links.

    ``create`` and ``save`` take a ``label``, the ticked ``roles`` and ``auto_approve``; the roles
    are clamped like any role tick list (never host). ``deactivate`` ends a link for good (the code is
    kept); only ``recreate`` makes it work again, under a new code.
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            with transaction.atomic():
                # Under the row lock, so an archive that committed since dispatch refuses.
                self.tournament = lock_tournament(self.tournament.pk)
                return self._apply(request)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)

    def _back(self, request):
        # The Users & roles panel (and the setup wizard) send ``next`` to come back to.
        return redirect(
            safe_next_url(request)
            or reverse("tournament:referee_list", kwargs={"slug": self.tournament.slug})
        )

    def _fields(self, request) -> dict | None:
        label = (request.POST.get("label") or "").strip()[:100]
        if not label:
            messages.error(request, "Give the join link a label, e.g. Referees.")
            return None
        fields = {"label": label, "auto_approve": request.POST.get("auto_approve") == "on"}
        # A post that carried no tick list (a stale form, a script) leaves the roles as they are.
        if "roles_shown" in request.POST or "roles" in request.POST:
            fields["roles"] = chosen_roles(
                request.POST.getlist("roles"), self.tournament, request.user
            )
        return fields

    def _apply(self, request):
        tournament = self.tournament
        action = request.POST.get("action")
        if "pk" not in self.kwargs:  # the collection URL only creates
            if action == "create":
                fields = self._fields(request)
                if fields is not None:
                    link = JoinLink.create_for(tournament, created_by=request.user, **fields)
                    messages.success(request, f"Join link {link.label!r} created.")
            return self._back(request)
        link = get_object_or_404(tournament.join_links, pk=self.kwargs["pk"])
        if action == "save":
            fields = self._fields(request)
            if fields is not None:
                roles = fields.pop("roles", None)
                for key, value in fields.items():
                    setattr(link, key, value)
                link.save(update_fields=list(fields))
                if roles is not None:
                    # The tick list shows the permission roles; a role without one stays.
                    link.roles.set([*link.roles.filter(permission=""), *roles])
                messages.success(request, f"Join link {link.label!r} saved.")
        elif action == "deactivate" and not link.is_revoked:
            link.deactivate()
            messages.success(
                request,
                f"The link and QR code of {link.label!r} stop working for good. People who "
                "already joined keep their roles.",
            )
        elif action == "recreate" and link.is_revoked:
            link.recreate()
            messages.success(request, f"{link.label!r} has a new code and is on again.")
        elif action == "disable" and link.active:
            link.active = False
            link.save(update_fields=["active"])
            messages.success(
                request, f"Join link {link.label!r} turned off. Its link and QR code stop working."
            )
        elif action == "enable" and not link.active and not link.is_revoked:
            link.active = True
            link.save(update_fields=["active"])
            messages.success(request, f"Join link {link.label!r} turned on.")
        return self._back(request)


def link_role_ticks(tournament, actor, link=None, *, allowed=None):
    """The tick list for a join link form: the link's roles, or the tournament default.

    ``allowed`` is ``assignable_keys(actor, tournament)`` when the caller builds many lists."""
    ticked = None if link is None else [role.permission for role in link.roles.all()]
    return role_ticks(tournament, actor, ticked=ticked, added_by=HOST_ADDED, allowed=allowed)
