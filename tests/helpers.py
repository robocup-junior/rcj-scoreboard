"""Helpers shared by tests across apps."""

import datetime as dt
import html as _html
import json
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import OutboundEmail, Person, TeamEvent, Tournament
from core.notifications.passes import plan_due
from core.people.approval import seen_state
from core.roles import ROLES
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, open_field, slot_25

ANON_REDIRECT = "login"


def assert_access(client_for, url, *, method="get", data=None, **expected):
    """Assert each role's status for ``url``: ``role=code`` or ``role="login"`` (redirect)."""
    for role, want in expected.items():
        response = getattr(client_for(role), method)(url, data or {})
        if want == ANON_REDIRECT:
            assert response.status_code == 302, (role, response.status_code)
            assert "/accounts/login/" in response["Location"], role
        else:
            assert response.status_code == want, (role, response.status_code, want)


def get_home(client):
    """``/`` as reached from a page of the site (a same-site Referer): always Home, never the
    landing tournament ``/`` sends a fresh visit to (core/tests/test_active_tournament.py)."""
    return client.get("/", headers={"referer": "http://testserver/"})


def file_errors(parse, *args) -> list[str]:
    """Why an import parser refuses a whole file (``core.importing.read_table``)."""
    with pytest.raises(ValidationError) as refused:
        parse(*args)
    return refused.value.messages


def run_node(script, *args, cwd=None):
    """Run node and return the JSON it printed (``None`` when it printed nothing).

    ``script`` is a ``Path`` to a script file (``args`` are passed to it) or a source string for
    ``node -e``. Skips when node is missing; a non-zero exit fails with node's stderr.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    command = [node, str(script), *args] if isinstance(script, Path) else [node, "-e", script]
    result = subprocess.run(command, capture_output=True, text=True, cwd=cwd)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def give_permission(user, tournament, key, *, by=None):
    """Give ``user`` the permission set ``key`` in ``tournament`` the way the app does: their
    approved Person there holds the tournament's role with that ``permission``. Returns the
    ``RoleAssignment``."""
    from core.people.service import grant_permission

    return grant_permission(user, tournament, key, by=by)[0]


def permission_assignments(tournament, user=None, key=None):
    """The role assignments carrying a permission in ``tournament`` (of ``user``, of ``key``),
    whatever the person's status: what was written, not what counts."""
    from core.people.models import RoleAssignment

    rows = RoleAssignment.objects.filter(person__tournament=tournament).exclude(role__permission="")
    if user is not None:
        rows = rows.filter(person__user=user)
    if key is not None:
        rows = rows.filter(role__permission=key)
    return rows


def held_keys(tournament, user) -> set[str]:
    """The permission keys ``user`` was given in ``tournament`` (none without an account)."""
    if user is None:
        return set()
    return set(permission_assignments(tournament, user).values_list("role__permission", flat=True))


def join_settings_token(tournament, fields=None) -> str:
    """The ``token`` a join settings form renders now for ``fields`` (all three by default)."""
    from core.forms.join import JoinSettingsForm

    names = fields or JoinSettingsForm.Meta.fields
    return JoinSettingsForm(instance=tournament, fields=names)["token"].value()


def switch_off_join_links(tournament) -> None:
    """Turn off every join link of ``tournament``, one save each."""
    for link in tournament.join_links.all():
        link.active = False
        link.save()


def link_keys(link) -> list[str]:
    """The permission keys of a join link's roles, in role order."""
    from core.people.default_roles import in_role_order

    return [role.permission for role in in_role_order(link.roles.all())]


def roles(tournament, *keys) -> list:
    """The tournament's roles carrying the permission ``keys`` (created where missing)."""
    from core.people.service import permission_role
    from core.roles import ROLES

    return [permission_role(tournament, key) for key in ROLES if key in keys]


def make_scorer(tournament, user=None):
    """The results desk: a sport-wide Rescue judge plus the Soccer committee, which holds results
    entry for every match (a referee does not). Returns the user."""
    from core.tests.factories import UserFactory

    user = user or UserFactory()
    for role in ("rescue.judge", "soccer.committee"):
        give_permission(user, tournament, role)
    return user


def assert_not_saved(response, field_id=None):
    """Assert a failed save: status 400 and the "Not saved" summary, linking ``field_id`` if set."""
    html = response.content.decode()
    assert response.status_code == 400
    assert "data-error-summary" in html
    assert "Not saved" in html
    if field_id:
        assert f'<a href="#{field_id}" class="alert-link jump-link">' in html


