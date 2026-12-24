"""Visible roles on the People list, its grid and printed badges."""

from core.models import League
from core.people.role_tokens import assigned_tokens, group_options


def attach_role_summaries(people, options):
    # Read off one query per source so the inline checkboxes can tick themselves.
    tokens = assigned_tokens(people)
    for person in people:
        person.assigned_tokens = tokens[person.pk]
        person.role_summary = [
            option.label for option in options if option.token in person.assigned_tokens
        ]


def grid_groups(leagues, options, *, league_type="", people=()) -> list:
    """Grid column groups: general roles, each sport's roles without a league (its built-in
    roles, and the Referee role with Soccer's), then each league that has roles.

    Filtered to one league type, the other types' leagues drop out, unless a listed
    person holds one of their roles: hiding those would hide data. A sport's group (its
    roles without a league) always has a built-in role, so it stays whatever the filter: any
    role you may give can be ticked for anyone.
    """
    held = {token for person in people for token in person.assigned_tokens}
    hide_others = league_type in League.Type.values
    return [
        group
        for group in group_options(options, leagues)
        if (group.league is None and not group.sport)
        or any(option.builtin for option in group.options)
        or not hide_others
        or (group.league and group.league.league_type == league_type)
        or any(option.token in held for option in group.options)
    ]
