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


def league_value_options(leagues, key: str = "abbrev") -> list[tuple]:
    """Like :func:`league_options` but the stored value is a league attribute (e.g. its abbrev)."""
    return [(getattr(lg, key), league_label(lg)) for lg in leagues]


def league_value_groups(leagues, key: str = "abbrev") -> list[tuple]:
    """:func:`league_value_options` grouped under each league's sport ("Soccer", "Rescue"), in
    the order the sports first appear, so a heading tick (``group="all"``) takes the sport."""
    return [
        (label, league_value_options(members, key)) for label, members in _by_sport(leagues).items()
    ]


def team_groups(grouped) -> list[tuple]:
    """``[(league, [team, ...])]`` -> grouped choices, one heading per league."""
    return [(league_group(league), [(t.pk, t.name) for t in teams]) for league, teams in grouped]


def flat(pairs) -> list[tuple]:
    return list(pairs)


__all__ = [
    "PickGroup",
    "flat",
    "league_filter_groups",
    "league_options",
    "league_value_groups",
    "league_value_options",
    "team_groups",
]
