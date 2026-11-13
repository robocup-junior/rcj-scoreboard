"""The soccer award ranking page (#402) and its settings."""

from contextlib import nullcontext
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.archive import lock_tournament, locks_tournament
from core.audit import audit_context
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    TournamentScopedMixin,
)
from core.models import League
from core.roles import Cap
from documents.conflicts import conflict_reasons
from soccer.award_ranking import DEFAULT_MAXIMA, award_ranking, scoring_for
from soccer.models import AwardScore


class AwardRankingView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    """League x award criteria: public once disclosed, before that for staff who may see
    undisclosed rankings."""

    template_name = "soccer/award_ranking.html"

    def get_context_data(self, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        ctx = super().get_context_data(**kwargs)
        caps = self.staff.caps(self.league)
        # Refuse before computing: an undisclosed ranking is the full work for a 404 (V4-12).
        if (
            not scoring_for(self.tournament)["disclosed"]
            and Cap.RANKING_VIEW_UNDISCLOSED not in caps
        ):
            raise Http404
        ranking = award_ranking(self.league)
        ctx.update(
            {
                "ranking": ranking,
                # rank, team, gameplay and total, plus every material and criterion column
                "column_count": 4
                + len(ranking.material_columns)
                + len(ranking.criteria)
                + len(ranking.review_only_columns)
                + len(ranking.unscored_columns),
                "can_configure": Cap.DOCS_CONFIGURE in caps,
                "can_enter_scores": Cap.DOCS_REVIEW in caps,
                "top_points_text": ", ".join(f"{p:g}" for p in ranking.scoring["top_points"]),
            }
        )
        return ctx


#: The largest value a ranking point setting may take (a typo guard, far above any real use).
MAX_POINTS = 1000


class AwardRankingSettingsView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Table 1 conversion and disclosure of the tournament's award ranking."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["post", "options"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        current = scoring_for(self.tournament)
        try:
            top = [
                Decimal(p.strip())
                for p in request.POST.get("top_points", "").split(",")
                if p.strip()
            ]
            base = Decimal(request.POST.get("base", current["base"]))
        except InvalidOperation:
            messages.error(request, "Points must be numbers, the first places comma-separated.")
            return self._back()
        if not base.is_finite() or not all(p.is_finite() for p in top):
            messages.error(request, "Points must be numbers, the first places comma-separated.")
            return self._back()
        if base < 0 or any(p < 0 for p in top):
            messages.error(request, "Points cannot be negative.")
            return self._back()
        if base > MAX_POINTS or any(p > MAX_POINTS for p in top):
            messages.error(request, f"Points cannot be above {MAX_POINTS}.")
            return self._back()
        maxima = {}
        for criterion in DEFAULT_MAXIMA:
            raw = request.POST.get(f"max_{criterion}", "").strip().replace(",", ".")
            try:
                value = Decimal(raw) if raw else current["maxima"][criterion]
            except InvalidOperation:
                value = None
            if value is None or not value.is_finite() or value <= 0:
                messages.error(request, "The score maxima must be numbers above 0.")
                return self._back()
            if value > MAX_POINTS:
                messages.error(request, f"Points cannot be above {MAX_POINTS}.")
                return self._back()
            maxima[criterion] = float(value)
        self.tournament.award_scoring = {
            "top_points": [float(p) for p in top] or [float(p) for p in current["top_points"]],
            "base": float(base),
            # Publishing is its own action (D-V4-14): saving points never changes it.
            "disclosed": current["disclosed"],
            **{
                key: self.tournament.award_scoring[key]
                for key in ("overrides", "gameplay_overrides")
                if (self.tournament.award_scoring or {}).get(key)
            },
            "maxima": maxima,
        }
        self.tournament.save(update_fields=["award_scoring"])
        messages.success(request, "Award ranking settings saved.")
        return self._back()

    def _back(self):
        return redirect(
            "soccer:award_ranking", slug=self.tournament.slug, abbrev=self.league.abbrev
        )


def _parse_points(raw: str, maximum: Decimal | None) -> Decimal | None:
    """A typed score: blank is "no score" (``None``); otherwise a number from 0 to ``maximum`` (no upper bound for ``None``: the value shown before, which may
    predate a lowered maximum).
    ``ValueError`` carries the message for the person entering it."""
    text = raw.strip().replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"\u201c{raw.strip()}\u201d is not a number.") from None
    if not value.is_finite():
        raise ValueError(f"\u201c{raw.strip()}\u201d is not a number.")
    if value < 0 or (maximum is not None and value > maximum):
        raise ValueError(
            f"{value:g} is outside 0 to {maximum:g}."
            if maximum is not None
            else f"{value:g} is below 0."
        )
    return value.quantize(Decimal("0.01"))


