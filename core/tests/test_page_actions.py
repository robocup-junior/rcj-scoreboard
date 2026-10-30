"""The sticky bottom bar (#386): one primary last, Back/Cancel first, no stray form-actions."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from core.tests.factories import FieldFactory, StageFactory, TeamFactory
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db

ROOT = Path(settings.BASE_DIR)
BAR = re.compile(r'<div class="page-actions[^"]*".*?(?=</main>)', re.S)
CSS = (ROOT / "static/css/rcj-theme.css").read_text()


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


@pytest.mark.parametrize(
    "name",
    [
        "tournament:stage_generate_fixtures_confirm",
        "tournament:stage_next_round_confirm",
        "tournament:stage_autoplace_confirm",
    ],
)
def test_action_confirm_pages_use_the_bar(host_client, swiss_stage, name):
    response = host_client.get(reverse(name, kwargs=_kw(swiss_stage)))
    assert response.status_code == 200
    actions = _assert_flow_bar(response)
    assert len(actions) == 2  # Cancel + the primary (possibly disabled)
    html = response.content.decode()
    assert 'id="action-confirm-form"' in html
    assert 'class="form-actions"' not in html


def test_entry_list_bar_is_generate_fixtures(host_client, swiss_stage):
    response = host_client.get(reverse("tournament:entry_list", kwargs=_kw(swiss_stage)))
    actions = _assert_flow_bar(response)
    assert "btn-primary" in actions[-1]
    # The header keeps no primary of its own.
    header = (
        response.content.decode().split('class="main-head-actions"')[1].split("page-actions")[0]
    )
    assert "btn-primary" not in header


def test_field_detail_bar(host_client, tournament, league):
    field = FieldFactory(tournament=tournament)
    response = host_client.get(
        reverse("tournament:field_detail_all", kwargs={"slug": tournament.slug, "pk": field.pk})
    )
    actions = _assert_flow_bar(response)
    assert "btn-primary" in actions[-1]


def test_progress_bar_back_only_when_nothing_to_do(host_client, swiss_stage):
    response = host_client.get(reverse("soccer:stage_progress", kwargs=_kw(swiss_stage)))
    _assert_flow_bar(response)


def test_stage_schedule_batch_form_is_the_bar(host_client, league):
    from soccer.tests.factories import MatchFactory

    stage = StageFactory(league=league, name="RR")
    MatchFactory(stage=stage)
    response = host_client.get(reverse("soccer:stage_schedule", kwargs=_kw(stage)))
    html = response.content.decode()
    assert 'class="page-actions soccer-batch"' in html
    assert html.index("soccer-timetable") < html.index('id="batch-shift"')


def test_no_form_actions_submit_outside_the_include():
    offenders = []
    for path in (ROOT / "templates").rglob("*.html"):
        if path.name == "_page_actions.html":
            continue
        text = path.read_text()
        if 'class="form-actions"' in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_every_action_confirm_child_is_covered():
    children = sorted(
        p.name
        for p in (ROOT / "templates/stage").glob("*.html")
        if 'extends "stage/action_confirm.html"' in p.read_text()
    )
    assert children == [
        "autoplace_confirm.html",
        "generate_fixtures_confirm.html",
        "swiss_next_round_confirm.html",
    ]


class TestCss:
    def test_bar_sticks_to_the_bottom_and_clears_the_home_indicator(self):
        rule = re.search(r"\.page-actions \{(.*?)\}", CSS, re.S).group(1)
        assert "position: sticky" in rule and "bottom: 0" in rule
        assert "env(safe-area-inset-bottom)" in rule

    def test_head_sticks_under_the_site_header(self):
        rule = re.search(r"\.main-head \{(.*?)\}", CSS, re.S).group(1)
        assert "position: sticky" in rule and "top: 48px" in rule
        assert "background: var(--bg)" in rule

    def test_reduced_motion_block_and_scroll_padding(self):
        assert "prefers-reduced-motion: reduce" in CSS
        assert "scroll-padding-bottom" in CSS and "scroll-padding-top" in CSS

    def test_progress_team_wraps_on_phones(self):
        assert re.search(
            r"max-width: 760px\) \{\s*\.progress-team \{ white-space: normal; overflow-wrap: anywhere",
            CSS,
        )

    def test_viewport_covers_the_notch(self):
        assert "viewport-fit=cover" in (ROOT / "templates/base.html").read_text()


def test_scroll_padding_uses_bar_heights_and_landscape_phones_get_a_static_head():
    assert re.search(r"scroll-padding-top:\s*var\(--head-h\)", CSS)
    assert re.search(r"scroll-padding-bottom:\s*var\(--bar-h\)", CSS)
    top = int(re.search(r":root\s*\{\s*--head-h:\s*(\d+)px;\s*--bar-h:\s*(\d+)px", CSS).group(1))
    bar = int(re.search(r"--bar-h:\s*(\d+)px", CSS).group(1))
    # The old hard-coded 120/96 were smaller than the real bars (~150 and ~130).
    assert top >= 150 and bar >= 130
    short = re.search(r"@media \(max-height: 600px\)\s*\{(.*?)\n\}", CSS, re.S)
    assert short and re.search(r"\.main-head\s*\{\s*position:\s*static", short.group(1))


def test_scroll_hint_arrows_are_decorative():
    js = (ROOT / "static/js/scroll_hints.js").read_text()
    assert js.count('setAttribute("aria-hidden", "true")') >= 2
    assert "prefers-reduced-motion" in js
