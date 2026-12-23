"""The community award vote as a hand-in item: the template, the choice question, the team
import endpoint, and its place in the Answers tab. (How a team picks and posts its choice is the
portal's, tested with it.)"""

import copy
import json

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from documents.blocks import choice_labels
from documents.models import Document, validate_blocks_shape
from documents.tests.factories import SITE_KINDS, item_kwargs, seed_item
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory()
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
    return {"tournament": tournament, "se": se, "sl": sl, "rl": rl, **teams}


world = module_world(build)


@pytest.fixture
def tournament(world):
    return world["tournament"]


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


def test_the_community_award_vote_template_league_import_and_builder(
    client, tournament, host, world
):
    """The vote item from template to Answers tab on one league: slow because the facets share the
    league, its teams and the seeded item."""
    from documents.tests.factories import (
        add_and_save,
        add_document,
        ensure_site_library,
        tournament_type,
    )
    from documents.types import update_from_template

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

    config = _award(world["se"])
    assert config.league_id == world["se"].pk
    assert config.requirement == "optional" and config.is_unscored
    assert not config.review_blocks.exists()
    question, why = config.blocks[0]["questions"]
    assert question["type"] == "choice" and question["options"] == []
    assert question["max_choices"] == 1 and question["exclude_own_team"] is True
    assert why["type"] == "input" and not why["required"]

    config = _with_options(config, [world["kiel"], world["porto"]])
    question = config.blocks[0]["questions"][0]
    assert choice_labels(question, [f"t{world['porto'].pk}", "gone"]) == ["Porto Pythons", "gone"]
    assert choice_labels(question, "") == []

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
    assert question["options"][0]["team_id"] == world["porto"].pk, "the builder keeps the options"

    ensure_site_library()
    template = tournament_type(tournament, "community_award")
    hub = reverse("documents:hub", kwargs={"slug": tournament.slug})
    assert f'value="{template.pk}"' in client.get(hub).content.decode()
    before = set(Document.objects.values_list("pk", flat=True))
    response = add_and_save(client, world["se"], type=template.pk)
    assert response.status_code == 302
    added = Document.objects.exclude(pk__in=before).get()
    assert added.type.name == SITE_KINDS["community_award"].name
    assert added.league_id == world["se"].pk and added.is_unscored
    answers = reverse("documents:answers", kwargs={"slug": tournament.slug})
    page = client.get(answers)
    assert page.status_code == 200 and "Community award vote" in page.content.decode()

    blocks = copy.deepcopy(template.blocks)
    assert validate_blocks_shape(blocks) == []
    bad = blocks[0]["questions"][0]
    bad["max_choices"] = 0
    bad["options"] = [{"key": "a", "label": "A"}, {"key": "a", "label": "B"}, {"key": "b"}]
    errors = validate_blocks_shape(blocks)
    assert any("max_choices" in e for e in errors)
    assert any("duplicate key" in e for e in errors)
    assert any("'key' and 'label'" in e for e in errors)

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
