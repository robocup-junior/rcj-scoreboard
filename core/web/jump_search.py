"""What the Ctrl K overlay finds (``static/js/jump_overlay.js``): matches, runs, teams, people and
the caller's recent places.

Every result is something the caller can already open: each kind is checked with the rule of the
page it leads to, and quick info shows only what that page shows them. Many of these people are
minors, so when a rule is unsure the result is left out.
"""

import re
from html import unescape
from urllib.parse import urlencode, urlsplit

from django.db.models import CharField, Prefetch, Q
from django.db.models.functions import Cast
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext, gettext_lazy

from core.models import League, Team, TeamContact, UserPreference
from core.models.hours import tournament_tz
from core.notifications.wording import fmt_when
from core.people.applications import (
    HOST_OR_COMMITTEE,
    offered_roles,
    person_in_scope,
    scope_sports,
)
from core.people.models import Person, RoleAssignment, share_leagues
from core.people.onsite import _checkins_at, local_today, points_of_day
from core.people.role_tokens import assigned_tokens, editable_options
from core.people.seats import JUDGE
from core.people.service import may_edit_roles
from core.roles import Cap, Sport
from core.scopes import is_below_committee, leagues_for, staff_snapshot, tournaments_visible_to
from core.teams import contact_kinds
from core.teams.contacts import linked_teams
from core.teams.schedule import team_schedule
from core.web.context_processors import sidebar_html
from documents.nav import ANSWERS_LIST, REVIEWERS_LIST, STATUS_LIST, TYPES_LIST
from documents.portal import can_view_as_team, portal_url
from inspection.nav import CHECKLISTS_LIST, INSPECTIONS_LIST
from interviews.nav import ASSIGNMENTS_LIST, TEMPLATES_LIST
from interviews.nav import STATUS_LIST as INTERVIEW_STATUS_LIST
from rescue.judge.schedule import judge_url
from rescue.models import RUN_STAGE_TYPES, RescueRun
from soccer.match_numbers import parse_number
from soccer.models import Match

LIMIT = 5
MATCH_LIMIT = 6
RECENT_KEY = "jump_recent"

# Tabs with a saved filter and no sidebar link of their own: (label, view, the sidebar link
# whose permission they sit under).
_SAVED_TABS = {
    STATUS_LIST: (gettext_lazy("Documents status"), "documents:submissions", "documents:hub"),
    REVIEWERS_LIST: (gettext_lazy("Documents reviewers"), "documents:reviewers", "documents:hub"),
    ANSWERS_LIST: (gettext_lazy("Documents answers"), "documents:answers", "documents:hub"),
    TYPES_LIST: (gettext_lazy("Document templates"), "documents:tournament_types", "documents:hub"),
    INTERVIEW_STATUS_LIST: (
        gettext_lazy("Interview status"),
        "interviews:status",
        "interviews:hub",
    ),
    ASSIGNMENTS_LIST: (gettext_lazy("Interviewers"), "interviews:assignments", "interviews:hub"),
    TEMPLATES_LIST: (gettext_lazy("Interview templates"), "interviews:templates", "interviews:hub"),
    CHECKLISTS_LIST: (
        gettext_lazy("Inspection checklists"),
        "inspection:checklists",
        "inspection:hub",
    ),
    INSPECTIONS_LIST: (gettext_lazy("Inspections"), "inspection:hub", "inspection:hub"),
}


