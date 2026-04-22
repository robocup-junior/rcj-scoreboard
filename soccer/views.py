"""HTML views for the soccer app (#27)."""

from __future__ import annotations

from django.shortcuts import get_object_or_404, render
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.forms import MatchResultForm
from soccer.models import Match

TERMINAL_STATUSES = frozenset({Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT})


class MatchEditView(EditorRequiredMixin, View):
    """Per-match result entry form."""

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            return render(
                request,
                "soccer/match_edit_terminal.html",
                {"tournament": self.tournament, "match": match},
            )
        form = MatchResultForm(instance=match)
        return render(
            request,
            "soccer/match_edit.html",
            {"tournament": self.tournament, "match": match, "form": form},
        )

    def post(self, request, *args, **kwargs):  # pragma: no cover — Task 5
        raise NotImplementedError("POST handling will be added in Task 5.")
