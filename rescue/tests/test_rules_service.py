"""Rule sets: the schema, the engine's primitives, versions, the library, stages, re-score and the
editor. The bundled rules' agreement with the old scorers is in test_rules_parity.py."""

import json
import threading

import pytest
from django.db import connection
from django.urls import reverse

from core.models import TournamentMembership
from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueRun
from rescue.rules import editor, library, rescore
from rescue.rules.engine import Instance, Observations, evaluate
from rescue.rules.models import RescueRuleSet, RescueRuleSetVersion, RescueStageRules
from rescue.rules.schema import empty_definition, validate
from rescue.rules.service import NoRuleSet, ensure_stage_rules, rule_set_for, score_run
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.test_judging_line import _map_with_two_checkpoints
from rescue.tests.views_helpers import _member, _rescue_league, _run_stage, _staff

pytestmark = pytest.mark.django_db

PAYLOAD = {"tiles": {"1": ["checkpoint"], "4": ["checkpoint"]}, "LoPs": [0, 0]}


def _definition(**parts):
    definition = {**empty_definition(), **parts}
    definition["final"] = {
        **empty_definition()["final"],
        "rounding": "none",
        **parts.get("final", {}),
    }
    return definition


def _element(key, source, points, **extra):
    return {"key": key, "label": key, "source": source, "judge": "check", "points": points, **extra}


# --- schema ------------------------------------------------------------------------------------


def test_the_bundled_rule_sets_are_valid():
    data = json.loads(library.BUNDLED.read_text(encoding="utf-8"))
    for entry in data["rule_sets"]:
        assert validate(entry["definition"]) == [], entry["name"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"elements": [_element("a", {"map_items": "gap"}, 1.5)]}, "whole numbers"),
        ({"elements": [_element("a", {"children_of": "nope"}, 1)]}, "unknown parent"),
        (
            {
                "elements": [
                    _element("a", {"children_of": "b"}, 1),
                    _element("b", {"children_of": "a"}, 1),
                ]
            },
            "depends on itself",
        ),
        (
            {"elements": [_element("a", {"run": True}, {"by_quantity": {"1": 5, "3": 9}})]},
            "without gaps",
        ),
        (
            {"bonuses": [{"key": "b", "label": "B", "terms": [{"count": "ghost"}]}]},
            "unknown element",
        ),
        ({"deductions": [{"key": "d", "counter": "ghost", "points": -1}]}, "unknown counter"),
    ],
)
def test_validate_names_the_problem(change, message):
    problems = validate(_definition(**change))
    assert any(message in p for p in problems), problems


# --- engine primitives ---------------------------------------------------------------------------


def test_a_child_counts_only_when_its_parent_counted_and_the_total_cap_follows_the_order():
    kit = _element(
        "kit",
        {"children_of": "victim"},
        {"by_quantity": {"1": 10, "2": 30}},
        judge="count",
        max_total=3,
        requires=[{"parent_achieved": True}],
    )
    definition = _definition(elements=[_element("victim", {"map_items": "victim"}, 5), kit])
    victims = [Instance("a", True, child_value=2), Instance("b", False, child_value=2)]
    victims += [Instance("c", True, child_value=2)]
    result = evaluate(definition, Observations(instances={"map_items:victim": victims}))
    # a: 5 + kits 2 -> 30; b: not identified, its kits do not count; c: 5 + 1 kit left -> 10.
    assert result.score == 5 + 30 + 5 + 10


def test_points_by_visit_use_the_last_value_for_later_visits():
    blue = _element("blue", {"map_items": "blue"}, {"by_attempt": [30, 20, 10, 0]}, judge="visits")
    obs = Observations(
        instances={"map_items:blue": [Instance("x", 1), Instance("y", 3), Instance("z", 9)]}
    )
    assert evaluate(_definition(elements=[blue]), obs).score == 30 + 10 + 0


def test_a_deduction_never_takes_the_total_below_zero_when_asked():
    definition = _definition(
        counters=[{"key": "mis", "label": "Mis", "scope": "run"}],
        elements=[_element("a", {"run": True}, 12)],
        deductions=[{"key": "d", "counter": "mis", "points": -5, "floor": "zero_total"}],
    )
    obs = Observations(instances={"run:a": [Instance("a", True)]}, counters={"mis": 5})
    assert evaluate(definition, obs).score == 0


