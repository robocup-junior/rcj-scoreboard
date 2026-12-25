"""The Interviews page of the organizers (``Cap.INTERVIEWS_CONFIGURE``): the Interviews tab (a
collapsible card per league listing its interviews), the Status tab, adding and deleting a league's interviews, and the scope every
organizer page shares. ``?sport=`` keeps one sport's leagues and its sidebar entry."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.roles import Cap
from core.web.sport_pages import SportPagesMixin
from documents.rubric import points_line
from documents.scoring import document_max_points
from inspection.nav import HUB_SPORTS, sports_holding
from interviews.models import Interview, InterviewAssignment, InterviewTemplate
from interviews.nav import INTERVIEW_TABS, STATUS_LIST
from interviews.status import progress, team_rows


class InterviewsScopeMixin(SportPagesMixin):
    """The capability and ``?sport=`` every organizer page shares. The caller must configure
    interviews in a sport with interviews (and in ``?sport=`` when given)."""

    required_caps = Cap.INTERVIEWS_CONFIGURE
    sports = HUB_SPORTS

    def has_required_role(self) -> bool:
        sports = self.configured_sports()
        return bool(sports) and (not self.sport or self.sport in sports)

    def configured_sports(self) -> list[str]:
        """The interview sports the caller configures interviews in."""
        return sports_holding(self.staff, (Cap.INTERVIEWS_CONFIGURE,))

    def interview(self, pk) -> Interview:
        """The interview ``pk`` of a league the caller configures (else 404)."""
        return get_object_or_404(
            Interview.objects.select_related("league", "template"),
            pk=pk,
            league__in=self.leagues(all_sports=True),
        )

    def url(self, name, **kwargs) -> str:
        """The organizer page ``name`` of this tournament, keeping ``?sport=``."""
        return super().url(name, **kwargs) + self.sport_query()

    def get_context_data(self, **kwargs):
        return super().get_context_data(sport_query=self.sport_query(), **kwargs)


class InterviewsTabMixin(InterviewsScopeMixin):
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
        by_league: dict[int, list] = {}
        for interview in (
            Interview.objects.filter(league__in=leagues).select_related("template").order_by("pk")
        ):
            done, expected = progress(interview)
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
                    ("", "An empty interview"),
                    *((t.pk, f"From template: {t.name}") for t in templates_for(league)),
                ],
            }
            for league in leagues
        ]
        ctx.update(
            rows=rows,
            add_url=self.url("interviews:interview_add"),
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
        messages.success(request, f"Deleted {interview.name} of {league.abbrev}.")
        return redirect(self.url("interviews:hub") + f"#league-{league.pk}")


def interview_slots(leagues) -> list[tuple]:
    """``(league, interview)`` per interview of ``leagues``, in league order; ``(league, None)``
    for a league without one."""
    by_league: dict[int, list] = {}
    for interview in Interview.objects.filter(league__in=leagues).order_by("pk"):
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
        """``(leagues shown, spec, state)`` of the tab's saved filter."""
        spec, state = self.saved_filter(
            self.list_key,
            multi=("league", "interview"),
            league=self.clean_leagues,
            interview=lambda raw: _picked_names(raw, self.interview_names),
        )
        return state.values.get("league") or self.leagues(), spec, state

    def card_shown(self, state, shown, league, interview) -> bool:
        """Whether the card of ``interview`` (None: a league without one) passes the filters."""
        chosen = state.values.get("interview")
        return league in shown and (not chosen or (interview and interview.name in chosen))

    def filter_context(self, spec, state, *, shown, total):
        names = self.interview_names
        return {
            "interview_choices": [(n, n) for n in names],
            "selected_interviews": state.values.get("interview", []),
            **self.filter_bar(
                spec,
                state,
                shown=shown,
                total=total,
                noun=self.noun,
                choices=(("interview", "Interview", {n: n for n in names}),),
            ),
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
        shown, spec, state = self.filtered()
        cards, total, count = [], 0, 0
        for league, interview in interview_slots(self.leagues()):
            rows = team_rows(interview) if interview else []
            total += len(rows)
            if not self.card_shown(state, shown, league, interview):
                continue
            count += len(rows)
            for row in rows:
                row["url"] = self.url("interviews:team", pk=interview.pk, team_pk=row["team"].pk)
            cards.append({"league": league, "interview": interview, "rows": rows})
        ctx.update(
            cards=cards,
            hub_url=self.url("interviews:hub"),
            **self.filter_context(spec, state, shown=count, total=total),
        )
        return ctx
