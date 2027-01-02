"""The settings of the to-dos: every to-do has some, which row counts, the pages that edit them,
what a save stores."""

import ast
from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.models import ReminderRule
from core.notifications import reminders
from core.people.todo import ALL, CATEGORIES
from core.scopes import staff_snapshot
from core.setup import todo_rules, wizard
from core.setup.todo import TodoContext, Urgency, next_step, tournament_todo, visible_items
from core.setup.todo_rules import GROUPS, NOW, TodoKind, TodoRules, Value, kind_of, save_rule
from core.tests.factories import LeagueFactory
from soccer.schedule import clash_notices, clearance
from soccer.schedule import warnings as registry

pytestmark = pytest.mark.django_db

KINDS = (
    TodoKind("t_silent", "No live score", after_s=60, lowest=45, highest=900, unit="the update"),
    TodoKind("t_referees", "Too few referees", before=240, lowest=15, due="the match", urgent=True),
    TodoKind("t_contact", "A team has no contact", due="the first day"),
    TodoKind("t_ended", "The stage is over", since="the last result"),
    TodoKind("t_mail", "Mail refused", limit=5, lowest=0, highest=50, unit="attempts", site=True),
)


def _sources():
    """Every module that builds a to-do: it calls ``ctx.item`` (without a step that raises)."""
    for app in ("core", "soccer", "rescue", "documents", "interviews", "inspection"):
        for path in (settings.BASE_DIR / app).rglob("*.py"):
            if "tests" not in path.parts and "ctx.item(" in (text := path.read_text()):
                yield text


@pytest.fixture
def kinds(monkeypatch):
    monkeypatch.setattr(todo_rules, "KINDS", (*todo_rules.KINDS, *KINDS))
    todo_rules.kinds.cache_clear()
    yield
    todo_rules.kinds.cache_clear()


def _text(node):
    if isinstance(node, ast.JoinedStr):  # f"shared_place_{place}" stands for "shared_place_1"
        return "".join(
            getattr(part, "value", 1) if isinstance(part, ast.Constant) else "1"
            for part in node.values
        )
    if isinstance(node, ast.Attribute):  # step=registry.REFEREE_OVERLAP
        module = {"registry": registry, "clearance": clearance}.get(getattr(node.value, "id", ""))
        return getattr(module, node.attr, None)
    return node.value if isinstance(node, ast.Constant) else None


def _literal_steps(source):
    """The steps a module names: ``step="x"``, ``"step": "x"`` and the first argument of the
    helpers ``add`` and ``stage_item``."""
    for node in ast.walk(ast.parse(source)):
        found = None
        if isinstance(node, ast.keyword) and node.arg == "step":
            found = _text(node.value)
        elif isinstance(node, ast.Dict):
            pairs = zip(node.keys, node.values, strict=True)
            found = next((_text(value) for key, value in pairs if _text(key) == "step"), None)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("add", "stage_item"):
            found = _text(node.args[0]) if node.args else None
        if found:
            yield found


def test_every_to_do_has_a_kind_in_an_area():
    """A step without a kind has no line on the settings page. The families of steps that are
    built from a list are checked by that list."""
    literal = {step for source in _sources() for step in _literal_steps(source)}
    literal -= {"volunteer_1", "wizard_1"}  # f"wizard_{step.key}": the lists below
    assert len(literal) > 30  # the search finds them
    steps = literal | {
        "dead_screen",
        *(f"volunteer_{key}" for key, _label in CATEGORIES if key != ALL),
        *(f"wizard_{step.key}" for step in wizard.STEPS),
        *clash_notices.KINDS,
    }
    kinds = todo_rules.kinds().values()
    assert {step for step in steps if kind_of(step) is None} == set()
    assert {kind.step for kind in kinds if kind.group not in GROUPS} == set()
    assert {kind.step for kind in kinds} - {kind_of(step).step for step in steps} == {NOW}


def _set(tournament, step, *entries, **where):
    return ReminderRule.objects.create(
        tournament=tournament, category=f"todo.{step}", reminders=list(entries), **where
    )


def test_the_most_specific_row_counts(kinds, tournament, league, django_assert_num_queries):
    def seconds():
        return TodoRules.load(tournament).after("t_silent", league).total_seconds()

    assert seconds() == 60
    _set(None, "t_silent", {"after_s": 90})
    assert seconds() == 90
    _set(tournament, "t_silent", {"after_s": 120})
    assert seconds() == 120
    _set(tournament, "t_silent", {"after_s": 5000}, discipline=league.league_type)
    assert seconds() == 900  # kept within the kind's bounds
    _set(tournament, "t_silent", league=league)
    rules = TodoRules.load(tournament)
    with django_assert_num_queries(0):
        assert not rules.on("t_silent", league)
        assert rules.after("t_silent") == timedelta(seconds=120)