def test_a_multiplier_is_exact_and_halves_round_up():
    definition = _definition(
        elements=[_element("a", {"run": True}, 15)],
        multipliers=[{"key": "m", "label": "M", "source": {"constant_milli": 1100}}],
        final={"rounding": "half_up"},
    )
    obs = Observations(instances={"run:a": [Instance("a", True)]})
    assert evaluate(definition, obs).score == 17  # 16.5


# --- stages, versions, library ---------------------------------------------------------------


def _scored_run(stage, payload=PAYLOAD):
    run = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    )
    for name, value in score_run(run, payload).items():
        setattr(run, name, value)
    run.status = RescueRun.Status.SCORED
    run.save()
    return run


def test_a_new_run_stage_gets_its_tournament_copy_of_the_default_rules():
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    assert rule_set.tournament == stage.league.tournament
    assert rule_set.source.is_library
    assert rule_set.name == "Rescue Line 2026"
    assert ensure_stage_rules(stage).rule_set == rule_set
    assert RescueRuleSet.objects.filter(tournament=stage.league.tournament).count() == 1


def test_a_line_entry_league_scores_with_the_entry_rules():
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    provision_rescue_league(league, "line_entry")
    stage = league.stages.get()
    assert rule_set_for(stage).variant == "entry"


def test_other_leagues_stages_of_one_tournament_share_the_one_copy():
    tournament = TournamentFactory()
    first, second = (
        _run_stage(tournament),
        _run_stage(tournament, league=_rescue_league(tournament, abbrev="R2")),
    )
    assert rule_set_for(first) == rule_set_for(second)


def test_scoring_stores_the_version_and_the_breakdown_and_editing_keeps_old_runs_on_theirs():
    stage = _run_stage()
    first = _scored_run(stage)
    assert first.score == 25
    assert [b["element"] for b in first.judge_log["breakdown"]] == ["section_tiles", "showed_up"]
    again = _scored_run(stage)
    assert again.rule_version == first.rule_version  # same rules, same version

    rule_set = rule_set_for(stage)
    rule_set.definition["bonuses"][1]["constant"] = 7
    rule_set.save()
    later = _scored_run(stage)
    assert later.rule_version.number == 2
    assert later.score == 27
    first.refresh_from_db()
    assert (first.rule_version.number, first.score) == (1, 25)


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks and real threads")
@pytest.mark.django_db(transaction=True)
def test_two_first_scorings_at_once_write_one_version():
    stage = _run_stage()
    rule_set, errors, ready = rule_set_for(stage), [], threading.Barrier(2)

    def worker():
        try:
            ready.wait()
            rule_set.current_version()
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert RescueRuleSetVersion.objects.filter(rule_set=rule_set).count() == 1


def test_a_stage_without_a_rule_set_is_refused_not_given_one_while_scoring():
    stage = _run_stage()
    RescueStageRules.objects.filter(stage=stage).delete()
    with pytest.raises(NoRuleSet):
        score_run(RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage)), PAYLOAD)
    assert not RescueStageRules.objects.filter(stage=stage).exists()


def test_update_from_library_resets_a_copy_and_leaves_scores_alone():
    stage = _run_stage()
    run = _scored_run(stage)
    copy = rule_set_for(stage)
    copy.definition["bonuses"][1]["constant"] = 9
    copy.save()
    library.update_from_library(copy)
    copy.refresh_from_db()
    assert copy.definition == copy.source.definition
    run.refresh_from_db()
    assert run.score == 25


def test_load_bundled_is_idempotent_and_never_touches_copies():
    library.load_bundled()
    count = library.library_rows().count()
    stage = _run_stage()
    copy = rule_set_for(stage)
    copy.definition["bonuses"][1]["constant"] = 9
    copy.save()
    assert library.load_bundled() == 0
    assert library.library_rows().count() == count
    copy.refresh_from_db()
    assert copy.definition["bonuses"][1]["constant"] == 9


# --- re-score ----------------------------------------------------------------------------------------


