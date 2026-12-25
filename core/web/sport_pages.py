"""The organizers' pages of an area every sport shares (Documents, Cabinet, Inspection,
Interviews): ``?sport=`` keeps one sport's leagues, its sidebar entry and its saved filters."""

from django.utils.functional import cached_property

from core.mixins import CapabilityRequiredMixin
from core.models import League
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


class SportPagesMixin(CapabilityRequiredMixin):
    """What every page of the area shares. ``required_caps`` is one ``Cap``: the leagues are those
    the caller holds it in."""

    #: The sports of the area; any other ``?sport=`` reads as none.
    sports = tuple(League.Type.values)
    #: The area's tab bar, ``(key, label, url name)`` each, on the pages that show it.
    tabs = ()
    active_tab = ""

    @cached_property
    def sport(self) -> str:
        sport = self.request.GET.get("sport", "")
        return sport if sport in self.sports else ""

    def sport_query(self) -> str:
        return f"?sport={self.sport}" if self.sport else ""

    def league_rows(self, sport):
        """The leagues (of ``sport`` when given) in which the caller holds the area's capability."""
        return (
            leagues_for(self.request.user, self.tournament, self.required_caps, sport)
            .filter(league_type__in=self.sports)
            .order_by("order", "name")
        )

    def leagues(self, *, all_sports=False) -> list:
        """``league_rows`` of ``?sport=``, or with ``all_sports`` of every sport; looked up once
        per request."""
        cache = self.__dict__.setdefault("_leagues", {})
        if all_sports not in cache:
            cache[all_sports] = list(self.league_rows(None if all_sports else self.sport or None))
        return cache[all_sports]

    def clean_leagues(self, raw):
        """The cleaner of a League filter field: ``leagues()`` only."""
        return leagues_cleaner(self.tournament, within={lg.pk for lg in self.leagues()})(raw)

    def saved_filter(self, list_key, *, multi=("league",), clear_param="clear", **fields) -> tuple:
        """``(spec, state)`` of the filter saved as ``list_key``, one per sport. ``fields``: a
        cleaner each, in the order the links name them; ``multi`` are those with several values."""
        spec = FilterSpec(
            key=sport_key(list_key, self.sport),
            fields=fields,
            multi=frozenset(multi),
            carry=("sport",),
            clear_param=clear_param,
        )
        return spec, resolve_filters(self.request, self.tournament, spec)

    def filter_bar(self, spec, state, **bar) -> dict:
        """What the filter bar shows: the League pick list and ``filter_bar_context``."""
        return {
            "league_groups": league_filter_groups(self.leagues()),
            "selected_leagues": sorted(lg.pk for lg in state.values.get("league", [])),
            **filter_bar_context(spec, state, **bar),
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        if self.tabs:
            ctx["tabs"] = tab_items(
                self.request,
                self.tabs,
                self.active_tab,
                keep=("sport",),
                slug=self.tournament.slug,
            )
        return ctx
