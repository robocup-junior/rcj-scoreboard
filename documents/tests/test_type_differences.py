"""What differs from its type, and the update from the template."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.richtext import sanitize_host_html
from core.tests.factories import TeamFactory, UserFactory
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

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("setting", [("formats", ["png"]), ("max_file_mb", 1), ("max_files", 3)])
def test_a_changed_upload_setting_is_a_difference_in_blocks(league, setting):
    config, _ = seed_item(league, "poster")
    key, value = setting
    config.blocks[0]["questions"][0][key] = value
    config.save()
    assert type_differences(config) == ["blocks"]


def test_a_block_without_a_weight_has_the_default_weight_of_one(league):
    config, _ = seed_item(league, "poster")
    config.blocks[0]["weight"] = 1
    config.save()
    assert type_differences(config) == []
    config.blocks[0]["weight"] = 2
    config.save()
    assert type_differences(config) == ["blocks"]


def test_the_teams_of_a_teams_as_options_question_are_no_difference(league):
    TeamFactory(league=league)
    template = tournament_type(league.tournament, "community_award")
    template.blocks[0]["questions"][0]["teams_as_options"] = True
    template.save()
    config = add_document(league, template)
    assert config.blocks[0]["questions"][0]["options"] and type_differences(config) == []
    config.blocks[0]["questions"][0]["options"] = []
    config.save()
    assert type_differences(config) == []


def test_a_type_made_unscored_differs_in_scoring(league):
    config, _ = seed_item(league, "poster")
    config.type.scoring = {**config.type.scoring, "unscored": True}
    config.type.save()
    assert "scoring" in type_differences(config)


def test_saving_a_document_without_changes_keeps_it_matching_its_template(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    for key in ("tdp", "video"):
        config, _ = seed_item(league, key)
        form = DocumentForm(instance=config, tournament=league.tournament)
        # What the browser posts: every field as the page shows it (an unticked box sends nothing).
        page = {f.name: f.value() for f in form if f.value() is not None and f.value() is not False}
        url = reverse(
            "documents:settings",
            kwargs={"slug": league.tournament.slug, "abbrev": "SOC", "pk": config.pk},
        )
        assert client.post(url, page).status_code == 302
        config.refresh_from_db()
        assert type_differences(config) == []


def test_the_hub_names_the_template_and_calls_a_changed_document_custom(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    config, _ = seed_item(league, "poster")
    hub = reverse("documents:hub", kwargs={"slug": league.tournament.slug})
    html = client.get(hub).content.decode()
    assert "From Poster" in html and "Custom (from Poster)" not in html
    config.late_penalty_percent = 10
    config.save()
    html = client.get(hub).content.decode()
    assert "Custom (from Poster (PDF upload))" in html and "Update from template" in html


def test_the_diff_sees_a_changed_rubric_title_description_and_required_flag(league):
    config, _ = seed_item(league, "tdp")
    assert type_differences(config) == []
    block = ReviewBlock.objects.filter(document=config).first()
    block.title = "Changed"
    block.save()
    assert type_differences(config) == ["rubric"]
    update_from_template(config)
    assert type_differences(config) == []
    question = ReviewQuestion.objects.filter(review_block__document=config).first()
    question.description = "<p>Changed</p>"
    question.save()
    assert type_differences(config) == ["rubric"]
    update_from_template(config)
    question.required = not question.required
    question.save()
    assert type_differences(config) == ["rubric"]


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


def test_updating_from_the_template_replaces_everything_but_keeps_deadline_and_hand_ins(
    client, league, host
):
    deadline = timezone.now() + timedelta(days=3)
    config, _ = seed_item(league, "tdp", deadline=deadline)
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
    hub = reverse("documents:hub", kwargs={"slug": league.tournament.slug})
    html = client.get(hub).content.decode()
    assert f"From {template.name}" in html and "Custom (from" not in html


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


@pytest.mark.parametrize("part", ["general", "blocks", "rubric"])
def test_each_part_updates_only_itself(client, league, host, part):
    config, _ = seed_item(league, "tdp")
    pristine = _state(config)
    _edit_general_blocks_and_rubric(config)
    edited = _state(config)
    assert all(edited[key] != pristine[key] for key in pristine)

    response = _post_part(client, config, part)

    assert response.status_code == 302
    after = _state(config)
    for key in pristine:
        assert after[key] == (pristine[key] if key == part else edited[key]), key


def test_updating_a_part_returns_to_its_tab(client, league, host):
    config, _ = seed_item(league, "tdp")
    response = client.post(
        _settings_url(config) + "?tab=blocks", {"action": "update_from_template", "part": "blocks"}
    )
    assert response["Location"].endswith("?tab=blocks")


def test_updating_from_the_template_keeps_reviewer_assignments_of_blocks_that_stay(league):
    config, _ = seed_item(league, "tdp")
    stays = ReviewBlock.objects.filter(document=config).first()
    reviewer = Reviewer.objects.create(user=UserFactory(), league=league)
    ReviewAssignment.objects.create(review_block=stays, reviewer=reviewer)
    stays.title = "Renamed"
    stays.save()
    update_from_template(config)
    assert ReviewAssignment.objects.filter(review_block__document=config).count() == 1


def test_updating_from_the_template_says_which_assignments_went(client, league, host):
    config, _ = seed_item(league, "tdp")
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


def test_a_name_taken_in_the_league_gets_a_number(league):
    config, _ = seed_item(league, "poster")
    template_name = config.type.name
    config.name = "Our poster"
    config.save()
    add_document(league, name=template_name)
    update_from_template(config)
    config.refresh_from_db()
    assert config.name == f"{template_name} (2)"


def test_a_document_already_named_like_its_template_keeps_the_name(league):
    config, _ = seed_item(league, "poster")
    update_from_template(config)
    config.refresh_from_db()
    assert config.name == config.type.name


def test_the_update_page_confirms_then_updates(client, league, host):
    config, _ = seed_item(league, "poster")
    config.late_penalty_percent = 10
    config.save()
    url = reverse(
        "documents:reset",
        kwargs={"slug": league.tournament.slug, "abbrev": "SOC", "pk": config.pk},
    )
    assert "Replaced:" in client.get(url).content.decode()
    client.post(url)
    config.refresh_from_db()
    assert config.late_penalty_percent == 0
