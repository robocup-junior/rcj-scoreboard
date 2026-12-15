"""The community award vote as a hand-in item: the template, the choice question, the team
import endpoint, and its place in the Answers tab. (How a team picks and posts its choice is the
portal's, tested with it.)"""

import copy
import json

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from documents.blocks import choice_labels
from documents.models import Document, validate_blocks_shape
from documents.tests.factories import SITE_KINDS, item_kwargs, seed_item

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(tournament):
    se = LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")
    sl = LeagueFactory(tournament=tournament, abbrev="SL", league_type="soccer")
    rl = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    teams = {
        "kiel": TeamFactory(
            league=se,
            name="Team Kiel 1",
            regions=["Schleswig-Holstein"],
            organizations=["Gym Kiel"],
        ),
        "porto": TeamFactory(league=se, name="Porto Pythons", regions=["Porto"]),
        "lisbon": TeamFactory(league=sl, name="Lisbon Lions", regions=["Lisbon"]),
        "foxes": TeamFactory(league=rl, name="Flanders Foxes", regions=["Flanders"]),
    }
    return {"se": se, "sl": sl, "rl": rl, **teams}


def _award(league):
    config, _ = seed_item(league, "community_award")
    return config


def _with_options(config, teams, *, own_rule=True, max_choices=1, by_hand=()):
    options = [{"key": f"t{t.pk}", "label": t.name, "team_id": t.pk} for t in teams]
    options += [{"key": f"o{i}", "label": label} for i, label in enumerate(by_hand)]
    blocks = config.blocks
    question = blocks[0]["questions"][0]
    question.update(options=options, exclude_own_team=own_rule, max_choices=max_choices)
    config.blocks = blocks
    config.save()
    return config


def _type_pk(tournament):
    from documents.tests.factories import tournament_type

    return tournament_type(tournament, "community_award").pk


def test_the_template_makes_an_unscored_optional_vote(world):
    config = _award(world["se"])
    assert config.league_id == world["se"].pk
    assert config.requirement == "optional" and config.is_unscored
    assert not config.review_blocks.exists()
    question, why = config.blocks[0]["questions"]
    assert question["type"] == "choice" and question["options"] == []
    assert question["max_choices"] == 1 and question["exclude_own_team"] is True
    assert why["type"] == "input" and not why["required"]


def test_the_template_is_added_to_a_league_and_shows_in_the_answers_tab(
    client, tournament, host, world
):
    from documents.tests.factories import add_and_save, ensure_site_library, tournament_type

    ensure_site_library()
    tournament_type(tournament, "community_award")
    hub = reverse("documents:hub", kwargs={"slug": tournament.slug})
    assert f'value="{_type_pk(tournament)}"' in client.get(hub).content.decode()
    response = add_and_save(client, world["se"], type=_type_pk(tournament))
    assert response.status_code == 302
    config = Document.objects.get(type__name=SITE_KINDS["community_award"].name)
    assert config.league_id == world["se"].pk and config.is_unscored
    answers = reverse("documents:answers", kwargs={"slug": tournament.slug})
    page = client.get(answers)
    assert page.status_code == 200 and "Community award vote" in page.content.decode()


def test_a_teams_as_options_question_gets_the_leagues_teams_and_update_refills_them(
    tournament, world
):
    from documents.tests.factories import add_document, tournament_type
    from documents.types import update_from_template

    template = tournament_type(tournament, "community_award")
    template.blocks[0]["questions"][0]["teams_as_options"] = True
    template.save()
    assert template.blocks[0]["questions"][0]["options"] == []
    config = add_document(world["se"], template)
    question = config.blocks[0]["questions"][0]
    assert [(o["team_id"], o["label"]) for o in question["options"]] == [
        (world["porto"].pk, "Porto Pythons"),
        (world["kiel"].pk, "Team Kiel 1"),
    ]
    assert question["exclude_own_team"] is True
    late = TeamFactory(league=world["se"], name="Zzz Zebras")
    update_from_template(config)
    config.refresh_from_db()
    options = config.blocks[0]["questions"][0]["options"]
    assert options[-1]["team_id"] == late.pk and len(options) == 3


def test_the_shape_allows_an_empty_list_and_rejects_a_bad_choice(tournament):
    from documents.tests.factories import tournament_type

    blocks = copy.deepcopy(tournament_type(tournament, "community_award").blocks)
    assert validate_blocks_shape(blocks) == []
    question = blocks[0]["questions"][0]
    question["max_choices"] = 0
    question["options"] = [{"key": "a", "label": "A"}, {"key": "a", "label": "B"}, {"key": "b"}]
    errors = validate_blocks_shape(blocks)
    assert any("max_choices" in e for e in errors)
    assert any("duplicate key" in e for e in errors)
    assert any("'key' and 'label'" in e for e in errors)


def test_the_import_endpoint_lists_every_team_with_region_and_organization(
    client, tournament, host, world
):
    data = client.get(reverse("documents:import_teams", kwargs={"slug": tournament.slug})).json()
    assert {(lg["abbrev"], lg["soccer"]) for lg in data["leagues"]} == {
        ("SE", True),
        ("SL", True),
        ("RL", False),
    }
    kiel = next(t for t in data["teams"] if t["name"] == "Team Kiel 1")
    assert kiel == {
        "id": world["kiel"].pk,
        "name": "Team Kiel 1",
        "league": "SE",
        "regions": ["Schleswig-Holstein"],
        "organizations": ["Gym Kiel"],
    }
    assert len(data["teams"]) == 4


def test_choice_labels_read_the_stored_keys(tournament, world):
    config = _with_options(_award(world["se"]), [world["kiel"], world["porto"]])
    question = config.blocks[0]["questions"][0]
    assert choice_labels(question, [f"t{world['porto'].pk}", "gone"]) == ["Porto Pythons", "gone"]
    assert choice_labels(question, "") == []


def test_saving_the_builder_keeps_the_options_and_the_import_meta(client, tournament, host, world):
    config = _award(world["se"])
    blocks = config.blocks
    blocks[0]["questions"][0].update(
        options=[
            {
                "key": f"t{world['porto'].pk}",
                "label": "Porto Pythons",
                "team_id": world["porto"].pk,
                "league": "SE",
            }
        ],
        max_choices=3,
        exclude_own_team=False,
        **{
            "import": {
                "at": "2026-11-05T14:20:00Z",
                "added": 1,
                "leagues": ["SE"],
                "matched": [world["porto"].pk],
            }
        },
    )
    response = client.post(
        reverse("documents:settings", kwargs=item_kwargs(world["se"], config)),
        {
            "name": config.name,
            "unscored": "on",
            "description": "",
            "requirement": "optional",
            "late_policy": "accept_late",
            "late_penalty_percent": "0",
            "blocks_json": json.dumps(blocks),
            "blocks_editor": "visual",
            "scoring_max_points": "0",
            "scoring_bonus_points": "0",
        },
    )
    assert response.status_code == 302
    config.refresh_from_db()
    question = config.blocks[0]["questions"][0]
    assert question["max_choices"] == 3 and question["exclude_own_team"] is False
    assert question["import"]["leagues"] == ["SE"]
    assert question["options"][0]["team_id"] == world["porto"].pk
