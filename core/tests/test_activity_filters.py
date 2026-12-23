"""Activity filters (#399 PR 3): league, team, referee, match, field, event, source, category."""

import csv
import io
import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.db import connection
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.activity.audit import audit_context, import_context, log_change
from core.activity.backfill import pending
from core.activity.page import ActivityFilter, activity_queryset, involves_q
from core.management.commands.backfill_activity_tags import Command  # noqa: F401
from core.models import UserPreference
from core.tests import factories
from core.tests.activity_tags_helpers import _scheduled_match
from inspection.tests import factories as isf
from soccer.tests import factories as soccer_factories
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

UPDATE = LogEntry.Action.UPDATE


def url(tournament, name="activity"):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def reprs(response):
    return {e.object_repr for e in response.context["page_obj"]}


@pytest.fixture
def world(tournament, scorer_client):
    """Two leagues. A match in league A with a referee and a field, its result entered through
    the web; a robot inspection for a home team; a setup-category line written during the
    match (a module swap); an imported team and a plain team in league B."""
    a = factories.LeagueFactory(tournament=tournament, abbrev="AA")
    b = factories.LeagueFactory(tournament=tournament, abbrev="BB")
    stage = factories.StageFactory(league=a)
    field = factories.FieldFactory(tournament=tournament)
    field.leagues.add(a)
    match = _scheduled_match(stage, field=field)
    referee = soccer_factories.MatchRefereeFactory(match=match).referee
    response = scorer_client.post(
        reverse(
            "soccer:match_result_json", kwargs={"slug": tournament.slug, "number": match.number}
        ),
        data=json.dumps({"home_goals": 2, "away_goals": 1, "version": match.version}),
        content_type="application/json",
    )
    assert response.status_code == 200
    inspection = isf.InspectionFactory(robot__team=match.home_team)
    with audit_context(
        additional_data={"context": "setup", "context_match": {"id": match.pk, "code": match.code}}
    ):
        swap = (
            log_change(
                inspection.robot, action=UPDATE, changes={"name": ["x", "y"]}, extra={"event": None}
            )
            if False
            else log_change(inspection.robot, action=UPDATE, changes={"name": ["x", "y"]})
        )
    with import_context("teams"):
        imported = factories.TeamFactory(league=b, name="Imported Team")
    plain = factories.TeamFactory(league=b, name="Plain Team")
    return {
        "a": a,
        "b": b,
        "match": match,
        "field": field,
        "referee": referee,
        "inspection": inspection,
        "swap": swap,
        "imported": imported,
        "plain": plain,
        "tournament": tournament,
    }


def entry_pks(world, client, **params):
    """The lines a filter keeps (the query the page runs, without the page around it) and the
    filter itself; the page-level facets below load the page."""
    flt = ActivityFilter.from_query({k: str(v) for k, v in params.items()}, world["tournament"])
    return {e.pk for e in activity_queryset(world["tournament"], flt)}, flt


def for_obj(obj):
    return set(
        LogEntry.objects.filter(
            content_type__model=obj._meta.model_name, object_pk=str(obj.pk)
        ).values_list("pk", flat=True)
    )


