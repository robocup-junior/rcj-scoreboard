"""The hand overrides of the award totals and of the gameplay points (D-V4-14).

The committee's Ranking page (``soccer.results.ranking_page``) is where the ranking is made and shown; the
award ranking is staff only and has no page of its own.
"""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import View

from core.activity.audit import audit_context
from core.archive import locks_tournament
from core.concurrency import FORM_STALE, posted_token_matches
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import League
from core.roles import Cap
from core.web.nav import safe_next_url
from soccer.results.award_ranking import override_token

#: The largest value a ranking point setting may take (a typo guard, far above any real use).
MAX_POINTS = 1000


class AwardOverrideView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """An organizer sets a team's award total by hand, with a required reason, or resets it to
    the computed value (D-V4-14). Audited through the tournament row; the reason is in the entry."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["post", "options"]
    #: Where the overrides live in ``award_scoring``, the posted field, the word in the activity
    #: log (English) and the words on the page.
    store_key = "overrides"
    value_field = "total"
    value_word = "total"
    value_label = gettext_lazy("Total")
    value_error = gettext_lazy("The total must be a number from 0 up.")
    #: The Ranking tab the override is made on (the way back).
    back_url_name = "soccer:ranking_overall"

    def _back(self):
        if nxt := safe_next_url(self.request):
            return redirect(nxt)
        return redirect(self.back_url_name, slug=self.tournament.slug)

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404
        try:
            team = self.league.teams.get(pk=int(request.POST.get("team", "")))
        except ValueError, self.league.teams.model.DoesNotExist:
            messages.error(request, _("Choose a team of this league."))
            return self._back()
        if not posted_token_matches(
            override_token(team, self.tournament, self.store_key), request.POST
        ):
            draft = {
                _("Team"): team.name,
                _("Reason"): request.POST.get("reason", ""),
                self.value_label: _("Reset")
                if request.POST.get("action") == "reset"
                else request.POST.get(self.value_field),
            }
            return render(
                request,
                "crud/conflict.html",
                {
                    "error": FORM_STALE,
                    "settings": draft,
                    "latest_url": reverse(
                        self.back_url_name, kwargs={"slug": self.tournament.slug}
                    ),
                },
                status=409,
            )
        stored = dict(self.tournament.award_scoring or {})
        overrides = dict(stored.get(self.store_key) or {})
        if request.POST.get("action") == "reset":
            if overrides.pop(str(team.pk), None) is None:
                messages.info(request, _("%(team)s was not overridden.") % {"team": team.name})
                return self._back()
            note = {"override": f"reset {team.name} {self.value_word} to computed"}
            text = _("%(team)s is back to the computed value.") % {"team": team.name}
        else:
            reason = request.POST.get("reason", "").strip()
            try:
                total = Decimal(request.POST.get(self.value_field, "").strip().replace(",", "."))
            except InvalidOperation:
                total = None
            if total is None or not total.is_finite() or total < 0 or total > MAX_POINTS:
                messages.error(request, self.value_error)
                return self._back()
            if not reason:
                messages.error(request, _("Say why in a short reason. Nothing was changed."))
                return self._back()
            overrides[str(team.pk)] = {self.value_field: float(total), "reason": reason[:200]}
            note = {"override": f"{team.name} {self.value_word}: {total:g} ({reason[:200]})"}
            text = _("%(team)s is overridden to %(value)s.") % {
                "team": team.name,
                "value": f"{total:g}",
            }
        stored[self.store_key] = overrides
        self.tournament.award_scoring = stored
        with audit_context(additional_data=note):
            self.tournament.save(update_fields=["award_scoring"])
        messages.success(request, text)
        return self._back()


class AwardGameplayOverrideView(AwardOverrideView):
    """The same for a team's gameplay points (what the final place scores); the computed value is
    kept and shown next to the "overridden" mark."""

    store_key = "gameplay_overrides"
    value_field = "points"
    value_word = "gameplay points"
    value_label = gettext_lazy("Gameplay points")
    value_error = gettext_lazy("The gameplay points must be a number from 0 up.")
    back_url_name = "soccer:ranking_matches"