def make_caller(kind, tournament, *, match=None):
    """A principal of ``kind`` relative to ``tournament`` (see ``CALLER_KINDS``).

    ``assigned_referee`` needs the ``match`` the referee is assigned to.
    """
    from django.contrib.auth.models import AnonymousUser

    from core.tests.factories import RegionAdminFactory, UserFactory
    from core.tests.factories import TournamentMembershipFactory as Membership

    if kind == "anon":
        return AnonymousUser()
    if kind == "none":
        return None
    if kind in ("superuser", "inactive_superuser"):
        return UserFactory(is_superuser=True, is_staff=True, is_active=kind == "superuser")
    if kind not in CALLER_KINDS:
        raise ValueError(kind)
    user = UserFactory(is_active=kind != "inactive_host")
    if kind == "region_admin":
        RegionAdminFactory(user=user, region=tournament.region)
    elif kind == "foreign_admin":
        RegionAdminFactory(user=user, region="usa" if tournament.region != "usa" else "japan")
    elif kind == "scorer":
        make_scorer(tournament, user)
    elif kind in ("host", "inactive_host"):
        Membership(user=user, tournament=tournament, role="host")
    elif kind in ROLES:
        give_permission(user, tournament, kind)
    elif kind == "reviewer_row":
        _add_reviewer_rows(user, tournament)
    elif kind in ("referee", "assigned_referee"):
        _link_referee(user, tournament, match if kind == "assigned_referee" else None)
    elif kind == "junior_exec":
        _add_junior_exec(user, tournament)
    _assign_reviewer_rows(user, tournament)
    return user


def _assign_reviewer_rows(user, tournament):
    """Only assigned reviewers cover a document: a reviewer is assigned to every rubric section
    of the tournament's documents, for all teams."""
    from documents.models import ReviewAssignment, ReviewBlock, Reviewer

    for row in Reviewer.objects.filter(user=user, league__tournament=tournament):
        for block in ReviewBlock.objects.filter(document__league=row.league):
            ReviewAssignment.objects.get_or_create(review_block=block, reviewer=row, team=None)


def _add_reviewer_rows(user, tournament):
    """A reviewer row in every rescue league, added by hand: no ``rescue.reviewer`` grant."""
    from core.models import League
    from documents.tests.factories import ReviewerFactory

    for league in League.objects.filter(tournament=tournament, league_type=League.Type.RESCUE):
        ReviewerFactory(user=user, league=league)


def _add_junior_exec(user, tournament):
    """A member of the tournament's junior execs group (``core.people.role_edit``)."""
    from core.people.approval_models import ApprovalGroup

    group, _ = ApprovalGroup.objects.get_or_create(
        tournament=tournament, name="Junior execs", kind=ApprovalGroup.Kind.JUNIOR_EXECS
    )
    group.members.create(user=user)


def _link_referee(user, tournament, match):
    from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

    referee = RefereeFactory(tournament=tournament, person__user=user)
    if match is not None:
        MatchRefereeFactory(match=match, referee=referee)


CALLER_KINDS = (
    "anon",
    "none",
    "viewer",  # authenticated, no membership anywhere
    "scorer",  # the results desk: sport-wide Rescue judge + Soccer committee
    "host",
    "inactive_host",
    "region_admin",
    "foreign_admin",  # admin of some other region
    "superuser",
    "inactive_superuser",
    *ROLES,  # holds the role carrying that permission set
    "reviewer_row",  # a Reviewer row mirroring a grant
    "referee",  # linked to a Referee of the tournament, assigned to no match
    "assigned_referee",  # the same, assigned to the ``match`` passed to make_caller
    "junior_exec",  # in the junior execs group (core.people.role_edit), no seat
)


#: What the audit layer derives for every tournament entry (``core.activity.tags``), on top
#: of its markers. A named ``event`` is kept: a marker may set it, and it is rare.
DERIVED_KEYS = frozenset({"unchanged", "involves", "category", "source", "tag_v"})


def entry_markers(entry) -> dict:
    """An audit entry's ``additional_data`` without the record snapshot (``unchanged``) and
    the filter tags derived for every entry (``DERIVED_KEYS``)."""
    return {k: v for k, v in entry.additional_data.items() if k not in DERIVED_KEYS}


