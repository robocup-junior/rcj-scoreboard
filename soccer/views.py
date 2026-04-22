"""HTML views for the soccer app (#27)."""

from __future__ import annotations

from django.contrib import messages
from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.fixtures import resolve_downstream_placeholders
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

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            raise Http404("Terminal matches cannot be POSTed to.")

        form = MatchResultForm(request.POST, instance=match)
        if not form.is_valid():
            return render(
                request,
                "soccer/match_edit.html",
                {"tournament": self.tournament, "match": match, "form": form},
                status=200,
            )

        submitted_version = form.cleaned_data["version"]
        payload = self._build_payload(form.cleaned_data, match, request.user)

        with transaction.atomic():
            updated = Match.objects.filter(
                pk=match.pk,
                version=submitted_version,
            ).update(**payload)
            if updated == 1:
                match.refresh_from_db()
                resolve_downstream_placeholders(match)
                messages.success(request, f"Result saved for {match.code}.")
                return redirect("tournament:dashboard", slug=self.tournament.slug)

        # Zero-row update: conflict path — implemented in Task 7.
        return render(
            request,
            "soccer/match_edit.html",
            {"tournament": self.tournament, "match": match, "form": form},
            status=409,
        )

    def _build_payload(self, cleaned, match, user):
        """Translate cleaned form data into a Match.update(**kwargs) dict.

        - Points are auto-computed for completed, derived from
          forfeit_side for forfeited, and cleared for scheduled/
          cancelled.
        - ``reported_by`` / ``reported_at`` are server-set when status
          leaves ``scheduled``; cleared when returning to scheduled.
        """
        status = cleaned["status"]
        hg, ag = cleaned["home_goals"], cleaned["away_goals"]
        tournament = self.tournament

        payload = {
            "status": status,
            "home_goals": hg,
            "away_goals": ag,
            "comment": cleaned.get("comment", ""),
            "version": F("version") + 1,
        }

        if status == Match.Status.COMPLETED:
            payload["home_points"], payload["away_points"] = _auto_points(
                hg,
                ag,
                tournament,
            )
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        elif status == Match.Status.FORFEITED:
            if cleaned["forfeit_side"] == "home":
                payload["home_points"] = 0
                payload["away_points"] = tournament.points_win
            else:
                payload["home_points"] = tournament.points_win
                payload["away_points"] = 0
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        else:  # scheduled or cancelled
            payload["home_points"] = None
            payload["away_points"] = None
            payload["reported_by"] = None
            payload["reported_at"] = None

        return payload


def _auto_points(hg, ag, tournament):
    """Mirror ``Match._auto_points`` outside of save()."""
    if hg > ag:
        return (tournament.points_win, tournament.points_loss)
    if hg < ag:
        return (tournament.points_loss, tournament.points_win)
    return (tournament.points_draw, tournament.points_draw)
