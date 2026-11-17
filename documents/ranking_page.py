"""What the Ranking pages of the sports share: committee and host only, one league filter saved
per sport, the tab bar, and settings that save as you change them.

A sport's page (``rescue.ranking_page``, ``soccer.ranking_page``) sets ``sport``, ``tabs`` and
``active_tab`` and handles its own POST actions through ``act``. Nothing here is public, and an
archived tournament is read-only (``core.archive.locks_tournament``).
"""

from decimal import Decimal

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.utils.functional import cached_property

from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin
from core.picklists import league_filter_groups
from core.roles import Cap
from core.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.sports import RANKING_LIST
from core.ui import tab_items
from documents.ranking import documents_part, save_documents_settings, settings_of
from documents.scope import leagues_for
from documents.scoring import effective_weights, weights_text


class RankingPageMixin(CapabilityRequiredMixin):
    required_caps = Cap.LEAGUE_CONFIGURE
    #: ``League.Type`` value of the sport; the page sets ``capability_sport`` to the same.
    sport = ""
    #: ``(key, label, url name)`` of the sport's tabs.
    tabs = ()
    active_tab = "overall"

    @cached_property
    def leagues(self) -> list:
        """The sport's leagues the caller configures, in league order."""
        return list(
            leagues_for(
                self.request.user, self.tournament, Cap.LEAGUE_CONFIGURE, self.sport
            ).order_by("order", "name")
        )

    def filtered(self, ctx) -> list:
        """The leagues the saved filter keeps; adds the filter bar to ``ctx``."""
        spec = FilterSpec(
            key=sport_key(RANKING_LIST, self.sport),
            fields={
                "league": leagues_cleaner(self.tournament, within={lg.pk for lg in self.leagues})
            },
            multi=frozenset({"league"}),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        chosen = {league.pk for league in state.values.get("league", [])}
        shown = [lg for lg in self.leagues if not chosen or lg.pk in chosen]
        ctx.update(
            {
                "league_groups": league_filter_groups(self.leagues),
                "selected_leagues": sorted(chosen),
                **filter_bar_context(
                    spec, state, shown=len(shown), total=len(self.leagues), noun="league"
                ),
            }
        )
        return shown

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tabs"] = tab_items(self.request, self.tabs, self.active_tab, slug=self.tournament.slug)
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        return ctx

    # -- saving ------------------------------------------------------------------------------

    def league_of(self, request):
        """The posted league, when the caller configures it."""
        league = next((lg for lg in self.leagues if str(lg.pk) == request.POST.get("league")), None)
        if league is None:
            raise Http404
        return league

    def act(self, request, action, league) -> tuple[str | None, str]:
        """Do the POST ``action`` on ``league``: ``(error or None, confirmation text)``. A sport
        adds its own actions; the Documents tab's is here."""
        if action == "save_documents" and league is not None:
            return save_documents_settings(league, request.POST), self.documents_text(league)
        raise Http404

    @staticmethod
    def documents_text(league) -> str:
        """The confirmation next to the weights: ``Weights: 100% ✓``."""
        if not documents_part(league).weighted:
            return "Saved"
        weights = effective_weights(league)
        return weights_text(sum(weights.values(), Decimal(0))) if weights else "Saved"

    @locks_tournament
    def post(self, request, *args, **kwargs):
        action = request.POST.get("action") or ""
        league = self.league_of(request) if request.POST.get("league") else None
        error, text = self.act(request, action, league)
        if "application/json" in request.headers.get("Accept", ""):
            if error:
                return JsonResponse({"error": error}, status=400)
            return JsonResponse({"message": text or "Saved", "text": text})
        if error:
            messages.error(request, f"{error} Nothing was saved.")
        else:
            messages.success(request, text or "Saved.")
        return redirect(request.get_full_path())


class DocumentsTabMixin(RankingPageMixin):
    """The Documents tab: per league the team x document table and the switch that decides how
    the documents count (Weighted or Sum of points). ``documents_max`` gives the sport's
    "weighted part scales to N points" (Soccer), or ``None``."""

    template_name = "ranking/documents.html"
    active_tab = "documents"

    def documents_max(self, league):
        return None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            part = documents_part(league)
            maximum = self.documents_max(league)
            cards.append(
                {
                    "league": league,
                    "part": part,
                    "settings": settings_of(league),
                    "documents_max": maximum,
                    "rows": sorted(
                        (
                            {"team": team, **vars(part.teams[team.pk])}
                            for team in league.teams.order_by("name")
                        ),
                        key=lambda row: -row["value"],
                    ),
                    "weights": [
                        {"document": d, "weight": part.weights[d.pk]} for d in part.documents
                    ],
                }
            )
        ctx["cards"] = cards
        ctx["ranked"] = [c for c in cards if c["part"].documents]
        ctx["unranked"] = [c for c in cards if not c["part"].documents]
        return ctx