def legacy_audience(data: dict) -> dict:
    """An old-shape scope in an event payload (``disciplines``, ``leagues``, ``teams``,
    ``staff_referees``, ``staff_users``: ids) as the audience tree's POST (``audience``: the
    value encoding of ``core.audience``), and its one ``kind`` as the ticked category. Nothing
    selected is Everyone, as it was."""
    data = dict(data)
    if kind := data.pop("kind", None):
        data.setdefault("categories", [kind])
    disciplines = data.pop("disciplines", None) or []
    leagues = data.pop("leagues", None) or []
    teams = data.pop("teams", None) or []
    referees = data.pop("staff_referees", None) or []
    users = data.pop("staff_users", None) or []
    values = [f"d:{d}" for d in disciplines]
    values += [f"l:teams:{getattr(v, 'pk', v)}" for v in leagues]
    values += [f"t:{getattr(v, 'pk', v)}" for v in teams]
    values += [f"r:{getattr(v, 'pk', v)}" for v in referees]
    values += [f"u:{getattr(v, 'pk', v)}" for v in users]
    if not (disciplines or leagues or teams) and "audience" not in data:
        values.append("everyone")
    if "audience" not in data:
        data["audience"] = values
    return data


def scope_audience(*, disciplines=(), leagues=(), teams=(), staff_referees=(), staff_users=()):
    """The audience of a to-be-saved calendar item for these rows; none of them is every team."""
    from core.audience import Audience

    return Audience.of_scope(
        disciplines=disciplines,
        leagues={league.pk: league.league_type for league in leagues},
        teams={team.pk: team.league.league_type for team in teams},
        referees=[referee.pk for referee in staff_referees],
        users=[user.pk for user in staff_users],
    )


def as_edit_event(data: dict) -> dict:
    """An old-shape event payload as the edit screen's POST: the event is its one placed item in
    ``items_json`` (there are no Day, Start or End fields, P-C16')."""
    import json

    data = legacy_audience(data)
    start, end = data.pop("starts_at", None), data.pop("ends_at", None)
    if hasattr(start, "strftime"):
        start, end = start.strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M")
    tables = data.pop("tables", None) or ([data["field"]] if data.get("field") else [])
    data.pop("field", None)
    item = {"start": start, "end": end, "tables": tables}
    data["items_json"] = json.dumps([item]) if start else ""
    return data


def as_add_events(data: dict) -> dict:
    """An old-shape event payload (``starts_at``, ``ends_at``, ``field`` ...) as the Add events
    screen's POST: the same event as one placed item in ``items_json`` (P-C16)."""
    import json

    data = legacy_audience(data)
    start, end = data.pop("starts_at", None), data.pop("ends_at", None)
    if hasattr(start, "strftime"):
        start, end = start.strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M")
    tables = data.pop("tables", None) or ([data["field"]] if data.get("field") else [])
    data.pop("field", None)
    data.pop("status", None)
    item = {"start": start, "end": end, "tables": tables}
    data.setdefault("when", "once")
    data.setdefault("length", 15)
    data["items_json"] = json.dumps([item]) if start else ""
    return data


def publish_items(client, tournament, items, verb="publish", **extra):
    """The publish pop-up's write: ``items`` are ``("event", pk)`` / ``("match", pk)`` pairs."""
    import json

    from django.urls import reverse

    from tests.calendar_tokens import with_tokens

    url = reverse("tournament:calendar_publish", kwargs={"slug": tournament.slug})
    return client.post(
        url,
        json.dumps(
            with_tokens(
                {"verb": verb, "items": [{"kind": k, "id": i} for k, i in items], **extra},
                client,
                url,
            )
        ),
        content_type="application/json",
    )


def publish_keys(response) -> list[str]:
    """The item keys the old publish page hands to the calendar (``calendar/?publish=...``)."""
    from urllib.parse import parse_qs, urlparse

    assert response.status_code == 302 and "/calendar/" in response["Location"], response
    query = parse_qs(urlparse(response["Location"]).query)
    return [k for k in (query.get("publish") or [""])[0].split(",") if k]


_PICK_ROW = re.compile(
    r"data-pl-row[^>]*>\s*<input ([^>]*)>\s*(?:<label[^>]*>(.*?)</label>)?", re.S
)


def pick_rows(page, name):
    """The rows of the pick list named ``name`` on ``page`` (the HTML): a list of
    ``(value, label, checked)``, in page order. A pick list replaced a drop-down, so this is
    what a test reads where it read the ``<option>``s."""
    rows = []
    for attrs, label in _PICK_ROW.findall(page):
        if f'name="{name}"' not in attrs:
            continue
        value = re.search(r'value="([^"]*)"', attrs)
        rows.append(
            (
                _html.unescape(value.group(1)) if value else "",
                _html.unescape(re.sub(r"<[^>]+>", "", label or "")).strip(),
                " checked" in attrs,
            )
        )
    return rows


