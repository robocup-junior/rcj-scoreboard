"""The hand overrides of the award totals and of the gameplay points.

The committee's Ranking page (``soccer.results.ranking_page``) is where the ranking is made and shown; the
award ranking is staff only and has no page of its own.
"""

from decimal import Decimal, InvalidOperation

from django.http import Http404
from django.urls import reverse

from core.activity.audit import audit_context
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import League
from core.roles import Cap
from soccer.results.award_ranking import override_token
from soccer.views.overall_results import OverrideView

#: The largest value a ranking point setting may take (a typo guard, far above any real use).
MAX_POINTS = 1000


class AwardOverrideView(CapabilityRequiredMixin, LeagueScopedMixin, OverrideView):
    """A team's award total. It is kept in the tournament's ``award_scoring`` and audited through
    the tournament row, with the reason in the entry."""

    required_caps = Cap.DOCS_CONFIGURE
    unknown_team = "Choose a team of this league."
    #: Where the overrides live in ``award_scoring``, and the word for the value.
    store_key = "overrides"
    field, word = "total", "total"
    #: The Ranking tab the override is made on (the way back).
    back_url_name = "soccer:ranking_overall"

    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        return super().post(request, *args, **kwargs)

    def latest_url(self):
        return reverse(self.back_url_name, kwargs={"slug": self.tournament.slug})

    @property
    def bad_value(self):
        return f"The {self.word} must be a number from 0 up."

    def token(self, team):
        return override_token(team, self.tournament, self.store_key)

    def draft(self, team):
        post = self.request.POST
        return {
            "Team": team.name,
            "Reason": post.get("reason", ""),
            self.word.capitalize(): (
                "Reset" if post.get("action") == "reset" else post.get(self.field)
            ),
        }

    def parse(self, raw):
        try:
            value = Decimal(raw.replace(",", "."))
        except InvalidOperation:
            return None
        return value if value.is_finite() and 0 <= value <= MAX_POINTS else None

    def save(self, team, value, reason):
        reason = reason[:200]
        self._store(
            {**self._stored(), str(team.pk): {self.field: float(value), "reason": reason}},
            f"{team.name} {self.word}: {value:g} ({reason})",
        )
        return f"is overridden to {value:g}."

    def reset(self, team):
        overrides = self._stored()
        if overrides.pop(str(team.pk), None) is None:
            return False
        self._store(overrides, f"reset {team.name} {self.word} to computed")
        return True

    def _stored(self) -> dict:
        return dict((self.tournament.award_scoring or {}).get(self.store_key) or {})

    def _store(self, overrides, note):
        self.tournament.award_scoring = {
            **(self.tournament.award_scoring or {}),
            self.store_key: overrides,
        }
        with audit_context(additional_data={"override": note}):
            self.tournament.save(update_fields=["award_scoring"])


class AwardGameplayOverrideView(AwardOverrideView):
    """A team's gameplay points (what the final place scores)."""

    store_key = "gameplay_overrides"
    field, word = "points", "gameplay points"
    back_url_name = "soccer:ranking_matches"
