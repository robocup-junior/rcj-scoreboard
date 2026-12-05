"""The grid layout of the People page: which role groups get columns."""

from core.models import League
from core.people.service import group_options


def grid_groups(leagues, options, *, league_type="", people=()) -> list:
    """Grid column groups: general roles, each sport's roles without a league (its built-in
    roles, and the Referee role with Soccer's), then each league that has roles.

    Filtered to one league type, the other types' leagues drop out, unless a listed
    person holds one of their roles: hiding those would hide data. A sport's group (its
    roles without a league) is hidden only when it is another sport's; one with a built-in role
    stays whatever the filter: any role you may give can be ticked for anyone.
    """
    held = {token for person in people for token in person.assigned_tokens}
    hide_others = league_type in League.Type.values
    return [
        group
        for group in group_options(options, leagues)
        if (group.league is None and not group.sport)
        or any(option.builtin for option in group.options)
        or not hide_others
        or (group.league.league_type if group.league else group.sport) == league_type
        or any(option.token in held for option in group.options)
    ]
