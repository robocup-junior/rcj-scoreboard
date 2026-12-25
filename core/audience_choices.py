"""The choices of the audience trees (``PickList`` options with counts) and the live
preview of a picked audience."""

from __future__ import annotations

from dataclasses import replace

from core.audience import SECTIONS, Audience, Directory
from core.roles import Sport
from core.text import counted


def tree_choices(directory: Directory, *, mode: str = "full") -> list:
    """Choices for a ``PickList(group="value")``: Everyone, then per discipline (heading
    ``d:``) its sections (``s:``), the leagues under them (``l:``) and the rows (``t:``,
    ``r:``, ``v:``). ``mode="where"`` is Everyone, discipline, league, team: no sections, no
    referees or volunteers (reminder levels)."""
    from core.web.widgets import PickGroup

    where = mode == "where"
    rows: dict[tuple, list] = {}  # ``{(section kind, league id): [(value, name)]}``
    for team_id, (league_id, name) in directory.teams.items():
        rows.setdefault(("teams", league_id), []).append((f"t:{team_id}", name))
    if not where:
        for kind, leagues_of, people in (
            ("referees", directory.referee_leagues, directory.referees),
            ("volunteers", directory.volunteer_leagues, directory.volunteers),
        ):
            for pk, league_ids in leagues_of.items():
                for league_id in league_ids:
                    row = (f"{kind[0]}:{pk}", people[pk]["name"])
                    rows.setdefault((kind, league_id), []).append(row)

    def by_league(kind, leagues) -> list:
        groups = []
        for lg in leagues:
            found = sorted(rows.get((kind, lg.pk), ()), key=lambda row: row[1])
            if found:
                size = counted(len(found), "team") if kind == "teams" else len(found)
                label = f"{lg.name} ({lg.abbrev}) · {size}"
                groups.append((PickGroup(label, f"l:{kind}:{lg.pk}"), found))
        return groups

    choices: list = [("everyone", "Everyone in the tournament")]
    for discipline, leagues in directory.by_discipline.items():
        title = Sport(discipline).label
        if where:  # the league headings stand directly under the discipline
            under = by_league("teams", leagues)
        else:
            under = [
                (PickGroup(f"{title} {kind}", f"s:{kind}:{discipline}"), groups)
                for kind in SECTIONS
                # Referees are a soccer model.
                if (kind != "referees" or discipline == "soccer")
                and (groups := by_league(kind, leagues))
            ]
        if under:
            choices.append((PickGroup(title, f"d:{discipline}"), under))
    if not where:
        general = sum(1 for leagues in directory.volunteer_leagues.values() if None in leagues)
        choices.append(("g:volunteers", f"General Volunteers · {general}"))
    return choices


def people_choices(directory: Directory) -> list:
    """Accounts for "Additionally include these people": hosts, role holders, referees with a
    login and volunteers with a login. Values ``u:<user>`` and ``r:<referee>``."""
    from core.models import TournamentMembership, User
    from core.web.widgets import PickGroup

    def label(user):
        return user.get_full_name().strip() or user.email

    host_ids = list(
        TournamentMembership.objects.filter(tournament=directory.tournament).values_list(
            "user_id", flat=True
        )
    )
    volunteer_users = {
        v["user_id"]: v["name"] for v in directory.volunteers.values() if v["user_id"]
    }
    grant_ids = set().union(*directory.grants.values()) if directory.grants else set()
    users = {
        u.pk: u
        for u in User.objects.filter(pk__in={*host_ids, *grant_ids, *volunteer_users}).order_by(
            "email"
        )
    }
    groups = []
    hosts = [
        (f"u:{i}", label(users[i])) for i in sorted(set(host_ids), key=lambda i: label(users[i]))
    ]
    if hosts:
        groups.append((PickGroup(f"Organizers · {len(hosts)}"), hosts))
    for discipline, ids in sorted(directory.grants.items()):
        rows = [(f"u:{i}", label(users[i])) for i in sorted(ids, key=lambda i: label(users[i]))]
        if rows:
            groups.append(
                (
                    PickGroup(f"{Sport(discipline).label} committee and roles · {len(rows)}"),
                    rows,
                )
            )
    refs = [
        (f"r:{pk}", row["name"])
        for pk, row in directory.referees.items()
        if row["user_id"] or row["email"]
    ]
    if refs:
        groups.append((PickGroup(f"Referees · {len(refs)}"), refs))
    vols = [
        (f"u:{i}", label(users[i])) for i in sorted(volunteer_users, key=lambda i: label(users[i]))
    ]
    if vols:
        groups.append((PickGroup(f"Volunteers · {len(vols)}"), vols))
    return groups


def preview(directory: Directory, values) -> dict:
    """The live list: ``{"lines": [...], "included": [values already reached by a section]}``
    for the ticked values. The named people are listed by name."""
    from core.models import User

    a = Audience.from_values(values, directory)
    lines = [line for line in a.reached(directory).lines if "named" not in line]
    # Who the ticked sections reach without the named people, to grey them in the list.
    unnamed = tuple(
        replace(sec, people=None) if sec.kind == "referees" else sec for sec in a.sections
    )
    reached = replace(a, people=(), sections=unnamed).reached(directory)
    already = {f"r:{pk}" for pk in reached.referees} | {f"u:{pk}" for pk in reached.user_ids}
    named = [pk for pk in a.people if f"u:{pk}" not in already]
    if named:
        lines += sorted(
            user.get_full_name().strip() or user.email for user in User.objects.filter(pk__in=named)
        )
    return {"lines": lines, "included": sorted(already)}