class AwardScoreEntryView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """Interview, sportsmanship and community scores, one row per team (#402).

    For reviewers and the committee (``documents.review``). Every change is audited (the
    ``AwardScore`` rows are registered), and the ranking reads the rows, so a saved score is in
    the award ranking at once. A reviewer cannot score a team they have a conflict of interest
    with (the documents conflict rules). Hosts are not bound by it: a host scoring a conflicted
    team sees a conflict warning on the row, and the audit entry notes the conflict. The form posts every cell but only the ones
    the person changed are written, and a cell somebody else changed meanwhile is reported and
    kept, so two people entering scores for different teams never overwrite each other."""

    required_caps = Cap.DOCS_REVIEW
    template_name = "soccer/award_scores.html"

    def _criteria(self):
        return [(c.value, c.label, self._maxima[c.value]) for c in AwardScore.Criterion]

    @cached_property
    def _maxima(self):
        return scoring_for(self.tournament)["maxima"]

    def _conflicts(self, teams):
        """Conflicts of the person with the teams: they block a reviewer; a host is not bound
        by the rule, but sees the warning and the audit entry notes it."""
        return conflict_reasons(self.request.user, self.league, teams)

    def _blocked(self):
        return not self.staff.everything

    def get_context_data(self, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        ctx = super().get_context_data(**kwargs)
        teams = list(self.league.teams.order_by("name"))
        current = {}
        for team_id, criterion, points in AwardScore.objects.filter(
            team__league=self.league
        ).values_list("team_id", "criterion", "points"):
            current[(team_id, criterion)] = points
        conflicts = self._conflicts(teams)
        posted = kwargs.get("posted") or {}
        rows = []
        for team in teams:
            cells = []
            for key, label, maximum in self._criteria():
                saved = current.get((team.pk, key))
                name = f"score_{team.pk}_{key}"
                cells.append(
                    {
                        "key": key,
                        "label": label,
                        "maximum": maximum,
                        "name": name,
                        "orig": "" if saved is None else f"{saved:f}".rstrip("0").rstrip("."),
                        "value": posted.get(name, None),
                        "error": (kwargs.get("errors") or {}).get(name),
                    }
                )
            for cell in cells:
                if cell["value"] is None:
                    cell["value"] = cell["orig"]
            rows.append(
                {
                    "team": team,
                    "cells": cells,
                    "conflict": conflicts.get(team.pk),
                    "blocked": team.pk in conflicts and self._blocked(),
                }
            )
        ctx.update({"rows": rows, "criteria": self._criteria()})
        return ctx

    @staticmethod
    def _write(row, team, key, value) -> int:
        """Apply one changed cell (a blank deletes the score); the number of rows written."""
        if value is None:
            if row is None:
                return 0
            row.delete()
        elif row is None:
            AwardScore.objects.create(team=team, criterion=key, points=value)
        else:
            row.points = value
            row.save(update_fields=["points"])
        return 1

    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        teams = {team.pk: team for team in self.league.teams.all()}
        conflicts = self._conflicts(list(teams.values()))
        errors, changes = {}, []
        for team_id, team in teams.items():
            if team_id in conflicts and self._blocked():
                continue
            for key, _label, maximum in self._criteria():
                name = f"score_{team_id}_{key}"
                if name not in request.POST:
                    continue
                try:
                    orig = _parse_points(request.POST.get(f"orig_{team_id}_{key}", ""), None)
                    value = _parse_points(request.POST[name], None)
                    if value != orig:  # an unchanged cell may predate a lowered maximum
                        value = _parse_points(request.POST[name], maximum)
                except ValueError as exc:
                    errors[name] = str(exc)
                    continue
                if value != orig:
                    changes.append((team, key, orig, value))
        if errors:
            messages.error(request, "Nothing was saved: fix the marked scores.")
            ctx = self.get_context_data(posted=request.POST, errors=errors)
            return self.render_to_response(ctx, status=400)

        saved, stale = 0, []
        with transaction.atomic():
            # Tournament row first (and the archive re-checked on it), then the score rows.
            lock_tournament(self.tournament.pk)
            existing = {
                (row.team_id, row.criterion): row
                for row in AwardScore.objects.select_for_update()
                .filter(team__league=self.league)
                .order_by("pk")
            }
            for team, key, orig, value in changes:
                row = existing.get((team.pk, key))
                now = None if row is None else row.points
                if (None if now is None else Decimal(now)) != orig:
                    stale.append(f"{team.name} ({AwardScore.Criterion(key).label})")
                    continue
                reasons = conflicts.get(team.pk)
                note = {"conflict": "; ".join(reasons)} if reasons else None
                with audit_context(additional_data=note) if note else nullcontext():
                    saved += self._write(row, team, key, value)
        if saved:
            messages.success(request, f"Saved {saved} score{'s' if saved != 1 else ''}.")
        elif not stale:
            messages.info(request, "No score was changed.")
        if stale:
            messages.warning(
                request,
                "Changed by someone else meanwhile, so not overwritten: "
                + ", ".join(stale)
                + ". Check the values shown now and enter yours again if needed.",
            )
        return redirect("soccer:award_scores", slug=self.tournament.slug, abbrev=self.league.abbrev)


class AwardOverrideView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """An organizer sets a team's award total by hand, with a required reason, or resets it to
    the computed value (D-V4-14). Audited through the tournament row; the reason is in the entry."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["post", "options"]
    #: Where the overrides live in ``award_scoring``, the posted field, and the words used.
    store_key = "overrides"
    value_field = "total"
    value_word = "total"

    def _back(self):
        return redirect(
            "soccer:award_ranking", slug=self.tournament.slug, abbrev=self.league.abbrev
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        try:
            team = self.league.teams.get(pk=int(request.POST.get("team", "")))
        except ValueError, self.league.teams.model.DoesNotExist:
            messages.error(request, "Choose a team of this league.")
            return self._back()
        stored = dict(self.tournament.award_scoring or {})
        overrides = dict(stored.get(self.store_key) or {})
        if request.POST.get("action") == "reset":
            if overrides.pop(str(team.pk), None) is None:
                messages.info(request, f"{team.name} was not overridden.")
                return self._back()
            note, text = (
                {"override": f"reset {team.name} {self.value_word} to computed"},
                "is back to the computed value.",
            )
        else:
            reason = request.POST.get("reason", "").strip()
            try:
                total = Decimal(request.POST.get(self.value_field, "").strip().replace(",", "."))
            except InvalidOperation:
                total = None
            if total is None or not total.is_finite() or total < 0 or total > MAX_POINTS:
                messages.error(request, f"The {self.value_word} must be a number from 0 up.")
                return self._back()
            if not reason:
                messages.error(request, "Say why in a short reason. Nothing was changed.")
                return self._back()
            overrides[str(team.pk)] = {self.value_field: float(total), "reason": reason[:200]}
            note = {"override": f"{team.name} {self.value_word}: {total:g} ({reason[:200]})"}
            text = f"is overridden to {total:g}."
        stored[self.store_key] = overrides
        self.tournament.award_scoring = stored
        with audit_context(additional_data=note):
            self.tournament.save(update_fields=["award_scoring"])
        messages.success(request, f"{team.name} {text}")
        return self._back()


class AwardGameplayOverrideView(AwardOverrideView):
    """The same for a team's gameplay points (what the final place scores); the computed value is
    kept and shown next to the "overridden" mark."""

    store_key = "gameplay_overrides"
    value_field = "points"
    value_word = "gameplay points"


class AwardLandingView(CapabilityRequiredMixin, TournamentScopedMixin, TemplateView):
    """The Soccer sidebar's Award ranking: each soccer league's ranking and score entry,
    linked where the caller may open them (the caps of those two views)."""

    required_caps = Cap.DOCS_REVIEW
    capability_sport = League.Type.SOCCER
    template_name = "soccer/award_landing.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        disclosed = scoring_for(self.tournament)["disclosed"]
        rows = []
        for league in self.tournament.leagues.filter(league_type=League.Type.SOCCER).order_by(
            "order", "name"
        ):
            caps = self.staff.caps(league)
            rows.append(
                {
                    "league": league,
                    "can_rank": disclosed or Cap.RANKING_VIEW_UNDISCLOSED in caps,
                    "can_score": Cap.DOCS_REVIEW in caps,
                }
            )
        ctx["rows"] = rows
        ctx["disclosed"] = disclosed
        return ctx