class Finder:
    """One request's lookups in one tournament."""

    def __init__(self, request, tournament):
        self.request = request
        self.user = request.user
        self.tournament = tournament
        self.slug = tournament.slug
        self.staff = staff_snapshot(request.user, tournament)

    def url(self, name, **kwargs):
        return reverse(name, kwargs={"slug": self.slug, **kwargs})

    # -- matches and runs: the rules of the score form and the judge screen -----------------

    def _matches(self):
        if Cap.RESULTS_ENTER not in self.staff.caps(sport=Sport.SOCCER):
            return Match.objects.none()
        return Match.objects.filter(
            tournament=self.tournament, number__isnull=False
        ).select_related("stage__league", "home_team", "away_team")

    def _runs(self):
        """Like ``JudgeRunViewBase``: results access in the run's league, or (with the judge
        role) a seat on the run."""
        judge = JUDGE in self.staff.grants
        allowed = Q(
            stage__league__in=leagues_for(
                self.user, self.tournament, Cap.RESULTS_ENTER, Sport.RESCUE
            )
        )
        if judge:
            allowed |= Q(people__user=self.user, people__role=JUDGE)
        return (
            RescueRun.objects.filter(
                allowed, tournament=self.tournament, stage__stage_type__in=RUN_STAGE_TYPES
            )
            .select_related("stage__league__tournament", "team")
            .distinct()
        )

    def match_item(self, match):
        number = match.number
        sides = " - ".join(match.side_label_for_teams(side) for side in ("home", "away"))
        return {
            "kind": "match",
            "pk": match.pk,
            "icon": "○",
            "label": gettext("Match %(number)s") % {"number": number},
            "number": number,
            "where": f"{match.code} · {sides} · {match.stage.league.abbrev} {match.stage.name}",
            "url": self.url("soccer:match_edit", number=number),
            "row": self.url("soccer:match_entry_row", ref=number),
        }

    def run_item(self, run):
        team = f" · {run.team.name}" if run.team else ""
        return {
            "kind": "run",
            "pk": run.pk,
            "icon": "△",
            "label": gettext("Run %(number)s") % {"number": run.number},
            "where": f"{run.code}{team} · {run.stage.league.abbrev} {run.stage.name}",
            "url": judge_url(run),
        }

    def _numbered(self, queryset, q, item):
        """``queryset``'s rows whose number (or code) starts with ``q``, the exact one first."""
        number = parse_number(q)
        if number is not None:
            exact, starts = Q(number=number), Q(text__startswith=str(number))
            queryset = queryset.annotate(text=Cast("number", CharField()))
        else:
            exact, starts = Q(code__iexact=q), Q(code__istartswith=q)
        first = list(queryset.filter(exact)[:MATCH_LIMIT])
        rest = queryset.filter(starts).exclude(pk__in=[row.pk for row in first])
        rows = first + list(rest.order_by("number")[: MATCH_LIMIT - len(first)])
        return [{**item(row), "exact": row in first} for row in rows]

    def matches_and_runs(self, q):
        items = self._numbered(self._matches(), q, self.match_item)
        items += self._numbered(self._runs(), q, self.run_item)
        return sorted(items, key=lambda item: not item["exact"])[:MATCH_LIMIT]

    # -- teams: the team schedule is a public page of a visible tournament ------------------

    def _teams(self):
        return Team.objects.filter(league__tournament=self.tournament).select_related(
            "league__tournament"
        )

    def team_url(self, team):
        return self.url("tournament:team_schedule", abbrev=team.league.abbrev, team_pk=team.pk)

    def team_item(self, team, *, info=True):
        links = []
        if can_view_as_team(self.user, team, self.tournament):
            links.append({"label": gettext("Team portal"), "url": portal_url(team)})
        return {
            "kind": "team",
            "pk": team.pk,
            "icon": "◍",
            "label": team.name,
            "where": f"{team.league.abbrev} · {team.league.name}",
            "url": self.team_url(team),
            "lines": self.calendar_lines(team) if info else [],
            "links": links,
        }

    def calendar_lines(self, team):
        """The last, current and next things on the team's page (published ones only)."""
        schedule = team_schedule(team, public=True)
        now = timezone.now()
        rows = sorted(
            (row for row in schedule["upcoming"] + schedule["past"] if row.when),
            key=lambda row: row.when,
        )
        current = [r for r in rows if r.when <= now < (r.ends or r.when)]
        done = [r for r in rows if r.when <= now and r not in current]
        ahead = [r for r in rows if r.when > now]
        zone = tournament_tz(self.tournament)
        return [
            " · ".join(filter(None, [title, row.title, fmt_when(row.when, zone), row.venue]))
            for title, row in (
                (gettext("Last"), done[-1] if done else None),
                # The one that started last: a day-long event does not hide the match inside it.
                (gettext("Now"), current[-1] if current else None),
                (gettext("Next"), ahead[0] if ahead else None),
            )
            if row
        ]

    def teams(self, q):
        found = self._teams().filter(_words(q, "name")).order_by("name", "pk")[:LIMIT]
        return [self.team_item(team) for team in found]

    # -- people ----------------------------------------------------------------------------

    def people(self, q):
        """People the caller can already open: the person's page (volunteers, organizers and
        the sport's committee), the referee's page (who sees All referees in the sidebar) and a
        team's contacts (``teams.pii.view`` in the league). Merged by e-mail and name: a
        parent's address on a child's contact keeps the two apart. Up to ``LIMIT`` of each, so
        that neither hides the other."""
        found: dict = {}
        self._add_persons(found, q)
        self._add_contacts(found, q)
        return sorted(found.values(), key=lambda entry: entry["label"].lower())

    def _add_persons(self, found, q):
        organizes = Cap.VOLUNTEERS_MANAGE in self.staff.caps()
        referees = (
            self.staff.has_role
            and not is_below_committee(self.staff)
            and self.tournament.leagues.filter(league_type=Sport.SOCCER).exists()
        )
        if not organizes and not referees:
            return
        desk = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()
        people = (
            Person.objects.filter(_words(q, "first_name", "last_name"), tournament=self.tournament)
            .select_related("referee", "join_link")
            # All that person_in_scope reads, so a committee's search stays at a few queries
            # however many matching people are outside its sports.
            .prefetch_related(
                "join_link__roles",
                Prefetch("assignments", RoleAssignment.objects.select_related("role__league")),
            )
            .order_by("last_name", "first_name", "pk")
        )
        if not organizes:
            people = people.filter(referee__isnull=False)
        for person in share_leagues(people, self.tournament):
            if len(found) >= LIMIT:
                return
            opens_page = organizes and person_in_scope(self.staff, person)
            referee = getattr(person, "referee", None) if referees or opens_page else None
            if not opens_page and referee is None:
                continue
            # Without their page, the address is not the caller's to see: merging by it would show it.
            email = person.email if opens_page else ""
            entry = self._entry(found, email, f"person:{person.pk}", person.full_name)
            if opens_page:
                page = self.url("tournament:person_edit", pk=person.pk)
                roles = ", ".join(self._role_labels(person))
                entry["info"].append(" · ".join(filter(None, [person.get_status_display(), roles])))
                entry["links"].append({"label": gettext("Person page"), "url": page})
            if referee is not None:
                entry["info"].append(
                    gettext("Referee") if referee.active else gettext("Referee, not active")
                )
                entry["links"].append(
                    {
                        "label": gettext("Referee page"),
                        "url": self.url("tournament:referee_detail", pk=referee.pk),
                    }
                )
                entry["links"].append(
                    {
                        "label": gettext("Matches"),
                        "url": self.url("tournament:referee_matches", pk=referee.pk),
                    }
                )
            if desk and person.status == Person.Status.APPROVED:
                self._add_desk(entry, person)

    def _role_labels(self, person):
        """The roles of ``person`` that their page shows the caller (``VolunteerForm``): all for
        who may edit roles, else only those a committee may give."""
        organizer = may_edit_roles(self.user, self.tournament)
        sport = ""
        if Cap.TOURNAMENT_VOLUNTEERS_MANAGE not in self.staff.caps():
            sport = scope_sports(self.staff, person)[0]
        options = editable_options(self.tournament, sport, organizer=organizer)
        if not organizer:
            offered = {
                role.permission or str(role.pk)
                for role in offered_roles(self.user, self.tournament, HOST_OR_COMMITTEE)
            }
            options = [option for option in options if option.token in offered]
        held = assigned_tokens([person])[person.pk]
        return [option.label for option in options if option.token in held]

    def _add_desk(self, entry, person):
        """The On site desk and today's check-ins, only for who may check this person in today."""
        tournament = self.tournament
        if not (tournament.checkin_enabled or tournament.vouchers_enabled):
            return
        query = urlencode({"view": "onsite", "person": person.pk, "once": 1})
        entry["links"].append(
            {"label": gettext("On site"), "url": f"{self.url('tournament:people')}?{query}"}
        )
        today = local_today(tournament)
        if tournament.is_archived or not tournament.start_date <= today <= tournament.end_date:
            return
        for point in points_of_day(tournament, today):
            if _checkins_at(point, person, today).exists():
                entry["info"].append(gettext("Checked in at %(point)s") % {"point": point.name})
                continue
            entry["links"].append(
                {
                    "label": gettext("Check in at %(point)s") % {"point": point.name},
                    "post": self.url("tournament:onsite"),
                    "fields": {
                        "action": "checkin",
                        "person": person.pk,
                        "point": point.pk,
                        "day": today.isoformat(),
                    },
                }
            )

    def _add_contacts(self, found, q):
        leagues = [
            league
            for league in League.objects.filter(tournament=self.tournament)
            if Cap.TEAMS_PII_VIEW in self.staff.caps(league)
        ]
        if not leagues:
            return
        contacts = list(
            TeamContact.objects.filter(_words(q, "name"), team__league__in=leagues)
            .select_related("team__league__tournament")
            .order_by("name", "pk")[: LIMIT * 3]
        )
        contact_kinds.attach_names(self.tournament, contacts)
        rows = [
            (c.email, f"contact:{c.pk}", c.name, c.get_kind_display(), c.team) for c in contacts
        ]
        # The Teams list shows the mentor's name of a team without contacts.
        for team in self._teams().filter(
            _words(q, "mentor_name"), league__in=leagues, contacts__isnull=True
        )[:LIMIT]:
            rows.append(
                (team.mentor_email, f"mentor:{team.pk}", team.mentor_name, gettext("Mentor"), team)
            )
        room = len(found) + LIMIT
        for email, key, name, kind, team in rows:
            if len(found) >= room and self._key(email, key, name) not in found:
                continue
            entry = self._entry(found, email, key, name)
            entry["info"].append(f"{kind} · {team.name} ({team.league.abbrev})")
            label = gettext("Team page: %(team)s") % {"team": team.name}
            entry["links"].append({"label": label, "url": self.team_url(team)})
            query = urlencode({"league": team.league_id, "q": team.name, "once": 1})
            entry["links"].append(
                {
                    "label": gettext("Teams list: %(team)s") % {"team": team.name},
                    "url": f"{self.url('tournament:team_list_all')}?{query}",
                }
            )
            if Cap.LEAGUE_CONFIGURE in self.staff.caps(team.league):
                edit = self.url("tournament:team_edit", abbrev=team.league.abbrev, pk=team.pk)
                label = gettext("Edit team: %(team)s") % {"team": team.name}
                entry["links"].append({"label": label, "url": edit})

    @staticmethod
    def _key(email, key, name):
        return (email.lower(), name.casefold()) if email else key

    def _entry(self, found, email, key, name):
        return found.setdefault(
            self._key(email, key, name),
            {"kind": "person", "icon": "☺", "label": name, "info": [], "links": []},
        )