def _each_filter_alone(world, host_client):
    t = world
    match = t["match"]

    def got(**params):
        return entry_pks(t, host_client, **params)[0]

    assert for_obj(match) <= got(league=t["a"].pk)
    assert not got(league=t["a"].pk) & for_obj(t["plain"])
    assert for_obj(t["plain"]) <= got(league=t["b"].pk)
    # A team: its match lines, its inspections, the line written during its match.
    home = got(team=match.home_team_id)
    assert for_obj(match) <= home
    assert for_obj(t["inspection"]) <= home
    assert t["swap"].pk in home
    assert not home & for_obj(t["plain"])
    assert for_obj(match) <= got(team=match.away_team_id)
    # A referee: the assignment and the result line (assigned at the time).
    referee = got(referee=t["referee"].pk)
    assert any(e.pk in referee for e in LogEntry.objects.filter(object_pk=str(match.pk)))
    assert for_obj(t["plain"]).isdisjoint(referee)
    assert for_obj(match) <= got(field=t["field"].pk)
    assert for_obj(t["plain"]).isdisjoint(got(field=t["field"].pk))
    by_code = got(match=match.code)
    assert for_obj(match) <= by_code and t["swap"].pk in by_code
    assert got(source="import") >= for_obj(t["imported"])
    assert for_obj(t["plain"]).isdisjoint(got(source="import"))
    entered = got(event="result_entered")
    assert entered and entered <= for_obj(match)
    assert got(event="created") and all(
        e.action == 0 for e in LogEntry.objects.filter(pk__in=got(event="created"))
    )


def _filters_combine_with_and(world, host_client):
    match = world["match"]
    both, _ = entry_pks(
        world, host_client, league=world["a"].pk, team=match.home_team_id, event="result_entered"
    )
    assert both and both <= for_obj(match)
    none, _ = entry_pks(world, host_client, league=world["b"].pk, team=match.home_team_id)
    assert not none


def _category_filters_and_imports_are_ored_in(world, host_client):
    t = world
    gameplay, _ = entry_pks(t, host_client, cat="gameplay")
    assert for_obj(t["match"]) & gameplay
    assert t["swap"].pk not in gameplay  # a setup line
    assert for_obj(t["plain"]).isdisjoint(gameplay)  # setup
    both, _ = entry_pks(t, host_client, cat="gameplay,imports")
    assert for_obj(t["imported"]) <= both  # an import, though a setup entry
    assert for_obj(t["plain"]).isdisjoint(both)
    assert gameplay < both


def _a_team_referee_or_match_shows_every_line_whatever_the_category(world, host_client):
    """The decision of 2026-10-29: the game's setup-category lines stay in view."""
    t = world
    for params in ({"match": t["match"].code}, {"team": t["match"].home_team_id}):
        pks, flt = entry_pks(t, host_client, cat="gameplay", **params)
        assert t["swap"].pk in pks
        assert flt.category_ignored
    page = host_client.get(
        url(t["tournament"]), {"cat": "gameplay", "team": t["match"].home_team_id}
    )
    assert "whatever its category" in page.content.decode()
    # A referee ignores the category too: the same lines whichever category is ticked.
    referee = {"referee": t["referee"].pk}
    pks, flt = entry_pks(t, host_client, cat="gameplay", **referee)
    assert pks == entry_pks(t, host_client, cat="setup", **referee)[0]
    assert pks
    assert flt.category_ignored
    # A league does not widen: its category filter still applies.
    pks, _ = entry_pks(t, host_client, cat="gameplay", league=t["a"].pk)
    assert t["swap"].pk not in pks
    assert (
        "chosen team, referee or match"
        in host_client.get(
            url(t["tournament"]), {"cat": "gameplay", "referee": t["referee"].pk}
        ).content.decode()
    )


def _result_line_is_found_by_referee_and_submitter_tags(world):
    result = LogEntry.objects.get(additional_data__event="result_entered")
    involves = result.additional_data["involves"]
    assert world["referee"].pk in involves["referee_ids"]
    assert involves["user_ids"]


def _foreign_and_unknown_values_are_dropped(world, host_client):
    other = factories.TeamFactory()  # another tournament
    flt = ActivityFilter.from_query(
        {"team": str(other.pk), "league": "999999", "source": "bogus", "event": "nope", "cat": "x"},
        world["tournament"],
    )
    assert flt == ActivityFilter()
    response = host_client.get(url(world["tournament"]), {"team": other.pk, "source": "bogus"})
    assert response.status_code == 200
    assert response.context["filter"] == ActivityFilter()