def picked(page, name):
    """The value ticked in the pick list ``name`` of ``page`` (``None``: nothing ticked)."""
    return next((value for value, _label, checked in pick_rows(page, name) if checked), None)


def decide_data(person, decision, **data) -> dict:
    """What a decide button on ``person``'s application posts from a page loaded now:
    ``decision``, the ``seen`` state (``core.people.approval.seen_state``) and ``data``."""
    fresh = Person.objects.select_related("tournament").get(pk=person.pk)
    return {"decision": decision, "seen": seen_state(fresh, fresh.tournament.approval_mode), **data}


class _Forms(HTMLParser):
    """The forms of a page: each one's action, the values it posts (hidden inputs and ticked
    boxes) and the values of its ``decision`` buttons."""

    def __init__(self, page):
        super().__init__()
        self.forms, self.form = [], None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.form = {"action": attrs.get("action"), "fields": {}, "decisions": []}
            self.forms.append(self.form)
        elif self.form is None or "disabled" in attrs:
            return
        elif tag == "input" and attrs.get("name"):
            kind = attrs.get("type")
            if kind == "hidden" or (kind == "checkbox" and "checked" in attrs):
                self.form["fields"].setdefault(attrs["name"], []).append(attrs.get("value", ""))
        elif tag == "button" and attrs.get("name") == "decision":
            self.form["decisions"].append(attrs.get("value"))

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None


def submitted(page, action, decision) -> dict:
    """What pressing the ``decision`` button of the form posting to ``action`` on ``page`` (the
    HTML) posts, as a browser would: its hidden inputs, its ticked boxes and the button."""
    for form in _Forms(page).forms:
        if form["action"] == action and decision in form["decisions"]:
            return {**form["fields"], "decision": decision}
    raise AssertionError(f"No form posts decision={decision} to {action}")


def form_data(page, action) -> dict:
    """What the first form posting to ``action`` on ``page`` (the HTML) posts as it is: its
    hidden inputs and ticked boxes."""
    for form in _Forms(page).forms:
        if form["action"] == action:
            return dict(form["fields"])
    raise AssertionError(f"No form posts to {action}")


def shown_rules(page) -> dict:
    """What the volunteer application rules form on ``page`` (the Settings tab's response) posts
    as it was loaded: each field's shown value."""
    form = page.context["rules_form"]
    return {name: "" if (value := form[name].value()) is None else value for name in form.fields}


def _wait_until_blocked(pid, timeout=10):
    deadline = time.monotonic() + timeout
    with connection.cursor() as cursor:
        while time.monotonic() < deadline:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE pid = %s AND NOT granted", [pid])
            if cursor.fetchone()[0]:
                return
            time.sleep(0.02)
    raise AssertionError("the writer never waited on a lock")


def race(tournament, write, *, archive=True, while_blocked=None):
    """Run ``write`` in a thread while this thread holds the tournament row lock.

    With ``archive``, the locked row is archived the way ``TournamentArchiveView`` does
    it. ``while_blocked`` runs once the writer waits on a lock, before the lock is
    released. Returns what ``write`` returned.
    """

    def lock_tournament():
        locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
        if archive:
            locked.is_archived = True
            locked.save(update_fields=["is_archived", "updated_at"])

    return race_writes(lock_tournament, write, while_blocked=while_blocked)


def unchanged_post(form):
    """What the page posts when Save is pressed without edits, its hidden edit token included."""
    data = {}
    for field in form:
        value = field.value()
        data[field.html_name] = "" if value is None else value
    return data


def team_edit_token(team):
    """The snapshot an editor opening this team now would post."""
    from core.forms.team import TeamEditForm

    return TeamEditForm(instance=team)["token"].value()


def stage_entry_tokens(entries):
    """The inline group / seed rows' tokens as a Fixtures page opened now renders them."""
    from core.models import StageEntry
    from soccer.stages.forms import StageEntryBulkFormSet

    rows = StageEntry.objects.filter(pk__in=[e.pk for e in entries])
    return {form.instance: form["token"].value() for form in StageEntryBulkFormSet(queryset=rows)}


