"""The Interviews page of the organizers (``Cap.INTERVIEWS_CONFIGURE``): the Interviews tab (a
collapsible card per league listing its interviews), the Status tab, adding and deleting a league's interviews, and the scope every
organizer page shares. ``?sport=`` keeps one sport's leagues and its sidebar entry."""

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from core.mixins import TournamentLockedPostMixin
from core.models import Team
from core.roles import Cap
from core.web.sport_tabs import (
    SportScopeMixin,
    SportTabMixin,
    resolve_league_filter,
    sports_holding,
)
from documents.rubric import points_line
from documents.scoring import document_max_points
from inspection.nav import HUB_SPORTS
from interviews.models import Interview, InterviewAssignment, InterviewTemplate
from interviews.nav import INTERVIEW_TABS, STATUS_LIST
from interviews.status import counting_scores_by_interview, team_rows


class InterviewsScopeMixin(SportScopeMixin):
    """The capability and ``?sport=`` every organizer page shares. The caller must configure
    interviews in a sport with interviews (and in ``?sport=`` when given)."""

    required_caps = Cap.INTERVIEWS_CONFIGURE
    allowed_sports = HUB_SPORTS

    def has_required_role(self, user, tournament) -> bool:
        sports = self.configured_sports()
        return bool(sports) and (not self.sport or self.sport in sports)

    def configured_sports(self) -> list[str]:
        """The interview sports the caller configures interviews in."""
        return sports_holding(self.staff, (Cap.INTERVIEWS_CONFIGURE,), HUB_SPORTS)

    def interview(self, pk) -> Interview:
        """The interview ``pk`` of a league the caller configures (else 404)."""
        return get_object_or_404(
            Interview.objects.select_related("league", "template"),
            pk=pk,
            league__in=self.leagues(all_sports=True),
        )

    def url(self, name, **kwargs) -> str:
        """The organizer page ``name`` of this tournament, keeping ``?sport=``."""
        return reverse(name, kwargs={"slug": self.tournament.slug, **kwargs}) + self.sport_query()


class InterviewsTabMixin(InterviewsScopeMixin, SportTabMixin):
    """The tab bar every tab of the Interviews page shares."""

    tabs = INTERVIEW_TABS
    active_tab = "interviews"


def templates_for(league):
    """The tournament's templates offered in ``league``: everyone's and its sport's."""
    return InterviewTemplate.objects.filter(
        tournament_id=league.tournament_id, audience__in=["", league.league_type]
    )


class HubView(InterviewsTabMixin, TemplateView):
    """The Interviews tab: a card per league listing its interviews (settings, rubric points,
    how far the scoring is) and "Add interview" (empty or from a template)."""

    template_name = "interviews/hub.html"
    http_method_names = ["get", "head", "options"]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.leagues()
        interviews = list(
            Interview.objects.filter(league__in=leagues)
            .select_related("league", "template")
            .prefetch_related("review_blocks__questions")
            .order_by("pk")
        )
        team_counts = dict(
            Team.objects.filter(league__in=leagues)
            .values_list("league_id")
            .annotate(n=Count("pk"))
            .order_by()
        )
        done_counts = counting_scores_by_interview(interviews)
        all_templates = list(InterviewTemplate.objects.filter(tournament=self.tournament))
        by_league: dict[int, list] = {}
        for interview in interviews:
            done = done_counts.get(interview.pk, 0)
            expected = team_counts.get(interview.league_id, 0) * interview.interviewers_per_team
            maximum = document_max_points(interview)
            by_league.setdefault(interview.league_id, []).append(
                {
                    "interview": interview,
                    "done": done,
                    "expected": expected,
                    "points": points_line(maximum) if maximum else "",
                    "edit_url": self.url("interviews:interview_edit", pk=interview.pk),
                }
            )
        rows = [
            {
                "league": league,
                "items": by_league.get(league.pk, []),
                "template_choices": [
                    ("", _("An empty interview")),
                    *(
                        (t.pk, _("From template: %(name)s") % {"name": t.name})
                        for t in all_templates
                        if t.audience in ("", league.league_type)
                    ),
                ],
            }
            for league in leagues
        ]
        ctx.update(
            rows=rows,
            add_url=self.url("interviews:interview_add"),
            templates_url=self.url("interviews:templates"),
            # An organizer who also interviews: the sidebar hides My interviews for a sport
            # they configure, so the page links it.
            my_interviews_url=reverse(
                "interviews:my_interviews", kwargs={"slug": self.tournament.slug}
            )
            if InterviewAssignment.objects.filter(
                interviewer=self.request.user, interview__league__tournament=self.tournament
            ).exists()
            else "",
        )
        return ctx


