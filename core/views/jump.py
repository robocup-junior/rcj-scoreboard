"""The top-bar number and code lookup shared by soccer results and Rescue judging."""

from django.contrib import messages
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.views.generic import View

from core.mixins import RoleRequiredMixin
from core.people.service import JUDGE
from core.roles import Cap, Sport
from core.scopes import leagues_for
from core.web.nav import safe_next_url
from rescue.models import RUN_STAGE_TYPES, RescueRun
from soccer.match_numbers import find_match, parse_number


class JumpView(RoleRequiredMixin, View):
    """Keep the original soccer URL for bookmarks and the results grid's POST."""

    allow_when_archived = True  # Lookup and redirect only.

    def has_required_role(self, user, tournament):
        self.soccer = Cap.RESULTS_ENTER in self.staff.caps(sport=Sport.SOCCER)
        self.rescue = Cap.RESULTS_ENTER in self.staff.caps(sport=Sport.RESCUE)
        self.judge = JUDGE in self.staff.grants
        return self.soccer or self.rescue or self.judge

    def _run_url(self, ref):
        runs = RescueRun.objects.filter(
            stage__league__tournament=self.tournament,
            stage__stage_type__in=RUN_STAGE_TYPES,
        ).select_related("stage__league")
        number = parse_number(ref)
        runs = runs.filter(number=number) if number is not None else runs.filter(code=ref.upper())
        # Like JudgeRunViewBase: results access in the run's league, or (with the judge role)
        # a seat on the run. Anything else is "no run", not the judge page's 403.
        allowed = Q(
            stage__league__in=leagues_for(
                self.request.user, self.tournament, Cap.RESULTS_ENTER, Sport.RESCUE
            )
        )
        if self.judge:
            allowed |= Q(people__user=self.request.user, people__role=JUDGE)
        run = runs.filter(allowed).distinct().first()
        if not run:
            return None
        stage = run.stage
        return self.url(
            f"rescue:stage_run_judge_{stage.stage_type}",
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            run_pk=run.pk,
        )

    def get(self, request, *args, **kwargs):
        return self._jump(request, request.GET)

    def post(self, request, *args, **kwargs):
        return self._jump(request, request.POST)

    def _jump(self, request, params):
        ref = (params.get("number") or params.get("code") or "").strip()
        popup = params.get("popup") == "1"
        if ref and (self.rescue or self.judge) and (url := self._run_url(ref)):
            return JsonResponse({"run": url}) if popup else redirect(url)
        if self.soccer and ref:
            match = find_match(self.tournament, ref)
            if match and match.number is not None:
                if popup:
                    return redirect(self.url("soccer:match_entry_row", ref=match.number))
                return redirect(self.url("soccer:match_edit", number=match.number))
        if popup:
            raise Http404
        kind = "match" if self.soccer else "run"
        if (
            self.soccer
            and (self.rescue or self.judge)
            and self.tournament.leagues.filter(league_type=Sport.RESCUE).exists()
        ):
            kind = "match or run"
        if not ref:
            messages.error(request, f"Enter a {kind} number.")
        else:
            messages.error(request, f"There is no {kind} {ref} in this tournament.")
        fallback = "soccer:results_entry" if self.soccer else "tournament:dashboard"
        return redirect(safe_next_url(request) or self.url(fallback))
