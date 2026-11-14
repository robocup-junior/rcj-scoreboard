"""The Ranking tab: each league's interim document totals, read-only. One card per league with
a column per counting document (the team's normalized score in percent) and the weighted total."""

from django.views.generic import TemplateView

from core.picklists import league_filter_groups
from core.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from documents.hub import DocumentsTabMixin
from documents.nav import RANKING_LIST
from documents.scoring import (
    compute_document_scores,
    counting_documents,
    league_document_score,
    normalized_percent,
    weight_problems,
)


def ranking_card(league, query=""):
    """``{"league", "documents", "rows", "problems"}`` of ``league``: ``rows`` are the teams
    (name containing ``query``) by total, highest first, then by name; ``reviewed`` is whether
    the team has a submitted review in any counting document."""
    documents = counting_documents(league)
    card = {
        "league": league,
        "documents": documents,
        "rows": [],
        "problems": weight_problems(league, documents),
    }
    if not documents:
        return card
    per_document = {d.pk: compute_document_scores(d) for d in documents}
    totals = league_document_score(league, documents, per_document)
    query = query.strip().lower()
    for team in league.teams.order_by("name"):
        if query and query not in team.name.lower():
            continue
        card["rows"].append(
            {
                "team": team,
                "percents": [normalized_percent(d, per_document[d.pk][team.pk]) for d in documents],
                "total": totals[team.pk],
                "reviewed": any(per_document[d.pk][team.pk]["reviewed"] for d in documents),
            }
        )
    card["rows"].sort(key=lambda r: (-r["total"], r["team"].name.lower()))
    return card


class DocumentRankingView(DocumentsTabMixin, TemplateView):
    """League and Team filters, saved per user and sport (``core.saved_filters``)."""

    template_name = "documents/ranking.html"
    active_tab = "ranking"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.leagues()
        spec = FilterSpec(
            key=sport_key(RANKING_LIST, self.sport),
            fields={
                "league": leagues_cleaner(self.tournament, within={lg.pk for lg in leagues}),
                "q": clean_text,
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        chosen = {league.pk for league in state.values.get("league", [])}
        query = state.values.get("q", "")
        cards = [
            ranking_card(league, query) for league in leagues if not chosen or league.pk in chosen
        ]
        if query:
            cards = [c for c in cards if c["rows"]]
        ctx.update(
            {
                "cards": cards,
                "ranked": [c for c in cards if c["documents"]],
                "unranked": [c for c in cards if not c["documents"]],
                "league_groups": league_filter_groups(leagues),
                "selected_leagues": sorted(chosen),
                "q": query,
                **filter_bar_context(
                    spec,
                    state,
                    shown=len(cards),
                    total=len(leagues),
                    noun="league",
                    q_label="Team",
                ),
            }
        )
        return ctx
