"""Reviewer conflicts of interest for team documents.

A reviewer is conflicted with a team when they are one of its contacts, have a recorded conflict
with it, or share an organization or a region with it. Each rule can be switched off per
tournament (``DocumentSettings.conflicts_off``); all are on by default.
"""

from core.teams.contacts import linked_team_ids

RULES = {
    "contacts": "The reviewer is a contact of the team",
    "recorded": "A conflict of interest is recorded for the reviewer and the team",
    "organization": "The reviewer and the team share an organization (school)",
    "region": "The reviewer and the team share a region",
}
#: The rules read from the reviewer's referee record -> ``soccer.referees.conflicts``' name of each.
REFEREE_KINDS = {"recorded": "team", "organization": "organization", "region": "region"}


def switched_off(tournament) -> set[str]:
    """The rule keys switched off in ``tournament`` (none when it has no settings row)."""
    from documents.models import DocumentSettings

    row = DocumentSettings.objects.filter(tournament=tournament).first()
    return set(row.conflicts_off or ()) if row else set()


def active_rules(tournament) -> list[str]:
    off = switched_off(tournament)
    return [rule for rule in RULES if rule not in off]


def save_rules(tournament, on) -> None:
    """Keep the rules in ``on`` switched on and every other rule off."""
    from documents.models import DocumentSettings

    off = [rule for rule in RULES if rule not in set(on)]
    row, _ = DocumentSettings.objects.get_or_create(tournament=tournament)
    if row.conflicts_off != off:
        row.conflicts_off = off
        row.save(update_fields=["conflicts_off"])


def conflicts_of_users(users, tournament, teams) -> dict[int, dict[int, list[str]]]:
    """``{user pk: {team pk: [reason, ...]}}``: the ``teams`` of ``tournament`` each of ``users``
    may not review (every user has an entry). At most six queries, whatever the number of users,
    teams and leagues: use it instead of ``conflict_reasons`` in a loop."""
    from soccer.models import Referee
    from soccer.referees.conflicts import ConflictRules, conflict_map

    users = list(users)
    found: dict[int, dict[int, list[str]]] = {user.pk: {} for user in users}
    teams = list(teams)
    if not users or not teams:
        return found
    rules = set(active_rules(tournament))

    def flag(user_id, team_id, rule):
        found[user_id].setdefault(team_id, []).append(RULES[rule])

    ids = {team.pk for team in teams}
    if "contacts" in rules:
        for user_id, team_ids in linked_team_ids(users, ids).items():
            for team_id in team_ids:
                flag(user_id, team_id, "contacts")
    # What a reviewer who is also a referee shares with a team follows the referees' rules.
    if rules & REFEREE_KINDS.keys():
        account = dict(
            Referee.objects.filter(tournament=tournament, person__user__in=users).values_list(
                "pk", "person__user_id"
            )
        )
        applied = ConflictRules(**{kind: rule in rules for rule, kind in REFEREE_KINDS.items()})
        for referee_id, by_team in conflict_map(account, ids, applied).items():
            for team_id, kinds in by_team.items():
                for rule, kind in REFEREE_KINDS.items():
                    if kind in kinds:
                        flag(account[referee_id], team_id, rule)
    return found


def conflict_sentences(found, users, teams, name) -> list[str]:
    """What to warn before assigning ``users`` to ``teams`` although ``found``
    (``conflicts_of_users``) has a conflict; ``name(user)`` is how the page calls them."""
    return [
        f"{name(user)} has a conflict of interest with {team.name} ({'; '.join(reasons)})"
        for user in users
        for team in teams
        if (reasons := found[user.pk].get(team.pk))
    ]


def declared_conflicts(sheets, judge, team) -> dict[int, set[int]]:
    """``{user pk: {team pk}}``: the conflicts judges declared on ``sheets`` (reviews or interview
    scores) and an organizer has not cleared. ``judge`` and ``team`` name the fields."""
    declared: dict[int, set[int]] = {}
    for user_pk, team_pk in sheets.filter(conflict_declared_at__isnull=False).values_list(
        judge, team
    ):
        declared.setdefault(user_pk, set()).add(team_pk)
    return declared


def conflict_reasons(user, league, teams) -> dict[int, list[str]]:
    """``{team_id: [reason, ...]}`` for those of ``teams`` (of ``league``) ``user`` may not review.
    A fixed number of queries, whatever the number of teams."""
    if not getattr(user, "is_authenticated", False):
        return {}
    return conflicts_of_users([user], league.tournament, teams)[user.pk]


def is_conflicted(user, document, team) -> list[str]:
    """Why ``user`` may not review ``team``'s hand-in of ``document`` (empty: they may). A
    host's explicit, confirmed assignment of the reviewer to this team lifts the conflict (the
    confirmation is in the activity log)."""
    from documents.models import ReviewAssignment

    reasons = conflict_reasons(user, document.league, [team]).get(team.pk, [])
    if (
        reasons
        and ReviewAssignment.objects.filter(
            review_block__document=document,
            reviewer__user=user,
            team=team,
            conflict_confirmed=True,
        ).exists()
    ):
        return []
    return reasons
