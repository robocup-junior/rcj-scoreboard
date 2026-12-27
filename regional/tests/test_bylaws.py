"""Bylaws: which settings are in force, what the text says for them, and proposing a change."""

import datetime

import pytest
from django.urls import reverse

from regional.bylaws import template
from regional.forms.bylaws import BylawsProposalForm
from regional.models import BylawsVersion, Election, Region
from regional.tests.factories import RegionFactory

pytestmark = pytest.mark.django_db


def _version(region, number, state, **settings):
    return BylawsVersion.objects.create(
        region=region,
        number=number,
        settings=settings,
        text="",
        state=state,
        proposed_by=region.created_by,
        adopted_on=datetime.date(2026, 3, 1) if state == BylawsVersion.State.ADOPTED else None,
    )


def test_defaults_apply_until_a_version_is_adopted():
    region = RegionFactory()
    _version(region, 1, BylawsVersion.State.PROPOSED, chair_term_years=1)

    assert template.in_force(region) == (template.DEFAULTS, None)


def test_latest_adopted_version_is_in_force_over_newer_ones_not_adopted():
    region = RegionFactory()
    _version(region, 1, BylawsVersion.State.ADOPTED, chair_term_years=1)
    adopted = _version(region, 2, BylawsVersion.State.ADOPTED, chair_term_years=2)
    _version(region, 3, BylawsVersion.State.REJECTED, chair_term_years=1)
    _version(region, 4, BylawsVersion.State.PROPOSED, chair_term_years=1)

    settings, version = template.in_force(region)

    assert version == adopted
    assert settings == {**template.DEFAULTS, "chair_term_years": 2}


@pytest.mark.parametrize(
    ("setting", "value", "sentence"),
    [
        ("casting_vote", True, "When a vote is tied, the chair has a casting vote."),
        ("casting_vote", False, "The chair does not have a casting vote."),
        ("amendment_majority", template.SIMPLE, "with a simple majority of the votes cast"),
        ("amendment_majority", template.TWO_THIRDS, "with a two-thirds majority of the votes"),
        ("chair_term_years", 1, "A chair serves a term of 1 year and at most two"),
        ("rep_term_years", 3, "the league representatives every 3 years."),
        ("complaints_contact", "board@example.org", "sent in writing to board@example.org."),
    ],
)
def test_text_follows_the_setting(setting, value, sentence):
    text = template.render(RegionFactory(), {**template.DEFAULTS, setting: value})

    assert sentence in " ".join(text.split())


def test_region_without_junior_league_keeps_the_article_numbers():
    text = template.render(RegionFactory(leagues=[]), template.DEFAULTS)

    assert "8.1 Not applicable" in text
    assert "Article 12. Adoption" in text


def test_adopted_text_names_the_day_it_was_adopted():
    region = RegionFactory()
    version = _version(region, 1, BylawsVersion.State.ADOPTED)
    version.text = template.render(region, version.settings)

    assert "adopted on 1 March 2026" in template.text_in_force(version)


def test_the_public_history_does_not_show_the_account_of_a_proposer_without_a_profile(client):
    region = RegionFactory(state=Region.State.ACCREDITED)
    _version(region, 1, BylawsVersion.State.PROPOSED)

    page = client.get(reverse("regional:bylaws", kwargs={"slug": region.slug}))

    assert region.created_by.email not in page.content.decode()
    assert "A site admin" in page.content.decode()


def _proposal(region, **changed):
    settings, _ = template.in_force(region)
    return BylawsProposalForm({**settings, "reason": "", **changed}, region=region)


def test_proposing_calls_a_motion_and_leaves_the_bylaws_as_they_are(user):
    region = RegionFactory()
    form = _proposal(region, chair_term_years=2, reason="Three years is long.")
    assert form.is_valid(), form.errors

    motion = form.save(user)

    version = region.bylaws.get()
    assert (version.state, version.settings["chair_term_years"]) == ("proposed", 2)
    assert (motion.kind, motion.bylaws) == (Election.Kind.MOTION, version)
    assert "Term of a chair: 3 years → 2 years" in motion.text
    assert template.in_force(region) == (template.DEFAULTS, None)


@pytest.mark.parametrize(
    ("open_proposal", "changed", "code"),
    [(True, {"chair_term_years": 2}, "open"), (False, {}, "unchanged")],
)
def test_proposal_is_refused(open_proposal, changed, code):
    region = RegionFactory()
    if open_proposal:
        _version(region, 1, BylawsVersion.State.PROPOSED, chair_term_years=1)

    form = _proposal(region, **changed)

    assert not form.is_valid()
    assert form.has_error("__all__", code=code)
