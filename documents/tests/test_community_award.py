"""P-M12: the community award vote as a hand-in item: the template, the choice question (pick one
or several, own team left out of imported options only), the team import endpoint, and the
host-only results."""

import copy
import json

import pytest
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import Document, Submission, validate_blocks_shape
from documents.submit import choice_labels, choice_options
from documents.tests.factories import SITE_TYPE_NAMES, seed_wide_item

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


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


def _award(tournament):
    config, _ = seed_wide_item(tournament, "community_award")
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


def _form_url(team, config):
    token = team.portal.access_token
    return reverse(
        "portal:document",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": token,
            "item": config.pk,
        },
    )


def _type_pk(tournament):
    from documents.tests.factories import tournament_type

    return tournament_type(tournament, "community_award").pk


def test_the_template_seeds_an_unscored_optional_vote_for_everyone(client, tournament, host, world):
    response = client.post(
        reverse("documents:hub", kwargs={"slug": tournament.slug}),
        {"action": "add_item", "league": "everyone", "type": _type_pk(tournament)},
    )
    config = Document.objects.get(type__name=SITE_TYPE_NAMES["community_award"])
    assert response.status_code == 302
    assert config.league_id is None and config.sport == ""
    assert config.requirement == "optional" and config.is_unscored
    assert not config.review_blocks.exists()
    question, why = config.blocks[0]["questions"]
    assert question["type"] == "choice" and question["options"] == []
    assert question["max_choices"] == 1 and question["exclude_own_team"] is True
    assert why["type"] == "input" and not why["required"]


def test_the_type_is_offered_only_to_everyone_and_not_twice(client, tournament, host, world):
    hub = reverse("documents:hub", kwargs={"slug": tournament.slug})
    pk = _type_pk(tournament)
    assert f'value="{pk}"' in client.get(hub).content.decode()
    # A league cannot add it.
    client.post(hub, {"action": "add_item", "league": world["se"].pk, "type": pk})
    assert not Document.objects.filter(type__name=SITE_TYPE_NAMES["community_award"]).exists()
    client.post(hub, {"action": "add_item", "league": "everyone", "type": pk})
    again = client.post(hub, {"action": "add_item", "league": "everyone", "type": pk})
    assert again.status_code == 302
    assert Document.objects.filter(type__name=SITE_TYPE_NAMES["community_award"]).count() == 1


def test_the_same_template_is_refused_for_all_soccer_teams(client, tournament, host, world):
    client.post(
        reverse("documents:hub", kwargs={"slug": tournament.slug}),
        {"action": "add_item", "league": "soccer", "type": _type_pk(tournament)},
    )
    assert not Document.objects.filter(type__name=SITE_TYPE_NAMES["community_award"]).exists()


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


def test_a_team_never_sees_its_own_team_among_imported_options(client, tournament, world):
    config = _with_options(_award(tournament), [world["kiel"], world["porto"], world["lisbon"]])
    html = client.get(_form_url(world["kiel"], config)).content.decode()
    assert f'value="t{world["porto"].pk}"' in html and f'value="t{world["lisbon"].pk}"' in html
    assert f'value="t{world["kiel"].pk}"' not in html


def test_a_team_cannot_post_its_own_team_either(client, tournament, world):
    config = _with_options(_award(tournament), [world["kiel"], world["porto"]])
    kiel = world["kiel"]
    response = client.post(_form_url(kiel, config), {"team": f"t{kiel.pk}"})
    assert response.status_code == 400
    assert not Submission.objects.filter(document=config, submitted_at__isnull=False).exists()


def test_with_the_own_team_rule_off_every_imported_team_is_offered(client, tournament, world):
    config = _with_options(_award(tournament), [world["kiel"], world["porto"]], own_rule=False)
    html = client.get(_form_url(world["kiel"], config)).content.decode()
    assert f'value="t{world["kiel"].pk}"' in html


def test_the_own_team_rule_never_touches_options_typed_by_hand(tournament, world):
    config = _with_options(_award(tournament), [world["kiel"]], by_hand=["Team Kiel 1"])
    question = config.blocks[0]["questions"][0]
    assert [o["key"] for o in choice_options(question, world["kiel"])] == ["o0"]


def test_a_team_votes_for_one_team(client, tournament, world):
    config = _with_options(_award(tournament), [world["kiel"], world["porto"], world["lisbon"]])
    lisbon = world["lisbon"]
    response = client.post(
        _form_url(lisbon, config), {"team": f"t{world['porto'].pk}", "why": "They lent us a laptop"}
    )
    assert response.status_code == 302
    document = Submission.objects.get(document=config, portal__team=lisbon)
    assert document.answers["team"] == [f"t{world['porto'].pk}"]
    assert document.submitted_at is not None
    page = client.get(_form_url(lisbon, config)).content.decode()
    assert "selected" in page and "Porto Pythons" in page


