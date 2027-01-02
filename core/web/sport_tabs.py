"""Shared sport-scoped hub, tab-bar, audience-choice, and league-filter mixins."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from django.utils.translation import gettext as _

from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.roles import Cap
from core.scopes import leagues_for
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.web.ui import tab_items


def sports_holding(staff, caps, sports) -> list[str]:
    """Which sports in ``sports`` the caller holds at least one capability of ``caps`` in."""
    return [
        sport
        for sport in sports
        if staff.everything or any(cap in staff.caps(None, sport) for cap in caps)
    ]


def audience_choices(sports=None, *, allowed=None) -> list[tuple[str, str]]:
    """Audience selector choices: ``Everyone`` plus each allowed sport in display order."""
    entries = (
        [(s.value, s.label) for s in allowed]
        if allowed is not None
        else League.Type.ordered_choices()
    )
    return [
        (value, label)
        for value, label in [("", _("Everyone")), *entries]
        if sports is None or value in sports
    ]


class SportScopeMixin(CapabilityRequiredMixin):
    """Shared ``?sport=`` scoping, URL preservation, and cached league lookup."""

    allowed_sports: tuple[str, ...] | None = None
    leagues_cap: Cap | None = None
    leagues_select_related: tuple[str, ...] = ()
    keep_sport: bool = True

    @cached_property
    def sport(self) -> str:
        raw = self.request.GET.get("sport", "")
        valid = self.allowed_sports if self.allowed_sports is not None else League.Type.values
        return raw if raw in valid else ""

    def sport_query(self) -> str:
        return f"?sport={self.sport}" if (self.keep_sport and self.sport) else ""

    def sport_url(self, name: str, **kwargs) -> str:
        return self.url(name, **kwargs) + self.sport_query()

    def scoped_leagues(self, *, all_sports: bool = False) -> list:
        cache = self.__dict__.setdefault("_leagues", {})
        if all_sports not in cache:
            cap = self.leagues_cap or self.required_caps
            sport = None if all_sports else self.sport or None
            qs = leagues_for(self.request.user, self.tournament, cap, sport)
            if self.allowed_sports is not None:
                qs = qs.filter(league_type__in=self.allowed_sports)
            if self.leagues_select_related:
                qs = qs.select_related(*self.leagues_select_related)
            cache[all_sports] = list(qs.order_by("order", "name"))
        return cache[all_sports]

    def leagues(self, *, all_sports: bool = False) -> list:
        return self.scoped_leagues(all_sports=all_sports)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        if self.keep_sport:
            ctx["sport_query"] = self.sport_query()
        return ctx


class SportTabMixin(SportScopeMixin):
    """Adds a sport-aware tab bar to a ``SportScopeMixin`` view."""

    tabs: tuple = ()
    active_tab: str = ""

    def get_tabs(self):
        return self.tabs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        keep = ("sport",) if self.keep_sport else ()
        ctx["tabs"] = tab_items(
            self.request,
            self.get_tabs(),
            self.active_tab,
            keep=keep,
            slug=self.tournament.slug,
        )
        return ctx


@dataclass
class LeagueFilter:
    spec: FilterSpec
    state: object
    all_leagues: list
    leagues: list
    picked: set[int]

    def context(self, *, shown=None, total=None, noun="league", choices=(), **extra) -> dict:
        return {
            "league_groups": league_filter_groups(self.all_leagues),
            "selected_leagues": sorted(self.picked),
            **filter_bar_context(
                self.spec,
                self.state,
                shown=len(self.leagues) if shown is None else shown,
                total=len(self.all_leagues) if total is None else total,
                noun=noun,
                choices=choices,
                **extra,
            ),
        }


def resolve_league_filter(
    request,
    tournament,
    *,
    list_key: str,
    leagues: list,
    sport: str = "",
    carry: tuple[str, ...] = ("sport",),
    extra_fields: dict | None = None,
    extra_multi: tuple[str, ...] = (),
) -> LeagueFilter:
    """Resolve a saved league filter (with optional extra fields) for a sport-scoped page."""
    fields = {"league": leagues_cleaner(tournament, within=[lg.pk for lg in leagues])}
    if extra_fields:
        fields.update(extra_fields)
    spec = FilterSpec(
        key=sport_key(list_key, sport),
        fields=fields,
        multi=frozenset({"league", *extra_multi}),
        carry=carry,
    )
    state = resolve_filters(request, tournament, spec)
    picked = {league.pk for league in state.values.get("league", [])}
    shown = [lg for lg in leagues if not picked or lg.pk in picked]
    return LeagueFilter(spec=spec, state=state, all_leagues=leagues, leagues=shown, picked=picked)