def race_writes(first, second, *, while_blocked=None):
    """Commit the first transaction only once the other writer waits for its lock."""
    started = threading.Event()
    pid = {}

    def run():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid["writer"] = cursor.fetchone()[0]
            started.set()
            return second()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first()
            future = pool.submit(run)
            assert started.wait(timeout=5)
            _wait_until_blocked(pid["writer"])
            if while_blocked is not None:
                while_blocked()
        return future.result(timeout=10)


def venue_screen_world(t, stage):
    """For the venue screen: IR (the ``stage`` fixture's soccer league) and RL (Rescue) each with
    a slot at 10:00 on field T1, SV with one that is never chosen, and one published interview of
    an IR and an RL team."""
    import datetime

    from core.models import Stage, TeamEvent, tournament_tz
    from core.publish.state import set_published
    from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
    from rescue.tests.factories import RescueRunFactory
    from soccer.tests.factories import MatchFactory

    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
    field = FieldFactory(tournament=t, name="T1")
    match = MatchFactory(stage=stage, scheduled_start=start, field=field)
    rescue = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    run = RescueRunFactory(
        stage=StageFactory(
            league=rescue, league_app="rescue", stage_type="line", status=Stage.Status.OPEN
        ),
        start_time=start,
        team=TeamFactory(league=rescue),
    )
    other = LeagueFactory(tournament=t, abbrev="SV")
    MatchFactory(stage=StageFactory(league=other), scheduled_start=start, field=field)
    talk = TeamEvent.objects.create(
        tournament=t,
        kind="interview",
        name="Joint interview",
        public=True,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    talk.teams.add(match.home_team, run.team)
    set_published([talk], "publish")


# --- the calendar page ----------------------------------------------------------------------


def page(tournament, **query):
    """The calendar page URL of ``tournament`` with ``query``."""
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def data_of(response):
    """The calendar data (``cal-data``) a calendar page response carries."""
    html = response.content.decode()
    raw = re.search(r'<script id="cal-data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(raw.group(1))


def event(tournament, *, teams=(), leagues=(), disciplines="", hour=14, **fields):
    table = fields.pop("field", None)
    row = TeamEvent.objects.create(
        tournament=tournament,
        disciplines=disciplines,
        **{
            "name": "Calendar item",
            "kind": "briefing",
            "starts_at": at(tournament, hour),
            "ends_at": at(tournament, hour, 30),
            "published_at": timezone.now(),
            **fields,
        },
    )
    row.teams.set(teams)
    row.leagues.set(leagues)
    if table:
        row.fields.set([table])
    return row


def calendar_world(tournament, league, stage):
    """Two soccer leagues (IR with Alpha v Beta at 9:00 on Table 1, VIS with Gamma v Delta at
    9:25 on Table 2) and a Rescue league with team Rho, for the calendar page tests."""
    slot_25(tournament)
    w = type("W", (), {})()
    w.t, w.ir = tournament, league
    w.rescue = LeagueFactory(
        tournament=tournament, abbrev="RMZ", name="Rescue Maze", league_type="rescue"
    )
    w.vis = LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision", league_type="soccer")
    vstage = StageFactory(league=w.vis, name="Round 1", stage_type="round_robin")
    w.alpha, w.beta = (
        TeamFactory(league=league, name="Alpha"),
        TeamFactory(league=league, name="Beta"),
    )
    w.gamma, w.delta = (
        TeamFactory(league=w.vis, name="Gamma"),
        TeamFactory(league=w.vis, name="Delta"),
    )
    w.rho = TeamFactory(league=w.rescue, name="Rho")
    w.f1 = open_field(tournament, name="Table 1")
    w.f2 = open_field(tournament, name="Table 2")
    w.m1 = MatchFactory(
        stage=stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=w.f1,
        scheduled_start=at(tournament, 9),
        duration=dt.timedelta(minutes=25),
    )
    w.m2 = MatchFactory(
        stage=vstage,
        home_team=w.gamma,
        away_team=w.delta,
        field=w.f2,
        scheduled_start=at(tournament, 9, 25),
        duration=dt.timedelta(minutes=25),
    )
    return w


def emptied_filter_bar(response) -> dict:
    """What a page's saved filter bar sends with no box ticked: only its hidden inputs."""
    bar = re.search(r'<form class="fbar-row".*?</form>', response.content.decode(), re.S)[0]
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', bar))


def queue_due(now) -> int:
    """Run the notifier's planners as a pass does; how many messages they queued."""
    before = OutboundEmail.objects.count()
    _, problem = plan_due(now)
    assert not problem
    return OutboundEmail.objects.count() - before
