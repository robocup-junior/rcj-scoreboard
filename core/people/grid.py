"""What the People list, its grid and printed badges show of roles: whose they are, who gave them,
and how many are staffed."""

from collections import Counter

from core.models import League
from core.people.models import Person, RoleAssignment, in_discipline
from core.people.role_tokens import assigned_tokens, group_options, sport_options
from core.roles import REVIEWER_ROLES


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


def attach_cells(tournament, people, options, groups=()) -> None:
    """Set on each of ``people`` (after :func:`attach_role_summaries`) their role boxes:
    ``role_cells``, the table layout's role picker with every role of ``options``, and
    ``grid_cells``, one per role column of ``groups`` (:func:`grid_groups`), in column order. A
    ticked box says who gave the role, and what unticking a reviewer role costs."""
    warnings = _reviewer_drop_warnings(tournament, people)
    given_by = _given_by(people)

    def cell(person, token) -> dict:
        checked = token in person.assigned_tokens
        giver = given_by.get(person.pk, {}).get(token)
        return {
            "checked": checked,
            "drop_warning": warnings.get(person.pk, {}).get(token, ""),
            "title": (f"Given by {giver}" if giver else "Given by: unknown") if checked else "",
        }

    for person in people:
        person.role_cells = [{"option": role, **cell(person, role.token)} for role in options]
        person.grid_cells = [
            {
                "token": role.token,
                "label": role.label,
                "referee": role.referee,
                "group_start": index == 0,
                **cell(person, role.token),
            }
            for group in groups
            for index, role in enumerate(group.options)
        ]


def _given_by(people) -> dict[int, dict[str, str]]:
    """``{person pk: {role token: e-mail of who gave it}}``: a ticked box says who gave it."""
    given = {}
    rows = RoleAssignment.objects.filter(person__in=people, granted_by__isnull=False).values_list(
        "person_id", "role_id", "role__permission", "granted_by__email"
    )
    for person_id, role_id, permission, email in rows:
        given.setdefault(person_id, {})[permission or str(role_id)] = email
    return given


def _reviewer_drop_warnings(tournament, people) -> dict[int, dict[str, str]]:
    """``{person pk: {reviewer role key: warning}}``: unticking a reviewer role drops every review
    the person submitted in its sport, so the box says how many first."""
    from documents.coverage import counting_reviews, no_longer_count

    warnings = {}
    for person in people:
        for sport, key in REVIEWER_ROLES.items():
            if key in person.assigned_tokens and person.user_id is not None:
                text = no_longer_count(counting_reviews(person.user, tournament, sport))
                if text:
                    warnings.setdefault(person.pk, {})[key] = text
    return warnings


def assignment_stats(tournament, sport="") -> dict:
    """Staffing counts over the whole tournament (on a sport's page, the whole sport), never
    the filtered page, so a filter cannot hide what is left to do. Built-in roles count too.
    """
    people = tournament.people.filter(status=Person.Status.APPROVED).only(
        "pk", "user_id", "tournament_id"
    )
    leagues = tournament.leagues.all()
    options = sport_options(tournament, sport)
    if sport:
        people = in_discipline(people, sport)
        leagues = leagues.filter(league_type=sport)
    held = assigned_tokens(people)
    per_person = [len(tokens) for tokens in held.values()]
    counts = Counter(token for tokens in held.values() for token in tokens)
    groups = [
        {
            "label": group.label,
            "roles": [
                {"name": option.name, "volunteer_count": counts[option.token]}
                for option in group.options
            ],
        }
        for group in group_options(options, leagues)
    ]
    return {
        "stats_totals": {
            "volunteers": len(per_person),
            "assignments": sum(per_person),
            "without_role": sum(1 for count in per_person if count == 0),
            "several_roles": sum(1 for count in per_person if count >= 2),
        },
        "stats_groups": groups,
    }
