"""The sticky bottom bar (#386): one primary last, Back/Cancel first, no stray form-actions."""

import re

import pytest
from django.urls import reverse

from core.tests.factories import StageFactory, TeamFactory
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

BAR = re.compile(r'<div class="page-actions[^"]*".*?(?=</main>)', re.S)


def _bar(response):
    match = BAR.search(response.content.decode())
    assert match, "no .page-actions bar"
    # Only the bar's own elements: stop at the first closing of the bar's container.
    return match.group(0)


def _assert_flow_bar(response, *, back=True):
    html = _bar(response)
    actions = re.findall(r'<(?:a|button)\b[^>]*class="([^"]*)"', html.split("</div>")[0])
    assert actions, "bar has no actions"
    primaries = [i for i, c in enumerate(actions) if "btn-primary" in c.split()]
    assert len(primaries) <= 1
    if primaries:
        assert primaries[0] == len(actions) - 1, "the primary must be the last action"
    if back:
        assert "page-actions-back" in actions[0], "Back/Cancel must be first"
    return actions


@pytest.fixture
def swiss_stage(league):
    stage = StageFactory(league=league, name="Swiss", stage_type="swiss")
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    TeamFactory(league=league)
    return stage


def _kw(stage, **extra):
    return {
        "slug": stage.league.tournament.slug,
        "abbrev": stage.league.abbrev,
        "pk": stage.pk,
        **extra,
    }


def test_the_stage_pages_use_the_sticky_bar(host_client, swiss_stage):
    # An action confirm page: Cancel first, the primary (possibly disabled) last.
    response = host_client.get(
        reverse("tournament:stage_generate_fixtures_confirm", kwargs=_kw(swiss_stage))
    )
    assert response.status_code == 200
    actions = _assert_flow_bar(response)
    assert len(actions) == 2  # Cancel + the primary (possibly disabled)
    html = response.content.decode()
    assert 'id="action-confirm-form"' in html
    assert 'class="form-actions"' not in html

    # The stage fixtures page keeps Generate on its fixtures box, not in the bottom bar.
    response = host_client.get(reverse("tournament:entry_list", kwargs=_kw(swiss_stage)))
    actions = _assert_flow_bar(response)
    assert len(actions) == 1
    assert 'id="fx-generate-btn"' in response.content.decode()

    # The progress bar is back-only when there is nothing to do.
    response = host_client.get(reverse("soccer:stage_progress", kwargs=_kw(swiss_stage)))
    _assert_flow_bar(response)