def _words(q, *fields):
    """Every word of ``q`` is in one of ``fields``."""
    query = Q()
    for word in q.split():
        any_field = Q()
        for name in fields:
            any_field |= Q(**{f"{name}__icontains": word})
        query &= any_field
    return query


def search(request, tournament, q) -> list[dict]:
    """Matches and runs for a number or code, else teams and people by name."""
    finder = Finder(request, tournament)
    items = finder.matches_and_runs(q)
    if len(q) >= 2:  # a team may be named "1337"; exact numbers stay first
        items += finder.teams(q) + finder.people(q)
    for item in items:
        if item["kind"] == "person":
            item["where"] = " · ".join(item.pop("info"))
    return items


class Places:
    """Which recorded places the caller may open today."""

    def __init__(self, request):
        self.request = request
        self._sidebars: dict = {}
        self._finders: dict = {}

    def tournament(self, slug):
        return tournaments_visible_to(self.request.user, self.request).filter(slug=slug).first()

    def finder(self, tournament):
        if tournament.slug not in self._finders:
            self._finders[tournament.slug] = Finder(self.request, tournament)
        return self._finders[tournament.slug]

    def sidebar(self, tournament) -> str:
        key = tournament.slug if tournament else ""
        if key not in self._sidebars:
            self._sidebars[key] = sidebar_html(self.request, tournament)
        return self._sidebars[key]

    def hrefs(self, tournament) -> set[str]:
        """Every link of the sidebar: the one rule for which pages the caller is offered."""
        found = re.findall(r'<a\b[^>]*?\bhref="([^"]*)"', self.sidebar(tournament))
        return {unescape(href) for href in found} | {reverse("core:whats_new")}

    def saved(self, tournament) -> list[dict]:
        """The caller's saved filtered lists that have no sidebar link of their own."""
        keys = UserPreference.objects.filter(
            user=self.request.user, tournament=tournament
        ).values_list("key", flat=True)
        links = self.hrefs(tournament)
        items = []
        for key in sorted(keys):
            base, _, sport = key.partition(":")
            if base not in _SAVED_TABS:
                continue
            label, view, parent = _SAVED_TABS[base]
            query = f"?sport={sport}" if sport else ""
            if reverse(parent, kwargs={"slug": tournament.slug}) + query not in links:
                continue
            where = gettext("Saved list")
            if sport:
                where = f"{where} · {Sport(sport).label}"
            url = reverse(view, kwargs={"slug": tournament.slug}) + query
            items.append({"kind": "page", "icon": "▤", "label": label, "where": where, "url": url})
        return items

    def show(self, entry: dict) -> dict | None:
        """``entry`` as the overlay lists it, or None when the caller may not open it now."""
        kind, url = entry.get("kind"), entry.get("url")
        if not isinstance(url, str) or not url_has_allowed_host_and_scheme(url, None):
            return None
        if not url.startswith("/"):
            return None
        try:
            match = resolve(urlsplit(url).path)
        except Resolver404:
            return None
        slug = match.kwargs.get("slug")
        tournament = None
        if slug:
            tournament = self.tournament(slug)
            if tournament is None:
                return None
        stored = {
            "kind": kind,
            "url": url,
            **{name: str(entry.get(name, ""))[:200] for name in ("label", "where", "icon")},
        }
        if kind == "tournament":
            if not tournament or url != reverse("tournament:dashboard", kwargs={"slug": slug}):
                return None
            stored.update(label=tournament.name, where=gettext("Tournament dashboard"))
        elif kind in ("match", "run", "team"):
            item = tournament and self._record(tournament, kind, entry.get("pk"))
            if not item:
                return None
            stored = item
        elif kind == "page":
            if match.namespace == "portal":
                if not self._portal(match.kwargs):
                    return None
            elif url not in self.hrefs(tournament) and (
                tournament is None or url not in {item["url"] for item in self.saved(tournament)}
            ):
                return None
        else:
            return None
        if tournament:
            stored.update(slug=slug, tournament=tournament.name)
        return stored

    def _record(self, tournament, kind, pk):
        if not isinstance(pk, int):
            return None
        finder = self.finder(tournament)
        queryset, item = {
            "match": (finder._matches, finder.match_item),
            "run": (finder._runs, finder.run_item),
            "team": (finder._teams, lambda team: finder.team_item(team, info=False)),
        }[kind]
        row = queryset().filter(pk=pk).first()
        return row and item(row)

    def _portal(self, kwargs):
        team = Team.objects.filter(
            pk=kwargs.get("team_pk"), league__tournament__slug=kwargs.get("slug")
        ).first()
        return team is not None and (
            linked_teams(self.request.user).filter(pk=team.pk).exists()
            or can_view_as_team(self.request.user, team)
        )