def test_a_site_to_do_ignores_tournaments_and_reminders_ignore_to_dos(kinds, tournament):
    ReminderRule.objects.filter(tournament=tournament).delete()
    _set(tournament, "t_mail", {"limit": 9})
    ReminderRule.objects.create(tournament=tournament)  # the calendar's wildcard: no reminders
    rules = TodoRules.load(tournament)
    assert rules.limit("t_mail") == 5
    assert rules.on("t_contact")
    assert [r.category for r in reminders.load_rules(tournament)] == [""]


def test_a_value_at_the_default_leaves_no_row(kinds, tournament, host):
    save_rule(tournament, "t_referees", Value(True, 60), by=host)
    save_rule(tournament, "t_contact", Value(False, None), by=host)
    assert TodoRules.load(tournament).before("t_referees") == timedelta(hours=1)
    assert not TodoRules.load(tournament).on("t_contact")
    save_rule(tournament, "t_referees", Value(True, 240, mail="once"), by=host)
    save_rule(tournament, "t_contact", Value(True, None), by=host)
    assert not ReminderRule.objects.filter(category__startswith="todo.").exists()


def _posted(page):
    form = page.context["form"]
    data = {name: form[name].value() for name in form.fields}
    return {name: value for name, value in data.items() if value not in (False, None)}


def test_hosts_change_their_tournaments_numbers(kinds, tournament, host_client, host):
    url = reverse("tournament:todo_settings", args=[tournament.slug])
    page = host_client.get(url)
    data = _posted(page)
    assert "n_t_mail" not in data  # the site's own to-dos are not theirs
    assert (data["n_t_referees"], data["u_t_referees"]) == (4, "hours")
    data |= {"n_t_referees": "90", "u_t_referees": "minutes", "w_t_referees": "2"}
    del data["on_t_contact"]
    assert data["u_t_ended"] == "asap" and "n_t_ended" not in data
    data["u_t_ended"] = "minutes"

    empty = host_client.post(url, data)
    assert empty.context["form"].errors == {"n_t_ended": ["Enter a number."]}
    data["n_t_ended"] = "20"
    assert host_client.post(url, data | {"n_t_silent": "20"}).status_code == 400
    assert not ReminderRule.objects.filter(category__startswith="todo.").exists()
    assert host_client.post(url, data).status_code == 302
    rules = TodoRules.load(tournament)
    assert rules.before("t_referees") == timedelta(minutes=90)
    assert rules.now_window("t_referees") == timedelta(hours=2)
    assert rules.now_window("t_contact") == timedelta(hours=4)  # as all to-dos
    assert not rules.on("t_contact")
    assert rules.value("t_ended").number == 20 * 60

    assert "Use the default: Too few referees" in host_client.get(url).content.decode()
    assert host_client.post(url, _posted(host_client.get(url)) | {"reset": "t_referees"})
    assert TodoRules.load(tournament).before("t_referees") == timedelta(hours=4)

    stale = host_client.post(url, data | {"n_t_referees": "30"})
    assert stale.status_code == 409
    assert str(host.get_full_name() or host) in stale.content.decode()
    assert stale.context["form"]["n_t_referees"].value() == "30"


def test_site_admins_change_the_defaults(kinds, tournament, admin_client):
    url = reverse("core:todo_settings")
    data = _posted(admin_client.get(url)) | {"n_t_mail": "0", "n_t_silent": "2"}
    data["u_t_silent"] = "minutes"
    assert admin_client.post(url, data).status_code == 302
    rules = TodoRules.load(tournament)
    assert rules.limit("t_mail") == 0
    assert rules.after("t_silent") == timedelta(minutes=2)
    entries = LogEntry.objects.get_for_model(ReminderRule)
    assert {e.additional_data["scope"] for e in entries} == {"site"} and entries.count() == 2


def test_a_host_does_not_pin_an_old_default(kinds, tournament, host_client):
    """The page showed the site's default, which changed before the host saved another line."""
    url = reverse("tournament:todo_settings", args=[tournament.slug])
    data = _posted(host_client.get(url)) | {"n_t_silent": "90", "u_t_silent": "seconds"}
    _set(None, "t_referees", {"before": 60})
    assert host_client.post(url, data).status_code == 409


def test_when_a_to_do_appears_and_moves_to_now(kinds, tournament, host):
    """Any kind with a due time can appear later and move to Now at a time of its own."""
    staff = staff_snapshot(host, tournament)

    def item(days_before):
        ctx = TodoContext.load(tournament, staff=staff, leagues=[])
        ctx.now = ctx.event_start - timedelta(days=days_before)
        return ctx.item(
            key="x",
            league=None,
            stage=None,
            phase=0,
            title="",
            hint="",
            url=None,
            cap=None,
            required=True,
            due=ctx.event_start,
            done=False,
            step="t_contact",
        ), ctx.now

    def listed(days_before):
        found, now = item(days_before)
        return [i.urgency(now) for i in visible_items([found], staff)]

    assert listed(30) == listed(1) == [Urgency.BEFORE_EVENT]
    save_rule(tournament, "t_contact", Value(number=7 * 1440, now=2 * 1440), by=host)
    assert listed(8) == [] and listed(6) == [Urgency.BEFORE_EVENT] and listed(1) == [Urgency.NOW]
    early, _now = item(8)
    assert next_step([early], staff) == early  # the league's next step stays
    save_rule(tournament, "t_contact", Value(on=False), by=host)
    assert listed(1) == []


