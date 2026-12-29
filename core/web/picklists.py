"""Choice lists for pick lists in filter bars (see ``core.web.widgets.PickList``)."""

from __future__ import annotations

from core.web.widgets import PickGroup, league_group, league_label


def league_options(leagues) -> list[tuple]:
    """``(pk, "Soccer Entry (SE)")`` per league, in the order given."""
    return [(lg.pk, league_label(lg)) for lg in leagues]


def _by_sport(leagues) -> dict[str, list]:
    """``{sport name: [league, ...]}``, the sports in the order they first appear."""
    by_sport: dict[str, list] = {}
    for lg in leagues:
        by_sport.setdefault(lg.get_league_type_display(), []).append(lg)
    return by_sport


def league_filter_groups(leagues) -> list[tuple]:
    """Leagues grouped under their sport's name, for the league filter of a list page."""
    return [(label, league_options(members)) for label, members in _by_sport(leagues).items()]


def team_groups(grouped) -> list[tuple]:
    """``[(league, [team, ...])]`` -> grouped choices, one heading per league."""
    return [(league_group(league), [(t.pk, t.name) for t in teams]) for league, teams in grouped]


def flat(pairs) -> list[tuple]:
    return list(pairs)


__all__ = [
    "PickGroup",  # not translated
    "flat",
    "league_filter_groups",
    "league_options",
    "team_groups",
]