def recent_entries(user) -> list:
    row = UserPreference.objects.filter(user=user, tournament=None, key=RECENT_KEY).first()
    return row.value if row and isinstance(row.value, list) else []


def record(request, entry: dict) -> None:
    """Put ``entry`` first among the account's recent places, if the caller may open it. People
    are never kept (``Places.show`` knows no such kind)."""
    shown = Places(request).show(entry)
    if shown is None:
        return
    keys = ("kind", "url", "pk", "label", "where", "icon")
    keep = {name: shown[name] for name in keys if name in shown}
    older = [row for row in recent_entries(request.user) if row.get("url") != keep["url"]]
    UserPreference.objects.update_or_create(
        user=request.user,
        tournament=None,
        key=RECENT_KEY,
        defaults={"value": [keep, *older][:LIMIT]},
    )


def recents(request, places: Places) -> list[dict]:
    return [shown for entry in recent_entries(request.user) if (shown := places.show(entry))]


def open_state(request, slug: str | None, *, with_sidebar: bool) -> dict:
    """What the overlay shows before the user types: recent places, the saved lists of the
    tournament it is in (else the tournaments), and the sidebar for a page without one."""
    places = Places(request)
    tournament = places.tournament(slug) if slug else None
    state = {"recent": recents(request, places)}
    if tournament:
        state["saved"] = places.saved(tournament)
    else:
        visible = tournaments_visible_to(request.user, request).order_by(
            "-start_date", "name", "id"
        )
        state["tournaments"] = [
            {
                "kind": "tournament",
                "icon": "◈",
                "label": t.name,
                "where": gettext("Tournament dashboard"),
                "url": reverse("tournament:dashboard", kwargs={"slug": t.slug}),
            }
            for t in visible[:100]
        ]
    if with_sidebar:
        state["sidebar"] = places.sidebar(tournament)
    return state