def test_rescore_lists_old_and_new_and_leaves_runs_without_a_judge_log():
    stage = _run_stage()
    scored = _scored_run(stage)
    by_hand = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage), score=40, status=RescueRun.Status.SCORED
    )
    assert rescore.plan(stage)[0].run == by_hand  # not re-scorable, listed
    rule_set = rule_set_for(stage)
    rule_set.definition["bonuses"][1]["constant"] = 7
    rule_set.save()
    assert rescore.stale_counts(stage) == {1: 1}
    rows = {row.run.pk: row for row in rescore.plan(stage)}
    assert rows[scored.pk].new["score"] == 27 and rows[scored.pk].changed
    assert rows[by_hand.pk].new is None and "No judge log" in rows[by_hand.pk].why

    assert rescore.apply(stage) == 1
    scored.refresh_from_db()
    by_hand.refresh_from_db()
    assert (scored.score, scored.rule_version.number, by_hand.score) == (27, 2, 40)
    assert rescore.stale_counts(stage) == {}


def test_a_signed_run_is_not_re_scored():
    stage = _run_stage()
    run = _scored_run(stage)
    run.status = RescueRun.Status.SIGNED
    run.save()
    rule_set = rule_set_for(stage)
    rule_set.definition["bonuses"][1]["constant"] = 7
    rule_set.save()
    assert rescore.apply(stage) == 0
    run.refresh_from_db()
    assert run.score == 25


# --- copying a tournament ----------------------------------------------------------------------------


def test_copying_the_setup_carries_the_edited_rules_and_leaves_no_second_default():
    source, target = TournamentFactory(), TournamentFactory()
    league = _rescue_league(source)
    provision_rescue_league(league, "line")
    rule_set = rule_set_for(league.stages.get())
    rule_set.definition["bonuses"][1]["constant"] = 9
    rule_set.save()

    copy_setup(source, target)

    stage = target.leagues.get().stages.get()
    assert rule_set_for(stage).definition == rule_set.definition
    assert rule_set_for(stage).source == rule_set.source
    assert RescueRuleSet.objects.filter(tournament=target).count() == 1


# --- editor ------------------------------------------------------------------------------------------


def _editor_url(tournament, rule_set):
    return reverse("rescue:rule_set_edit", kwargs={"slug": tournament.slug, "pk": rule_set.pk})


def _host_client(client, tournament):
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return client


