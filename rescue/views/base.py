"""Bases of the pages of one Rescue stage, and of one map of such a stage."""

from functools import cached_property

from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse

from core.mixins import StageScopedMixin
from rescue.constants import RESCUE_APP_LABEL
from rescue.models import MAP_STAGE_TYPES, RescueMap


def stage_url(name: str, stage, **extra) -> str:
    """The page ``name`` of ``stage`` (a stage page's own links: ``self.url``)."""
    league = stage.league
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    return reverse(name, kwargs={**kwargs, **extra})


class RescueStagePage(StageScopedMixin):
    """``self.stage`` is a Rescue stage of one of ``stage_types`` (``None``: any); 404 for another.

    The access gates read the league only, so a caller without the right gets their 403 first."""

    stage_types: frozenset | None = None

    @cached_property
    def stage(self):
        stage = super().stage
        if stage.league_app != RESCUE_APP_LABEL or (
            self.stage_types is not None and stage.stage_type not in self.stage_types
        ):
            raise Http404
        return stage

    def page_context(self, **extra) -> dict:
        """The tournament, league and stage every template of a stage reads, plus ``extra``."""
        return {
            "tournament": self.tournament,
            "league": self.league,
            "stage": self.stage,
            **extra,
        }


class RescueMapPage(RescueStagePage):
    """A page of the map ``map_pk`` of a stage; 404 for a map of another stage."""

    stage_types = MAP_STAGE_TYPES

    @cached_property
    def map_row(self) -> RescueMap:
        return get_object_or_404(RescueMap, pk=self.kwargs["map_pk"], stage=self.stage)

    def lock_map(self) -> RescueMap:
        """``map_row`` re-read under a row lock; call inside a transaction."""
        self.map_row = get_object_or_404(
            RescueMap.objects.select_for_update(), pk=self.kwargs["map_pk"], stage=self.stage
        )
        return self.map_row

    def map_url(self, name: str, **extra) -> str:
        return self.url(name, map_pk=self.map_row.pk, **extra)