def test_involves_q_only_takes_known_keys():
    with pytest.raises(ValueError):
        involves_q("tournament_id", 1)
    with pytest.raises(ValueError):
        involves_q("team_ids", "1; DROP TABLE x")


def _chips_one_per_category_and_remove_links(world, host_client):
    response = host_client.get(
        url(world["tournament"]),
        {"cat": "gameplay,setup", "league": world["a"].pk, "source": "web"},
    )
    chips = response.context["chips"]
    assert [c["text"] for c in chips if c["label"] == "Category"] == ["Gameplay", "Setup"]
    first = next(c for c in chips if c["text"] == "Gameplay")
    assert "cat=setup" in first["remove_url"] and f"league={world['a'].pk}" in first["remove_url"]
    league = next(c for c in chips if c["label"] == "League")
    assert (
        "league=&" in league["remove_url"] + "&" and "cat=gameplay%2Csetup" in league["remove_url"]
    )


def _checkboxes_send_several_categories(world, host_client):
    flt = ActivityFilter.from_query(QueryDict("cat=gameplay&cat=access"), world["tournament"])
    assert flt.categories == ("gameplay", "access")


def _paging_links_and_csv_keep_every_filter(world, host_client):
    t = world
    team = t["match"].home_team
    for i in range(55):
        log_change(team, action=UPDATE, changes={"name": [f"a{i}", f"b{i}"]})
    params = {"team": team.pk, "league": t["a"].pk, "source": "system", "event": "updated"}
    page1 = host_client.get(url(t["tournament"]), params)
    html = page1.content.decode()
    assert page1.context["page_obj"].has_next()
    older = re.search(r'href="(\?[^"]*page=2)"', html).group(1).replace("&amp;", "&")
    assert parse_qs(urlsplit(older).query) == {
        **{k: [str(v)] for k, v in params.items()},
        "page": ["2"],
    }
    page2 = host_client.get(url(t["tournament"]), {**params, "page": 2})
    csv_response = host_client.get(url(t["tournament"], "activity_csv"), params)
    rows = list(csv.reader(io.StringIO(b"".join(csv_response.streaming_content).decode())))
    assert len(rows) - 1 == page1.context["paginator"].count
    assert page2.context["page_obj"].number == 2
    header = rows[0]
    assert header[-4:] == ["league", "teams", "source", "event"]
    assert rows[1][header.index("league")] == "AA"
    assert team.name in rows[1][header.index("teams")]
    assert rows[1][header.index("source")] in {"web", "system"}
    csv_objects = sorted(r[header.index("object")] for r in rows[1:])
    page_objects = sorted(
        e.object_repr
        for e in (
            list(page1.context["page_obj"].paginator.object_list)  # every page's entries
        )
    )
    assert csv_objects == page_objects


def _the_choice_is_remembered_per_user(world, host_client, host):
    t = world["tournament"]
    host_client.get(url(t), {"league": world["a"].pk, "cat": "gameplay"})
    assert UserPreference.objects.get(user=host, tournament=t, key="activity").value == {
        "league": str(world["a"].pk),
        "cat": "gameplay",
    }
    bare = host_client.get(url(t))
    assert bare.context["state"].restored
    assert bare.context["filter"].leagues == (world["a"].pk,)
    assert bare.context["filter"].categories == ("gameplay",)
    # Another host starts with nothing.
    other = make_caller("host", t)
    host_client.force_login(other)
    assert not host_client.get(url(t)).context["state"].restored
    host_client.force_login(host)
    cleared = host_client.get(url(t), {"clear": 1})
    assert cleared.context["filter"] == ActivityFilter()
    assert not host_client.get(url(t)).context["state"].restored


def _the_csv_never_restores_or_saves(world, host_client, host):
    t = world["tournament"]
    host_client.get(url(t), {"team": world["match"].home_team_id})
    saved = UserPreference.objects.get(user=host, tournament=t, key="activity").value
    response = host_client.get(url(t, "activity_csv"), {"source": "import"})
    b"".join(response.streaming_content)
    assert UserPreference.objects.get(user=host, tournament=t, key="activity").value == saved