def test_the_editor_saves_an_element_and_a_multiplier_as_whole_thousandths(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    rule_set = rule_set_for(stage)
    _host_client(client, tournament)
    gap = next(i for i, e in enumerate(rule_set.definition["elements"]) if e["key"] == "gap")
    resp = client.post(
        _editor_url(tournament, rule_set),
        {
            "section": "elements", "index": gap, "action": "save", "label": "Gap", "group": "Hazards",
            "source": "map_items:gap", "judge": "check", "points_kind": "fixed", "points_values": "12",
        },
    )  # fmt: skip
    assert resp.status_code == 302
    resp = client.post(
        _editor_url(tournament, rule_set),
        {"section": "multipliers", "index": 0, "action": "save", "label": "Evacuation",
         "factor": "1.5", "floor": "1.25", "minus": "0.05"},
    )  # fmt: skip
    assert resp.status_code == 302
    rule_set.refresh_from_db()
    assert rule_set.definition["elements"][gap]["points"] == 12
    po = rule_set.definition["multipliers"][0]["per_occurrence"]
    assert (po["factor_milli"], po["floor_milli"], po["minus_per_counter"]["milli"]) == (
        1500,
        1250,
        50,
    )


def test_the_editor_refuses_more_than_three_decimals_and_keeps_the_rules(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    before = json.dumps(rule_set.definition, sort_keys=True)
    _host_client(client, stage.league.tournament)
    resp = client.post(
        _editor_url(stage.league.tournament, rule_set),
        {"section": "multipliers", "index": 0, "action": "save", "label": "E", "factor": "1.2345"},
    )
    assert resp.status_code == 400
    assert b"more than 3 decimals" in resp.content
    rule_set.refresh_from_db()
    assert json.dumps(rule_set.definition, sort_keys=True) == before


def test_a_save_that_changes_nothing_changes_no_rules():
    stage = _run_stage()
    definition = rule_set_for(stage).definition
    for section, count in (("elements", len(definition["elements"])), ("bonuses", 2)):
        for index in range(count):
            card = {
                f["name"]: f["value"]
                for s in editor.sections(definition, "line")
                if s["key"] == section
                for f in s["cards"][index]["fields"]
            }
            card.update(section=section, index=index, action="save")
            # A browser posts text, and no key at all for an unticked box.
            card = {
                k: (v if isinstance(v, list) else ("1" if v is True else str(v)))
                for k, v in card.items()
                if v is not False
            }
            assert editor.apply(definition, card) == definition, (section, index)


def test_add_and_remove_an_element(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    rule_set = rule_set_for(stage)
    _host_client(client, tournament)
    url = _editor_url(tournament, rule_set)
    client.post(
        url,
        {"section": "elements", "action": "add", "label": "Bonus gate", "source": "map_items:gap"},
    )
    rule_set.refresh_from_db()
    assert rule_set.definition["elements"][-1]["key"] == "bonus_gate"
    last = len(rule_set.definition["elements"]) - 1
    client.post(url, {"section": "elements", "action": "remove", "index": last})
    rule_set.refresh_from_db()
    assert all(e["key"] != "bonus_gate" for e in rule_set.definition["elements"])


def test_only_staff_who_configure_the_league_may_edit(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    rule_set = rule_set_for(stage)
    client.force_login(_staff(tournament, "rescue.judge"))
    assert client.get(_editor_url(tournament, rule_set)).status_code == 403
    client.force_login(_staff(tournament, "soccer.committee"))
    assert client.post(_editor_url(tournament, rule_set), {"section": "final"}).status_code == 403


def test_the_rules_card_offers_re_scoring_after_an_edit_and_the_tab_copies_from_the_library(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    _scored_run(stage)
    rule_set = rule_set_for(stage)
    rule_set.definition["bonuses"][1]["constant"] = 7
    rule_set.save()
    _host_client(client, tournament)
    kwargs = {"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    card = client.get(reverse("rescue:stage", kwargs=kwargs))
    assert b"Rescue Line 2026" in card.content
    assert b"1 run scored with an older version" in card.content
    page = client.get(reverse("rescue:stage_rules", kwargs=kwargs))
    assert b"1 run scored with version 1" in page.content
    assert b"Re-score with the current rules" in page.content


# --- the stage's Templates tab ----------------------------------------------------------------------------


def _templates_url(stage):
    return (
        reverse(
            "rescue:stage_rules",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
        + "?tab=templates"
    )


def test_the_templates_tab_offers_only_rule_sets_that_fit_the_stage(client):
    stage = _run_stage()
    _host_client(client, stage.league.tournament)
    page = client.get(_templates_url(stage)).content.decode()
    assert "Rescue Line 2024" in page  # same league, standard
    for other in ("Rescue Maze 2026", "Rescue Line Entry 2026", "Technical Challenge 2026"):
        assert other not in page
    assert 'name="league"' not in page and 'name="league_type"' not in page


def test_a_line_entry_stage_sees_only_the_entry_rules(client):
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    provision_rescue_league(league, "line_entry")
    stage = league.stages.get()
    _host_client(client, tournament)
    page = client.get(_templates_url(stage)).content.decode()
    assert "Rescue Line Entry 2026" in page and "Rescue Line 2024" not in page


def test_a_new_rule_set_from_a_stage_is_for_its_league_and_returns_to_the_stage(client):
    stage = _run_stage(stage_type="maze")
    tournament = stage.league.tournament
    _host_client(client, tournament)
    url = _templates_url(stage)
    resp = client.post(url, {"name": "Club cup", "league_type": "line", "action": "create"})
    assert resp.status_code == 302 and resp.url == url
    row = RescueRuleSet.objects.get(tournament=tournament, name="Club cup")
    assert (row.league_type, row.kind, row.variant) == ("maze", "standard", "")
    assert validate(row.definition) == []
    site = library.library_rows().get(name="Rescue Maze 2024")
    resp = client.post(url, {"action": "copy_library", "rule_set": site.pk})
    assert (
        resp.url == url
        and RescueRuleSet.objects.filter(tournament=tournament, source=site).exists()
    )
    wrong = library.library_rows().get(name="Rescue Line 2026")
    assert client.post(url, {"action": "copy_library", "rule_set": wrong.pk}).status_code == 404


def test_the_sport_section_has_no_rule_sets_entry_and_the_old_tournament_list_is_gone(client):
    from django.urls import NoReverseMatch

    with pytest.raises(NoReverseMatch):
        reverse("rescue:rule_sets", kwargs={"slug": "x"})
    stage = _run_stage()
    _host_client(client, stage.league.tournament)
    html = client.get(
        reverse("rescue:landing", kwargs={"slug": stage.league.tournament.slug})
    ).content.decode()
    assert "rule-sets" not in html and ">Rule sets<" not in html


def test_the_site_library_creates_loads_and_lists_for_site_admins(client, django_user_model):
    from core.tests.factories import UserFactory

    admin = UserFactory(is_superuser=True, is_staff=True)
    client.force_login(admin)
    url = reverse("rescue_rules:library")
    client.post(url, {"action": "load"})
    client.post(url, {"action": "create", "name": "Site draft", "league_type": "line"})
    page = client.get(url, {"type": "simulation"}).content.decode()
    assert "Rescue Simulation 2026" in page and "Rescue Line 2026" not in page
    assert RescueRuleSet.objects.filter(tournament=None, name="Site draft").exists()
    client.force_login(UserFactory())
    assert client.get(url).status_code in (302, 403)


def test_the_stage_rules_tabs_switch_the_active_rule_set(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    url = reverse(
        "rescue:stage_rules",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    assert b"Scoring elements" in client.get(url).content
    other = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Line 2024")], tournament
    )[0]
    page = client.get(url, {"tab": "templates"}).content.decode()
    assert "Use for this stage" in page and "Rescue Line 2024" in page
    client.post(url + "?tab=templates", {"action": "use", "rule_set": other.pk})
    assert rule_set_for(stage) == other
    client.post(url + "?tab=templates", {"action": "copy", "rule_set": other.pk})
    assert (
        RescueRuleSet.objects.filter(
            tournament=tournament, name__startswith="Rescue Line 2024"
        ).count()
        == 2
    )


# --- freedom of the editor ---------------------------------------------------------------------------


def test_a_counter_in_use_cannot_be_removed_and_an_unused_one_can():
    definition = rule_set_for(_run_stage()).definition
    with pytest.raises(editor.CardError, match="used by"):
        editor.apply(definition, {"section": "counters", "action": "remove", "index": 0})
    added = editor.apply(definition, {"section": "counters", "action": "add", "label": "Detours"})
    assert [c["key"] for c in added["counters"]][-1] == "detours"
    index = len(added["counters"]) - 1
    assert (
        editor.apply(added, {"section": "counters", "action": "remove", "index": index})
        == definition
    )


def test_a_new_element_can_be_configured_from_scratch_with_a_category_table_and_conditions():
    definition = rule_set_for(_run_stage(stage_type="maze")).definition
    added = editor.apply(
        definition,
        {
            "section": "elements",
            "action": "add",
            "label": "Bonus victim",
            "source": "map_items:victim",
        },
        "maze",
    )
    index = len(added["elements"]) - 1
    posted = {
        "section": "elements", "index": index, "action": "save", "label": "Bonus victim", "source": "map_items:victim",
        "judge": "check", "points_kind": "by_attribute", "points_attrs": "victim_class, tile_class",
        "points_values": "letter|linear=1, letter|floating=2, other|linear=3, other|floating=4",
        "max_per_instance": "", "max_total": "4", "mult_attr": "tile_class", "mult_table": "linear=1, floating=1.5",
        "requires": ["input:exit"], "requires_counter_0": "lop", "requires_min_0": "2",
    }  # fmt: skip
    new = editor.apply(added, posted, "maze")["elements"][index]
    assert new["points"]["by_attribute"] == ["victim_class", "tile_class"]
    assert new["multiply_by_attribute"]["table"] == {"linear": 1000, "floating": 1500}
    assert {"input": "exit"} in new["requires"]
    assert {"counter_at_least": {"of": "lop", "value": 2}} in new["requires"]
    posted["points_attrs"] = "colour"
    with pytest.raises(editor.CardError, match="categories"):
        editor.apply(added, posted, "maze")


def test_try_it_scores_a_run_under_unsaved_rules_and_the_editor_counts_matches(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    run = _scored_run(stage)
    rule_set = rule_set_for(stage)
    _host_client(client, tournament)
    url = _editor_url(tournament, rule_set)
    page = client.get(url, {"try_run": run.pk}).content.decode()
    assert "Matches: the stretches between checkpoints" in page
    assert f"2 on {stage.name} maps" in page
    resp = client.post(
        url,
        {"section": "bonuses", "index": 1, "action": "try", "label": "Showed up", "constant": "50",
         "try_run": str(run.pk), "when_counter_0": "", "when_min_0": "1"},
    )  # fmt: skip
    assert resp.status_code == 200 and b"stored score 25" in resp.content
    assert b"<strong>70</strong>" in resp.content  # 20 points of tiles + 50
    rule_set.refresh_from_db()
    assert rule_set.definition["bonuses"][1]["constant"] == 5
