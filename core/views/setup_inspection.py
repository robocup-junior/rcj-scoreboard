"""The wizard's Inspection step (S15): every inspection mode the app supports, per league.

A league is inspected under one *category*, the rulebook checklist its robots are checked
against (Soccer has four, Rescue and OnStage one each), or not at all. This page lists the
choices for every league and saves them with the very form of the league's inspection profile
page (``LeagueInspectionProfileForm``), so nothing is checked twice; the profile page itself
(robots per team) and the checklist items stay one click away.
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.league_catalog import CATALOG, catalog_entry_for
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from soccer.inspection_forms import LeagueInspectionProfileForm
from soccer.models import LeagueInspectionProfile

NONE = "none"


def _hint(category: str, league) -> str:
    """One line on what a checklist is for, from the league catalog; says when it is the
    one that goes with this league."""
    entry = next((e for e in CATALOG if e.inspection_category == category), None)
    if entry is None:
        return ""
    robots = entry.robots_per_team
    text = f"For {entry.name}"
    if robots:
        text += f": {robots} robot{'s' if robots != 1 else ''} per team"
    if entry.also_called:
        text += f" (also called {', '.join(entry.also_called)})"
    text += "."
    own = catalog_entry_for(league)
    if own is not None and own.inspection_category == category:
        text += " This matches the league's name."
    return text


class SetupInspectionView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    required_caps = Cap.TOURNAMENT_SETTINGS
    template_name = "setup/inspection.html"

    def _leagues(self):
        return list(
            self.tournament.leagues.select_related("inspection_profile").order_by("order", "name")
        )

    def _rows(self):
        rows = []
        slug = self.tournament.slug
        for league in self._leagues():
            choices = LeagueInspectionProfile.category_choices_for_league_type(league.league_type)
            profile = getattr(league, "inspection_profile", None)
            current = profile.category if profile else ""
            kwargs = {"slug": slug, "abbrev": league.abbrev}
            rows.append(
                {
                    "league": league,
                    "choices": [
                        (value, label, value == current, _hint(value, league))
                        for value, label in choices
                    ],
                    "inspectable": bool(choices),
                    "profile": profile,
                    "none_checked": profile is None,
                    "profile_url": reverse("soccer:inspection_profile", kwargs=kwargs),
                    "items_url": reverse("soccer:inspection_items", kwargs=kwargs),
                    "dashboard_url": reverse("soccer:inspection_dashboard", kwargs=kwargs),
                }
            )
        return rows

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["rows"] = self._rows()
        ctx["modules_url"] = reverse(
            "soccer:inspection_modules", kwargs={"slug": self.tournament.slug}
        )
        return ctx

    @staticmethod
    def _robots(profile, mode):
        """Robots per team: what the category needs (the Entry leagues are 1v1), else what the
        league has, else the profile's own default. The profile page changes it."""
        by_category = LeagueInspectionProfile.default_robots_per_team_for_category(mode)
        if by_category is not None:
            return by_category
        if profile is not None:
            return profile.robots_per_team
        return LeagueInspectionProfile._meta.get_field("robots_per_team").default

    def post(self, request, *args, **kwargs):
        saved, off, problems = [], [], []
        with transaction.atomic():
            for league in self._leagues():
                mode = request.POST.get(f"mode__{league.abbrev}", "")
                if not mode:
                    continue
                profile = getattr(league, "inspection_profile", None)
                if mode == NONE:
                    if profile is not None:
                        # Really switch inspection off (V5-19). Robots and results hang off
                        # the teams, not the profile, so they stay.
                        profile.delete()
                        off.append(league.abbrev)
                    continue
                if profile is not None and profile.category == mode:
                    continue
                form = LeagueInspectionProfileForm(
                    {"category": mode, "robots_per_team": self._robots(profile, mode)},
                    instance=profile,
                    league=league,
                )
                if not form.is_valid():
                    problems.append(
                        f"{league.abbrev}: "
                        + "; ".join(e for es in form.errors.values() for e in es)
                    )
                    continue
                form.instance.league = league
                form.save()
                saved.append(league.abbrev)
        if saved:
            messages.success(request, f"Inspection saved for {', '.join(saved)}.")
        if off:
            messages.success(
                request,
                f"Inspection is off for {', '.join(off)}. Its robots and results are kept.",
            )
        for problem in problems:
            messages.error(request, problem)
        return redirect("tournament:setup_inspection", slug=self.tournament.slug)