def _a_remembered_value_that_went_invalid_is_dropped(world, host_client, host):
    t = world["tournament"]
    UserPreference.objects.update_or_create(
        user=host,
        tournament=t,
        key="activity",
        defaults={"value": {"league": "999999", "source": "web"}},
    )
    response = host_client.get(url(t))
    assert response.context["filter"].leagues == ()
    assert response.context["filter"].source == "web"


def _the_not_indexed_note_follows_the_backfill(world, host_client):
    t = world["tournament"]
    LogEntry.objects.filter(pk__in=list(for_obj(world["plain"]))).update(
        additional_data={"tournament_id": t.pk}
    )
    cache.clear()
    assert "not yet indexed" in host_client.get(url(t)).content.decode()
    from django.core.management import call_command

    call_command("backfill_activity_tags", "--apply", stdout=io.StringIO())
    assert not pending(tournament_id=t.pk).exists()
    cache.clear()  # the answer is cached for a minute
    assert "not yet indexed" not in host_client.get(url(t)).content.decode()


def _filter_queries_stay_flat_as_entries_grow(world, host_client):
    t, team = world["tournament"], world["match"].home_team
    params = {
        "team": team.pk,
        "league": world["a"].pk,
        "cat": "gameplay,setup",
        "source": "web",
        "event": "updated",
        "match": world["match"].code,
    }

    def count():
        with CaptureQueriesContext(connection) as ctx:
            host_client.get(url(t), params)
        return len(ctx)

    count()  # the first request creates the remembered-filter row; later ones update it

    for i in range(5):
        log_change(team, action=UPDATE, changes={"name": [f"a{i}", f"b{i}"]})
    few = count()
    for i in range(25):
        log_change(team, action=UPDATE, changes={"name": [f"c{i}", f"d{i}"]})
    assert count() == few


def _the_match_filter_ignores_case(world, host_client):
    code = world["match"].code
    upper = entry_pks(world, host_client, match=code)[0]
    assert upper and upper == entry_pks(world, host_client, match=code.lower())[0]


def _several_leagues_and_teams_can_be_picked(world, host_client, host):
    t = world["tournament"]
    response = host_client.get(url(t), {"league": [world["a"].pk, world["b"].pk, 999999]})
    flt = response.context["filter"]
    assert set(flt.leagues) == {world["a"].pk, world["b"].pk}
    assert "league=" in response.context["query"]
    body = response.content.decode()
    assert "data-pl-popover" in body and 'name="league"' in body


@pytest.mark.sweep
def test_the_filters_narrow_the_lines_and_combine_page_and_are_remembered(world, host_client, host):
    """One world for all of it: building it (a result posted through the web, an inspection, an
    import) costs more than a facet."""
    _each_filter_alone(world, host_client)
    _filters_combine_with_and(world, host_client)
    _category_filters_and_imports_are_ored_in(world, host_client)
    _a_team_referee_or_match_shows_every_line_whatever_the_category(world, host_client)
    _result_line_is_found_by_referee_and_submitter_tags(world)
    _foreign_and_unknown_values_are_dropped(world, host_client)
    _chips_one_per_category_and_remove_links(world, host_client)
    _checkboxes_send_several_categories(world, host_client)
    _the_match_filter_ignores_case(world, host_client)
    _several_leagues_and_teams_can_be_picked(world, host_client, host)
    _paging_links_and_csv_keep_every_filter(world, host_client)
    _the_choice_is_remembered_per_user(world, host_client, host)
    _the_csv_never_restores_or_saves(world, host_client, host)
    _a_remembered_value_that_went_invalid_is_dropped(world, host_client, host)
    _filter_queries_stay_flat_as_entries_grow(world, host_client)
    _the_not_indexed_note_follows_the_backfill(world, host_client)