class InterviewDeleteView(TournamentLockedPostMixin, InterviewsScopeMixin, View):
    """Delete one of a league's interviews with its rubric, assignments and scores."""

    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        interview = self.interview(self.kwargs["pk"])
        league = interview.league
        interview.delete()
        messages.success(
            request,
            _("Deleted %(name)s of %(league)s.")
            % {"name": interview.name, "league": league.abbrev},
        )
        return redirect(self.url("interviews:hub") + f"#league-{league.pk}")


def interview_slots(leagues, *prefetch) -> list[tuple]:
    """``(league, interview)`` per interview of ``leagues``, in league order; ``(league, None)``
    for a league without one. ``prefetch``: what to read along with the interviews."""
    by_league: dict[int, list] = {}
    interviews = Interview.objects.filter(league__in=leagues).order_by("pk")
    for interview in interviews.prefetch_related(*prefetch):
        by_league.setdefault(interview.league_id, []).append(interview)
    return [(lg, i) for lg in leagues for i in by_league.get(lg.pk) or [None]]


def _picked_names(raw: str, names: list[str]) -> list[str] | None:
    """The names in ``raw``, the comma list the pick list sends. Names are taken whole, longest
    first, so a name with a comma ("Talk, part 2") does not also pick its pieces."""
    rest, picked = f",{raw},", set()
    for name in sorted(names, key=len, reverse=True):
        if f",{name}," in rest:
            picked.add(name)
            rest = rest.replace(f",{name},", ",", 1)
    return [n for n in names if n in picked] or None


class LeagueFilterMixin:
    """The saved League filter of a tab (one per sport): ``filtered_leagues()`` are the
    leagues it keeps, ``filter_context`` the bar. With ``interview_filter`` it also has the
    Interview pick list: interview names (one name may stand for interviews of several leagues)."""

    list_key = ""
    noun = "team"
    interview_filter = False

    @cached_property
    def interview_names(self) -> list[str]:
        if not self.interview_filter:
            return []
        return sorted(
            set(Interview.objects.filter(league__in=self.leagues()).values_list("name", flat=True))
        )

    def filtered(self):
        leagues = self.leagues()
        names = self.interview_names
        lf = resolve_league_filter(
            self.request,
            self.tournament,
            list_key=self.list_key,
            leagues=leagues,
            sport=self.sport,
            extra_fields={"interview": lambda raw: _picked_names(raw, names)},
            extra_multi=("interview",),
        )
        self._league_filter = lf
        return leagues, lf.leagues, lf.spec, lf.state

    def card_shown(self, state, shown, league, interview) -> bool:
        """Whether the card of ``interview`` (None: a league without one) passes the filters."""
        chosen = state.values.get("interview")
        return league in shown and (not chosen or (interview and interview.name in chosen))

    def filter_context(self, leagues, spec, state, *, shown, total):
        names = self.interview_names
        return {
            **self._league_filter.context(
                shown=shown,
                total=total,
                noun=self.noun,
                choices=(("interview", _("Interview"), {n: n for n in names}),),
            ),
            "interview_choices": [(n, n) for n in names],
            "selected_interviews": state.values.get("interview", []),
        }


class StatusView(LeagueFilterMixin, InterviewsTabMixin, TemplateView):
    """The Status tab: per interview, teams x interviewers with each score's state and total,
    the team's result and a link to its team page."""

    template_name = "interviews/status.html"
    http_method_names = ["get", "head", "options"]
    active_tab = "status"
    list_key = STATUS_LIST
    interview_filter = True

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues, shown, spec, state = self.filtered()
        team_counts = dict(
            Team.objects.filter(league__in=leagues)
            .values_list("league_id")
            .annotate(n=Count("pk"))
            .order_by()
        )
        from documents.graphs import overall

        evaluations: dict[int, object] = {}
        cards, total, count = [], 0, 0
        for league, interview in interview_slots(leagues, "review_blocks__questions"):
            if interview:
                total += team_counts.get(league.pk, 0)
            if not self.card_shown(state, shown, league, interview):
                continue
            if interview:
                if league.pk not in evaluations:
                    evaluations[league.pk] = overall.evaluate(league)
                rows = team_rows(interview, evaluation=evaluations[league.pk])
            else:
                rows = []
            count += len(rows)
            for row in rows:
                row["url"] = self.url("interviews:team", pk=interview.pk, team_pk=row["team"].pk)
            cards.append({"league": league, "interview": interview, "rows": rows})
        ctx.update(
            cards=cards,
            hub_url=self.url("interviews:hub"),
            **self.filter_context(leagues, spec, state, shown=count, total=total),
        )
        return ctx
