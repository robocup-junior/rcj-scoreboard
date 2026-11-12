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
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.safestring import SafeString, mark_safe
from django.views.generic import TemplateView, View
from django.views.generic.edit import FormView
from django_ratelimit.core import is_ratelimited

from core.archive import TournamentArchived, lock_tournament
from core.audit import created_changes, log_bulk
from core.mixins import CapabilityRequiredMixin, archived_response
from core.models import PendingToast, Tournament, TournamentMembership, normalize_join_code
from core.nav import safe_next_url
from core.ratelimit import client_ip
from core.roles import Cap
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


def join_link(request, tournament) -> dict | None:
    """Template context for the join URL, its QR code and the code; None while joining is off."""
    if not tournament.join_code:
        return None
    url = request.build_absolute_uri(reverse("core:join_code", args=[tournament.join_code]))
    return {
        "url": url,
        "entry_url": request.build_absolute_uri(reverse("core:join")),
        "code": tournament.join_code,
        "qr_svg": qr_svg(url, title="QR code for the referee join link"),
    }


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
        widget=forms.CheckboxSelectMultiple,
        help_text="The leagues you can referee.",
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        leagues = tournament.leagues.order_by("order", "abbrev")
        if leagues.exists():
            self.fields["leagues"].queryset = leagues
            # League.__str__ appends the tournament, which the page heading already names.
            self.fields["leagues"].label_from_instance = lambda league: league.name
        else:
            del self.fields["leagues"]


class JoinView(FormView):
    """Sign the logged-in caller up as an active referee of the code's tournament."""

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
        if self.tournament is None:
            if self._is_limited(increment=True):  # this miss went over the limit
                return self._limited()
            return render(request, "join/invalid.html", status=404)
        if self.existing_referee is not None:
            messages.info(request, f"You are already a referee in {self.tournament.name}.")
            return self._my_matches()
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
    def tournament(self) -> Tournament | None:
        code = normalize_join_code(self.kwargs["code"])
        if code is None:
            return None
        return Tournament.objects.filter(join_code=code, is_archived=False).first()

    @cached_property
    def existing_referee(self) -> Referee | None:
        return self.tournament.referees.filter(user=self.request.user).first()

    def _my_matches(self):
        return redirect("tournament:my_matches", slug=self.tournament.slug)

    def get_initial(self):
        user = self.request.user
        return {"first_name": user.first_name, "last_name": user.last_name}

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_context_data(self, **kwargs):
        # Not ``tournament``: that key draws the sidebar's tournament section, whose nav
        # counts only /t/<slug>/ pages fill, and a join code may open a private tournament.
        return super().get_context_data(join_tournament=self.tournament, **kwargs)

    def form_valid(self, form):
        user, tournament = self.request.user, self.tournament
        data = form.cleaned_data
        try:
            with transaction.atomic():
                # Re-checks the archive on the locked row: a tournament archived since the
                # code was looked up takes no new referees.
                lock_tournament(tournament.pk)
                referee = enlist_referee(
                    tournament,
                    user,
                    first_name=data["first_name"],
                    last_name=data["last_name"],
                    leagues=data.get("leagues", []),
                )
                notify_hosts(
                    tournament,
                    f"{referee.first_name} {referee.last_name} joined {tournament.name} "
                    "as a referee.",
                    exclude=user,
                )
        except TournamentArchived:
            return render(self.request, "join/invalid.html", status=404)
        except IntegrityError:
            # A double submit: the first POST already linked this account. Any other
            # clash rolled the join back, so my-matches would 404 on a private tournament.
            if tournament.referees.filter(user=user).exists():
                return self._my_matches()
            raise
        messages.success(self.request, f"You joined {tournament.name} as a referee.")
        return self._my_matches()


def enlist_referee(tournament, user, *, first_name, last_name, leagues, actor=None) -> Referee:
    """Make ``user`` an active referee of ``tournament`` who may referee ``leagues``.

    The linked referee row is what lets them see their matches (``is_linked_referee``);
    they also get availability from the leagues' time windows. Call it inside the caller's
    transaction; raises ``IntegrityError`` if ``user`` already referees there.
    """
    referee = Referee.objects.create(
        tournament=tournament, user=user, first_name=first_name, last_name=last_name, active=True
    )
    leagues = list(leagues)
    eligibilities = RefereeLeagueEligibility.objects.bulk_create(
        RefereeLeagueEligibility(referee=referee, league=league) for league in leagues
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


class JoinCodeActionView(CapabilityRequiredMixin, View):
    """POST ``action=enable|rotate|disable`` for the tournament's join code."""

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

    def _apply(self, request):
        tournament = self.tournament
        action = request.POST.get("action")
        if action == "rotate" or (action == "enable" and not tournament.join_code):
            was_enabled = bool(tournament.join_code)
            tournament.rotate_join_code()
            messages.success(
                request,
                "New join link created. The old link and QR code no longer work."
                if was_enabled
                else "Join link enabled.",
            )
        elif action == "disable" and tournament.join_code:
            tournament.disable_join()
            messages.success(request, "Join link disabled. The link and QR code no longer work.")
        # The Users & roles panel (and the setup wizard) send ``next`` to come back to.
        return redirect(
            safe_next_url(request)
            or reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
        )