def test_pick_several_is_capped_at_the_maximum(client, tournament, world):
    config = _with_options(
        _award(tournament),
        [world["kiel"], world["porto"], world["lisbon"]],
        max_choices=2,
    )
    voter = TeamFactory(league=world["se"], name="Voter")
    url = _form_url(voter, config)
    too_many = client.post(
        url, {"team": [f"t{t.pk}" for t in (world["kiel"], world["porto"], world["lisbon"])]}
    )
    assert too_many.status_code == 400
    ok = client.post(url, {"team": [f"t{world['kiel'].pk}", f"t{world['porto'].pk}"]})
    assert ok.status_code == 302
    document = Submission.objects.get(document=config, portal__team=voter)
    assert len(document.answers["team"]) == 2


def test_a_wrong_key_is_not_a_valid_option(client, tournament, world):
    config = _with_options(_award(tournament), [world["kiel"], world["porto"]])
    response = client.post(_form_url(world["lisbon"], config), {"team": "t99999"})
    assert response.status_code == 400


def test_a_required_vote_with_nothing_to_choose_from_does_not_block(client, tournament, world):
    config = _award(tournament)
    blocks = config.blocks
    blocks[0]["questions"][0]["required"] = True
    config.blocks = blocks
    config.save()
    response = client.post(_form_url(world["lisbon"], config), {"why": "No list yet"})
    assert response.status_code == 302


def test_choice_labels_read_the_stored_keys(tournament, world):
    config = _with_options(_award(tournament), [world["kiel"], world["porto"]])
    question = config.blocks[0]["questions"][0]
    assert choice_labels(question, [f"t{world['porto'].pk}", "gone"]) == ["Porto Pythons", "gone"]
    assert choice_labels(question, "") == []


def _vote(team, config, *keys, why=""):
    answers = {"team": list(keys)}
    if why:
        answers["why"] = why
    from django.utils import timezone

    return Submission.objects.create(
        portal=team.portal,
        document=config,
        answers=answers,
        submitted_at=timezone.now(),
    )


def test_the_results_count_the_votes_and_list_the_whys(client, tournament, host, world):
    config = _with_options(_award(tournament), [world["kiel"], world["porto"], world["lisbon"]])
    third = TeamFactory(league=world["sl"], name="Third")
    _vote(world["lisbon"], config, f"t{world['porto'].pk}", why="Lent a laptop")
    _vote(world["kiel"], config, f"t{world['porto'].pk}")
    _vote(third, config, f"t{world['kiel'].pk}")
    page = client.get(
        reverse("documents:results", kwargs={"slug": tournament.slug, "pk": config.pk})
    )
    assert page.status_code == 200
    rows = page.context["tables"][0]["rows"]
    assert [(r["label"], r["votes"]) for r in rows] == [("Porto Pythons", 2), ("Team Kiel 1", 1)]
    # An item for everyone reaches the Rescue team too: 4 Soccer teams and one Rescue team.
    assert page.context["voted"] == 3 and page.context["reached"] == 5
    html = page.content.decode()
    assert "Lent a laptop" in html and "3 of 5 teams have voted" in html


def test_the_results_are_for_hosts_only(client, tournament, world):
    config = _award(tournament)
    url = reverse("documents:results", kwargs={"slug": tournament.slug, "pk": config.pk})
    committee = UserFactory()
    StaffGrant.objects.create(user=committee, tournament=tournament, role="soccer.committee")
    client.force_login(committee)
    assert client.get(url).status_code == 403


def test_an_item_without_a_choice_question_has_no_results(client, tournament, host, world):
    from documents.types import add_wide_document

    item = add_wide_document(tournament, None, "Plain note")
    url = reverse("documents:results", kwargs={"slug": tournament.slug, "pk": item.pk})
    assert client.get(url).status_code == 404


def test_the_builder_page_offers_the_choice_type_and_the_import(client, tournament, host, world):
    config = _award(tournament)
    page = client.get(
        reverse("documents:settings_wide", kwargs={"slug": tournament.slug, "pk": config.pk})
    )
    html = page.content.decode()
    assert 'value="choice"' in html
    assert reverse("documents:import_teams", kwargs={"slug": tournament.slug}) in html
    assert "team_import.js" in html and "Results (hosts only)" in html


def test_saving_the_builder_keeps_the_options_and_the_import_meta(client, tournament, host, world):
    config = _award(tournament)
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
        reverse("documents:settings_wide", kwargs={"slug": tournament.slug, "pk": config.pk}),
        {
            "name": config.name,
            "scope": "everyone",
            "unscored": "on",
            "description": "",
            "requirement": "optional",
            "hand_in": "form",
            "formats": "",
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
