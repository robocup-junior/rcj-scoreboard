"""What differs from its type, and the update from the template."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.richtext import sanitize_host_html
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.forms import DocumentForm
from documents.models import (
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewQuestion,
    Submission,
)
from documents.tests.factories import (
    SubmissionFactory,
    add_document,
    seed_item,
    tournament_type,
)
from documents.types import _fields_of, type_differences, update_from_template
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory()
    return tournament, LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


world = module_world(build)


@pytest.fixture
def tournament(world):
    return world[0]


@pytest.fixture
def league(world):
    return world[1]


def test_what_counts_as_a_difference_from_the_type_and_how_an_update_names_the_document(league):
    config, _ = seed_item(league, "poster")
    for key, value in (("formats", ["png"]), ("max_file_mb", 1), ("max_files", 3)):
        config.blocks[0]["questions"][0][key] = value
        config.save()
        assert type_differences(config) == ["blocks"], key
        update_from_template(config)
        assert type_differences(config) == [], key
    config.refresh_from_db()
    config.blocks[0]["weight"] = 1
    config.save()
    assert type_differences(config) == [], "a block without a weight has the default weight of one"
    config.blocks[0]["weight"] = 2
    config.save()
    assert type_differences(config) == ["blocks"]
    update_from_template(config)

    template_name = config.type.name
    config.refresh_from_db()
    config.name = "Our poster"
    config.save()
    add_document(league, name=template_name)
    update_from_template(config)
    config.refresh_from_db()
    assert config.name == f"{template_name} (2)", "a name taken in the league gets a number"
    video, _ = seed_item(league, "video")
    update_from_template(video)
    video.refresh_from_db()
    assert video.name == video.type.name, "a document named like its template keeps the name"

    TeamFactory(league=league)
    template = tournament_type(league.tournament, "community_award")
    template.blocks[0]["questions"][0]["teams_as_options"] = True
    template.save()
    award = add_document(league, template)
    assert award.blocks[0]["questions"][0]["options"] and type_differences(award) == []
    award.blocks[0]["questions"][0]["options"] = []
    award.save()
    assert type_differences(award) == [], (
        "the teams of a teams-as-options question are no difference"
    )

    tdp, _ = seed_item(league, "tdp")
    assert type_differences(tdp) == []
    block = ReviewBlock.objects.filter(document=tdp).first()
    block.title = "Changed"
    block.save()
    assert type_differences(tdp) == ["rubric"]
    update_from_template(tdp)
    assert type_differences(tdp) == []
    question = ReviewQuestion.objects.filter(review_block__document=tdp).first()
    question.description = "<p>Changed</p>"
    question.save()
    assert type_differences(tdp) == ["rubric"]
    update_from_template(tdp)
    question.required = not question.required
    question.save()
    assert type_differences(tdp) == ["rubric"]

    config.refresh_from_db()
    config.type.scoring = {**config.type.scoring, "unscored": True}
    config.type.save()
    assert "scoring" in type_differences(config), "a type made unscored differs in scoring"


def _edit_general_blocks_and_rubric(config):
    config.name = "Our paper"
    config.requirement = "optional"
    config.late_penalty_percent = 10
    config.description = "<p>Our own text</p>"
    config.scoring = {"unscored": True}
    config.blocks = [{"block_id": "x", "title": "Ours", "questions": []}]
    config.save()
    question = ReviewQuestion.objects.filter(review_block__document=config).first()
    question.description = "<p>Our rubric text</p>"
    question.required = not question.required
    question.save()
    block = ReviewBlock.objects.filter(document=config).first()
    block.title = "Our block"
    block.save()


def _settings_url(config):
    return reverse(
        "documents:settings",
        kwargs={
            "slug": config.tournament.slug,
            "abbrev": config.league.abbrev,
            "pk": config.pk,
        },
    )


def _post_part(client, config, part):
    return client.post(_settings_url(config), {"action": "update_from_template", "part": part})


def _state(config):
    config.refresh_from_db()
    question = ReviewQuestion.objects.filter(review_block__document=config).first()
    return {
        "general": (config.name, config.requirement, config.late_penalty_percent),
        "blocks": config.blocks,
        "rubric": (question.description, question.required),
    }


def test_the_host_updates_a_document_from_its_template_whole_or_by_part(client, league, host):
    """The update flows on one league and its TDP: slow because each step is a round trip on the
    same document."""
    hub = reverse("documents:hub", kwargs={"slug": league.tournament.slug})
    docs = {}
    for key in ("tdp",):
        config, _ = seed_item(league, key)
        docs[key] = config
        form = DocumentForm(instance=config, tournament=league.tournament)
        # What the browser posts: every field as the page shows it (an unticked box sends nothing).
        page = {f.name: f.value() for f in form if f.value() is not None and f.value() is not False}
        assert client.post(_settings_url(config), page).status_code == 302
        config.refresh_from_db()
        assert type_differences(config) == [], "saving without changes keeps it matching"

    poster, _ = seed_item(league, "poster")
    poster.late_penalty_percent = 10
    poster.save()
    assert "Custom (from Poster (PDF upload))" in client.get(hub).content.decode()
    url = reverse(
        "documents:reset",
        kwargs={"slug": league.tournament.slug, "abbrev": "SOC", "pk": poster.pk},
    )
    assert "Replaced:" in client.get(url).content.decode()
    client.post(url)
    poster.refresh_from_db()
    assert poster.late_penalty_percent == 0

    deadline = timezone.now() + timedelta(days=3)
    config = docs["tdp"]
    config.default_deadline, config.deadline_zone = deadline, ""
    config.save()
    team = TeamFactory(league=league)
    handed_in = SubmissionFactory(
        team=team, document=config, answers={}, submitted_at=timezone.now()
    )
    template = config.type
    _edit_general_blocks_and_rubric(config)
    assert type_differences(config)
    url = reverse(
        "documents:reset",
        kwargs={"slug": league.tournament.slug, "abbrev": "SOC", "pk": config.pk},
    )
    response = client.post(url)
    assert response.status_code == 302
    config.refresh_from_db()
    assert config.name == template.name
    for field, value in _fields_of(template).items():
        assert getattr(config, field) == value, field
    assert type_differences(config) == []
    rubric = [
        (
            b.client_key,
            b.title,
            [(q.client_key, q.description, q.required) for q in b.questions.all()],
        )
        for b in config.review_blocks.all()
    ]
    assert rubric == [
        (
            b["client_key"],
            b["title"],
            [
                (
                    q["client_key"],
                    sanitize_host_html(q.get("description") or ""),
                    q.get("required", True),
                )
                for q in b["questions"]
            ],
        )
        for b in template.rubric
    ]
    assert config.default_deadline == deadline
    assert Submission.objects.filter(pk=handed_in.pk, document=config).exists()

    for part in ("general", "blocks", "rubric"):
        pristine = _state(config)
        _edit_general_blocks_and_rubric(config)
        edited = _state(config)
        assert all(edited[key] != pristine[key] for key in pristine)
        assert _post_part(client, config, part).status_code == 302
        after = _state(config)
        for key in pristine:
            assert after[key] == (pristine[key] if key == part else edited[key]), (part, key)
        update_from_template(config)
    response = client.post(
        _settings_url(config) + "?tab=blocks", {"action": "update_from_template", "part": "blocks"}
    )
    assert response["Location"].endswith("?tab=blocks"), "an update returns to its tab"

    custom = ReviewBlock.objects.create(
        document=config, client_key="custom", title="Custom", order=99
    )
    reviewer = Reviewer.objects.create(user=UserFactory(), league=league)
    ReviewAssignment.objects.create(review_block=custom, reviewer=reviewer)
    response = client.post(
        _settings_url(config), {"action": "update_from_template", "part": "rubric"}, follow=True
    )
    text = " ".join(str(m) for m in response.context["messages"])
    assert "1 reviewer assignment(s)" in text
    assert not ReviewAssignment.objects.exists()
    assert "reviewer assignments of rubric blocks the template does not have" in (
        response.content.decode()
    )

    stays = ReviewBlock.objects.filter(document=config).first()
    ReviewAssignment.objects.create(review_block=stays, reviewer=reviewer)
    stays.title = "Renamed"
    stays.save()
    update_from_template(config)
    assert ReviewAssignment.objects.filter(review_block__document=config).count() == 1
