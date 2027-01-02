"""The choices of the audience trees (``PickList`` options with counts) and the live
preview of a picked audience."""

from __future__ import annotations

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.audience import Directory, describe, discipline_name, from_values, resolve


def tree_choices(directory: Directory, *, mode: str = "full") -> list:
    """Choices for a ``PickList(group="value")``: Everyone, then per discipline (heading
    ``d:``) its sections (``s:``), the leagues under them (``l:``) and the rows (``t:``,
    ``r:``, ``v:``). ``mode="where"`` is Everyone, discipline, league, team: no sections, no
    referees or volunteers (reminder levels)."""
    from core.web.widgets import PickGroup

    where = mode == "where"
    teams_of: dict[int, list] = {}
    for team_id, (league_id, name) in directory.teams.items():
        teams_of.setdefault(league_id, []).append((team_id, name))
    refs_of: dict[int, list] = {}
    for referee_id, leagues in directory.referee_leagues.items():
        for league_id in leagues:
            refs_of.setdefault(league_id, []).append(referee_id)
    vols_of: dict[int, list] = {}
    for volunteer_id, leagues in directory.volunteer_leagues.items():
        for league_id in leagues:
            if league_id is not None:
                vols_of.setdefault(league_id, []).append(volunteer_id)
    choices: list = [("everyone", _("Everyone in the tournament"))]
    for discipline, leagues in directory.by_discipline.items():
        title = discipline_name(discipline)
        sections: list = []
        league_groups = []
        for lg in leagues:
            rows = [
                (f"t:{t}", name) for t, name in sorted(teams_of.get(lg.pk, ()), key=lambda r: r[1])
            ]
            if rows:
                count = ngettext("%(count)s team", "%(count)s teams", len(rows))
                count %= {"count": len(rows)}
                league_groups.append(
                    (PickGroup(f"{lg.name} ({lg.abbrev}) · {count}", f"l:teams:{lg.pk}"), rows)
                )
        if where:
            # The league headings stand directly under the discipline.
            if league_groups:
                choices.append((PickGroup(title, f"d:{discipline}"), league_groups))
            continue
        if league_groups:
            teams = _("%(sport)s teams") % {"sport": title}
            sections.append((PickGroup(teams, f"s:teams:{discipline}"), league_groups))
        if discipline == "soccer":  # referees are a soccer model
            groups = []
            for lg in leagues:
                ids = refs_of.get(lg.pk, [])
                if ids:
                    groups.append(
                        (
                            PickGroup(
                                f"{lg.name} ({lg.abbrev}) · {len(ids)}", f"l:referees:{lg.pk}"
                            ),
                            [
                                (f"r:{r}", directory.referees[r]["name"])
                                for r in sorted(ids, key=lambda r: directory.referees[r]["name"])
                            ],
                        )
                    )
            if groups:
                referees = _("%(sport)s referees") % {"sport": title}
                sections.append((PickGroup(referees, f"s:referees:{discipline}"), groups))
        groups = []
        for lg in leagues:
            ids = vols_of.get(lg.pk, [])
            if ids:
                groups.append(
                    (
                        PickGroup(f"{lg.name} ({lg.abbrev}) · {len(ids)}", f"l:volunteers:{lg.pk}"),
                        [
                            (f"v:{v}", directory.volunteers[v]["name"])
                            for v in sorted(ids, key=lambda v: directory.volunteers[v]["name"])
                        ],
                    )
                )
        if groups:
            volunteers = _("%(sport)s volunteers") % {"sport": title}
            sections.append((PickGroup(volunteers, f"s:volunteers:{discipline}"), groups))
        if sections:
            choices.append((PickGroup(title, f"d:{discipline}"), sections))
    if not where:
        general = sum(1 for leagues in directory.volunteer_leagues.values() if None in leagues)
        choices.append(("g:volunteers", f"{_('General Volunteers')} · {general}"))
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
        groups.append((PickGroup(f"{_('Organizers')} · {len(hosts)}"), hosts))
    for discipline, ids in sorted(directory.grants.items()):
        rows = [(f"u:{i}", label(users[i])) for i in sorted(ids, key=lambda i: label(users[i]))]
        if rows:
            heading = _("%(sport)s committee and roles") % {"sport": discipline_name(discipline)}
            groups.append((PickGroup(f"{heading} · {len(rows)}"), rows))
    refs = [
        (f"r:{pk}", row["name"])
        for pk, row in directory.referees.items()
        if row["user_id"] or row["email"]
    ]
    if refs:
        groups.append((PickGroup(f"{_('Referees')} · {len(refs)}"), refs))
    vols = [
        (f"u:{i}", label(users[i])) for i in sorted(volunteer_users, key=lambda i: label(users[i]))
    ]
    if vols:
        groups.append((PickGroup(f"{_('Volunteers')} · {len(vols)}"), vols))
    return groups


def preview(tournament, values, directory: Directory | None = None) -> dict:
    """The live list: ``{"lines": [...], "included": [values already reached by a section]}``
    for the ticked values. The named people are listed by name."""
    d = directory or Directory(tournament)
    a = from_values(values, directory=d)
    reached = resolve(tournament, a, d)
    lines = describe(tournament, reached, a, lambda: d.contact_names, named=False)
    # Who the ticked sections reach without the named people, to grey them in the list.
    bare = {**a, "people": [], "sections": [dict(sec) for sec in a["sections"]]}
    for sec in bare["sections"]:
        if sec.get("kind") == "referees":
            sec["people"] = []
    sections_only = resolve(tournament, bare, d)
    already = {f"r:{x}" for x in sections_only.referees}
    already |= {f"u:{x}" for x in sections_only.users}
    already |= {
        f"u:{d.volunteers[v]['user_id']}"
        for v in sections_only.volunteers
        if d.volunteers[v]["user_id"]
    }
    already |= {
        f"u:{d.referees[r]['user_id']}" for r in sections_only.referees if d.referees[r]["user_id"]
    }
    names = []
    users = set(a.get("people", ()))
    if users:
        from core.models import User

        for user in User.objects.filter(pk__in=users).order_by("email"):
            if f"u:{user.pk}" not in already:
                names.append(user.get_full_name().strip() or user.email)
    lines += sorted(names)
    return {"lines": lines, "included": sorted(already)}