def test_a_to_do_appears_some_time_after_its_event(kinds, tournament, host):
    save_rule(tournament, "t_ended", Value(number=1200), by=host)
    rules, now = TodoRules.load(tournament), timezone.now()
    shown = [
        rules.appears("t_ended", None, None, now, now - timedelta(minutes=ago)) for ago in (19, 20)
    ]
    assert shown == [False, True]
    assert rules.appears("t_ended", None, None, now)  # when it happened is not known


def test_a_line_at_the_common_start_of_now_follows_it(kinds, tournament, host_client):
    """Every line shows the common 4 hours as its own value; a save must not store it as one."""
    url = reverse("tournament:todo_settings", args=[tournament.slug])
    data = _posted(host_client.get(url)) | {f"n_{NOW}": "6"}
    assert data["w_t_contact"] == 4
    assert host_client.post(url, data).status_code == 302
    assert TodoRules.load(tournament).now_window("t_contact") == timedelta(hours=6)
    assert ReminderRule.objects.filter(category__startswith="todo.").count() == 1
    # The site's own number for a line may be the same as the common one: still left alone.
    _set(None, "t_contact", {"now": 360})
    assert host_client.post(url, _posted(host_client.get(url))).status_code == 302
    assert ReminderRule.objects.filter(tournament=tournament).count() == 1


def test_a_host_goes_from_a_to_do_to_its_settings(tournament, league, host_client, client_for):
    dashboard = reverse("tournament:dashboard", args=[tournament.slug])
    link = "?kind=teams#kind-teams"
    committee = client_for("soccer.committee").get(dashboard).content.decode()
    assert "Add the teams" in committee and link not in committee
    assert link in host_client.get(dashboard).content.decode()
    settings_page = reverse("tournament:todo_settings", args=[tournament.slug])
    page = host_client.get(settings_page + "?kind=teams")
    assert page.context["open_group"] == kind_of("teams").group


def test_a_league_has_settings_of_its_own(kinds, tournament, host_client, host):
    """Set for all of soccer, then for one league of it; the page says where a value comes from."""
    soccer, other = (LeagueFactory(tournament=tournament, abbrev=code) for code in ("SV", "SL"))
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    page = reverse("tournament:todo_settings", args=[tournament.slug])

    def lines(where):
        rows = host_client.get(page, {"where": where}).context["form"].rows
        return {row["kind"].step: row for row in rows}

    def save(where, **changes):
        url = f"{page}?where={where}"
        response = host_client.post(url, _posted(host_client.get(url)) | changes)
        assert response.status_code == 302 and response["Location"] == url

    save("soccer", n_t_referees="8")
    save(soccer.pk, n_t_referees="1")
    rules = TodoRules.load(tournament)
    hours = [rules.before("t_referees", lg) / timedelta(hours=1) for lg in (soccer, other, rescue)]
    assert hours == [1, 8, 4] and rules.before("t_referees") == timedelta(hours=4)

    line = lines(soccer.pk)["t_referees"]
    assert (line["source"], line["default"], line["own"]) == (
        "Soccer",
        "8 hours, Now from 4 hours",
        True,
    )
    assert lines("")["t_referees"]["narrower"] == ["Soccer", "SV"]
    # Only what a league of that sport has.
    assert "swiss_round" in lines("soccer") and "swiss_round" not in lines(rescue.pk)
    assert not {"wizard_basics", "volunteer_held", "dead_screen", "referees", "t_mail"} & set(
        lines("soccer")
    )
    save(soccer.pk, reset="t_referees")
    assert TodoRules.load(tournament).before("t_referees", soccer) == timedelta(hours=8)
    assert host_client.get(page, {"where": "0"}).status_code == 404


def test_a_later_wizard_step_leaves_the_leagues_own_item(tournament, league, host):
    """The wizard's to-do stands for the leagues' "Add the teams", but not before it shows."""
    wizard.enable(tournament)

    def listed():
        staff = staff_snapshot(host, tournament)
        now = TodoContext.load(tournament, staff=staff).event_start - timedelta(days=30)
        grouped = tournament_todo(tournament, staff=staff, now=now)
        items = [item for items in grouped.values() for item in items]
        return {i.step for i in visible_items(items, staff)} & {"teams", "wizard_teams"}

    assert listed() == {"wizard_teams"}
    save_rule(tournament, "wizard_teams", Value(number=7 * 1440), by=host)
    assert listed() == {"teams"}
