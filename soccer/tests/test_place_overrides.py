"""Organizer overrides of shown places: set, show, audit, reset, publish interplay."""

from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import PlaceOverride, QualifyOverride, TournamentMembership
from core.tests.factories import StageFactory, TeamFactory, UserFactory
from soccer.results import place_overrides
from soccer.results.stage_ranking import FinalRanking, PlaceRow
from soccer.results.standings import Row
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.overall_results_helpers import _finished_stage, _items, _urls

pytestmark = pytest.mark.django_db


@pytest.fixture
def host(public_tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=public_tournament, role="host")
    return user


def _override_url(stage):
    kw = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse("soccer:place_override", kwargs=kw)


def _team(stage, name):
    return stage.league.teams.get(name=name)


def _set(client, stage, name, place, reason="Referee error, replay agreed"):
    return client.post(
        _override_url(stage),
        {"team": _team(stage, name).pk, "place": place, "reason": reason, "action": "set"},
        follow=True,
    )


def _public(client, league):
    """The public view: the stage page is closed to anonymous callers, the full standings show it."""
    from soccer.tests.standings_views_helpers import leaf_url

    response = client.get(leaf_url(league))
    assert response.status_code == 200
    return response.content.decode()


def _a_reason_is_required_and_nothing_changes_without_one(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    client.force_login(host)
    response = _set(client, stage, "Bravo", 1, reason="  ")
    assert "Say why" in response.content.decode()
    assert not PlaceOverride.objects.exists()
    assert "1 up" in _set(client, stage, "Bravo", 0).content.decode()
    assert not PlaceOverride.objects.exists()


def _set_shows_the_mark_the_computed_place_and_reorders(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    client.force_login(host)
    html = _set(client, stage, "Bravo", 1).content.decode()
    assert "overridden" in html and "computed 2" in html and "Referee error" in html
    assert html.index("Bravo") < html.index("Alpha")
    assert "Reset to computed" in html
    # Points stay computed from the results.
    from soccer.results import standings

    assert [r.team.name for r in standings.compute(stage)] == ["Alpha", "Bravo"]
    # An earlier (non-final) table is live standings: the public sees the mark at once, not the reason.
    StageFactory(league=league, order=stage.order + 1)
    client.logout()
    public = _public(client, league)
    assert "data-overridden" in public and "Referee error" not in public


def _set_and_reset_are_audit_logged_with_the_reason(client, public_tournament, league, host):
    stage = _finished_stage(public_tournament, league)
    client.force_login(host)
    _set(client, stage, "Bravo", 1, reason="Jury decision")
    entries = [
        e.additional_data.get("override", "") for e in LogEntry.objects.all() if e.additional_data
    ]
    assert any("Bravo" in e and "Jury decision" in e for e in entries)
    html = client.post(
        _override_url(stage), {"team": _team(stage, "Bravo").pk, "action": "reset"}, follow=True
    ).content.decode()
    assert not PlaceOverride.objects.exists()
    assert "back to the computed place" in html and "data-overridden" not in html
    entries = [
        e.additional_data.get("override", "") for e in LogEntry.objects.all() if e.additional_data
    ]
    assert any("reset Bravo to computed" in e for e in entries)


def _the_final_ranking_override_reaches_the_public_only_when_published(
    client, public_tournament, league, host
):
    stage = _finished_stage(public_tournament, league)
    page, publish = _urls(stage)
    client.force_login(host)
    _set(client, stage, "Bravo", 1)
    assert _items(league)["publish_final_ranking"].done is False
    client.logout()
    # Before publishing: the public sees computed live standings only.
    assert "data-overridden" not in _public(client, league)

    client.force_login(host)
    client.post(publish, {"action": "publish", "next": page})
    league.refresh_from_db()
    assert league.final_ranking_published_places["places"] == {str(_team(stage, "Bravo").pk): 1}
    assert "data-unpublished-change" not in client.get(page).content.decode()
    league.refresh_from_db()
    assert _items(league)["publish_final_ranking"].done is True
    client.logout()
    assert "data-overridden" in _public(client, league)

    # A change after publishing: hosts are told, the public keeps the published places.
    client.force_login(host)
    _set(client, stage, "Bravo", 2, reason="Corrected")
    html = client.get(page).content.decode()
    assert "Places changed since publishing" in html and "Publish the changes" in html
    league.refresh_from_db()
    assert _items(league)["publish_final_ranking"].done is False
    client.logout()
    public = _public(client, league)
    assert "data-overridden" in public and "computed 2" in public
    client.force_login(host)
    client.post(publish, {"action": "publish", "next": page})
    html = client.get(page).content.decode()
    assert "Places changed since publishing" not in html
    league.refresh_from_db()
    assert _items(league)["publish_final_ranking"].done is True


def _resetting_after_publishing_is_an_unpublished_change_too(
    client, public_tournament, league, host
):
    stage = _finished_stage(public_tournament, league)
    page, publish = _urls(stage)
    client.force_login(host)
    _set(client, stage, "Bravo", 1)
    client.post(publish, {"action": "publish", "next": page})
    client.post(_override_url(stage), {"team": _team(stage, "Bravo").pk, "action": "reset"})
    assert "Places changed since publishing" in client.get(page).content.decode()
    client.post(publish, {"action": "publish", "next": page})
    league.refresh_from_db()
    assert league.final_ranking_published_places["places"] == {}


def _a_knockout_ranking_applies_the_override_in_display_order():
    from core.tests.factories import LeagueFactory

    league = LeagueFactory()
    first, second = TeamFactory(league=league, name="One"), TeamFactory(league=league, name="Two")
    ranking = FinalRanking(
        rows=[PlaceRow(1, first, "Won the final"), PlaceRow(2, second, "Lost the final")],
        complete=True,
        has_results=True,
    )
    shown = {second.pk: place_overrides.Shown(1, "Disqualified opponent")}
    out = place_overrides.apply_to_ranking(ranking, shown)
    assert [(r.team.name, r.place) for r in out.rows] == [("Two", 1), ("One", 1)]
    assert out.rows[0].overridden and out.rows[0].computed_place == 2
    assert not out.rows[1].overridden


@pytest.mark.parametrize("knockout", [False, True])
@pytest.mark.parametrize(
    "level, moved_to, shown",
    [(2, 2, [(1, False), (2, False)]), (3, 3, [(1, True), (1, True), (3, False)])],
)
def test_a_place_stays_shared_only_while_another_team_stands_on_it(
    knockout, level, moved_to, shown
):
    """``level`` teams share place 1 and an organizer moves the first of them."""
    teams = [SimpleNamespace(pk=i, id=i) for i in range(1, level + 1)]
    override = {1: place_overrides.Shown(moved_to)}
    if knockout:
        rows = [PlaceRow(1, team, "", shared=True) for team in teams]
        rows = place_overrides.apply_to_ranking(FinalRanking(rows=rows), override).rows
    else:
        rows = [Row(team=team, rank=team.pk, place=1, shared=True) for team in teams]
        rows = place_overrides.apply_to_standings(rows, override)
    assert [(row.place, row.shared) for row in rows] == shown


# --- Qualification marks ---------------------------------------------------------------------


def cut_stage(public_tournament, league, stage):
    from core.tests.factories import StageFactory
    from soccer.tests.factories import SoccerStageConfigFactory
    from soccer.tests.standings_views_helpers import completed, entered_teams

    target = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfigFactory(stage=target, se_bracket_size=2)
    target.soccer_config.seed_source_stage = stage
    target.soccer_config.save(update_fields=["seed_source_stage"])
    teams = entered_teams(stage, "Alpha", "Bravo", "Charlie", "Delta")
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            completed(stage, home, away, 4 - i, 0)
    return stage, target


def _qualify(client, stage, name, choice, reason="Played an ineligible player"):
    kw = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return client.post(
        reverse("soccer:qualify_override", kwargs=kw),
        {
            "team": stage.league.teams.get(name=name).pk,
            "qualifies": choice,
            "reason": reason,
            "action": "set",
        },
        follow=True,
    )


def _qualification_override_set_show_audit_reset(client, cut_stage, host):
    stage, _target = cut_stage
    client.force_login(host)
    assert "Say why" in _qualify(client, stage, "Alpha", "no", reason="").content.decode()
    assert not QualifyOverride.objects.exists()
    # The mark reads as the host set it, also when the cut agrees.
    assert "overridden: qualified" in _qualify(client, stage, "Alpha", "yes").content.decode()
    html = _qualify(client, stage, "Alpha", "no").content.decode()
    assert html.count('data-qualifies="true"') == 1  # Bravo only; Alpha was computed in
    assert "overridden: not qualified" in html and "ineligible player" in html
    assert "Reset to computed" in html
    assert any(
        "Alpha: not qualified" in (e.additional_data or {}).get("override", "")
        for e in LogEntry.objects.all()
    )
    # the public sees the mark, not the reason
    client.logout()
    public = _public(client, stage.league)
    assert "data-qualify-overridden" in public and "ineligible player" not in public
    client.force_login(host)
    kw = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    html = client.post(
        reverse("soccer:qualify_override", kwargs=kw),
        {"team": stage.league.teams.get(name="Alpha").pk, "action": "reset"},
        follow=True,
    ).content.decode()
    assert not QualifyOverride.objects.exists()
    assert html.count('data-qualifies="true"') == 2 and "data-qualify-overridden" not in html


def _advance_pre_ticks_follow_the_qualification_override(client, cut_stage, host):
    from soccer.services.auto_seed import selection_plan

    stage, target = cut_stage
    assert [r.team.name for r in selection_plan(target).suggested] == ["Alpha", "Bravo"]
    client.force_login(host)
    _qualify(client, stage, "Alpha", "no")
    _qualify(client, stage, "Charlie", "yes", reason="Won the playoff")
    plan = selection_plan(target)
    assert [r.team.name for r in plan.suggested] == ["Bravo", "Charlie"]
    assert {c.team.name for c in plan.choices if c.ticked} == {"Bravo", "Charlie"}


def _a_form_opened_before_another_hosts_override_is_refused(client, cut_stage, host):
    stage, _target = cut_stage
    client.force_login(host)
    alpha = _team(stage, "Alpha")
    kw = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    page = client.get(reverse("soccer:stage_standings", kwargs=kw))
    card, html = page.context["card"], page.content.decode()
    for tokens in (card["place_tokens"], card["qualify_tokens"]):
        assert f'name="token" value="{tokens[alpha.pk]}"' in html
    _set(client, stage, "Alpha", 2, reason="First host")
    _qualify(client, stage, "Alpha", "no", reason="First host")
    for route, key, value, tokens in (
        ("soccer:place_override", "place", "3", card["place_tokens"]),
        ("soccer:qualify_override", "qualifies", "yes", card["qualify_tokens"]),
    ):
        posted = {"team": alpha.pk, key: value, "reason": "Second host", "token": tokens[alpha.pk]}
        for action in ("set", "reset"):
            stale = client.post(reverse(route, kwargs=kw), {**posted, "action": action})
            assert stale.status_code == 409, (route, action)
            assert stale.context["settings"]["Reason"] == "Second host"
    assert PlaceOverride.objects.get().reason == QualifyOverride.objects.get().reason
    assert PlaceOverride.objects.get().reason == "First host"
    # The page opened after that save has the current tokens.
    card = client.get(reverse("soccer:stage_standings", kwargs=kw)).context["card"]
    for route, tokens in (
        ("soccer:place_override", card["place_tokens"]),
        ("soccer:qualify_override", card["qualify_tokens"]),
    ):
        reset = {"team": alpha.pk, "action": "reset", "token": tokens[alpha.pk]}
        assert client.post(reverse(route, kwargs=kw), reset).status_code == 302
    assert not PlaceOverride.objects.exists() and not QualifyOverride.objects.exists()


# --- Award gameplay points -------------------------------------------------------------------


def _award_gameplay_override_set_show_audit_reset_and_total(
    client, public_tournament, league, host
):
    from soccer.results import award_ranking as ar

    stage = _finished_stage(public_tournament, league)
    client.force_login(host)
    kw = {"slug": public_tournament.slug, "abbrev": league.abbrev}
    url = reverse("soccer:award_ranking_gameplay_override", kwargs=kw)
    alpha = _team(stage, "Alpha")
    computed = next(r for r in ar.award_ranking(league).rows if r.team == alpha).gameplay
    client.post(url, {"team": alpha.pk, "points": "3", "reason": "", "action": "set"})
    public_tournament.refresh_from_db()
    assert "gameplay_overrides" not in (public_tournament.award_scoring or {})
    client.post(url, {"team": alpha.pk, "points": "3", "reason": "Penalty", "action": "set"})
    league.refresh_from_db()
    row = next(r for r in ar.award_ranking(league).rows if r.team == alpha)
    assert row.gameplay == 3 and row.computed_gameplay == computed and row.total == 3
    page = client.get(reverse("soccer:ranking_matches", kwargs={"slug": kw["slug"]}))
    page = page.content.decode()
    assert "data-gameplay-overridden" in page and "Penalty" in page
    assert any(
        "gameplay points" in (e.additional_data or {}).get("override", "")
        and "Penalty" in (e.additional_data or {}).get("override", "")
        for e in LogEntry.objects.all()
    )
    client.post(url, {"team": alpha.pk, "action": "reset"})
    league.refresh_from_db()
    row = next(r for r in ar.award_ranking(league).rows if r.team == alpha)
    assert row.computed_gameplay is None and row.gameplay != 3


def _the_qualification_list_starts_empty_and_an_empty_set_hits_the_guard(client, cut_stage, host):
    from tests.helpers import pick_rows

    stage, _target = cut_stage
    client.force_login(host)
    kw = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    page = client.get(reverse("soccer:stage_standings", kwargs=kw)).content.decode()
    alpha = stage.league.teams.get(name="Alpha").pk
    rows = pick_rows(page, "qualifies")
    assert rows and not any(checked for *_, checked in rows)  # it must not open on "Qualified"
    html = client.post(
        reverse("soccer:qualify_override", kwargs=kw),
        {"team": alpha, "reason": "Played an ineligible player", "action": "set"},
        follow=True,
    ).content.decode()
    assert "Choose qualified or not qualified" in html and not QualifyOverride.objects.exists()


def test_place_overrides(client, public_tournament, league, host, stage):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _a_reason_is_required_and_nothing_changes_without_one,
            _set_shows_the_mark_the_computed_place_and_reorders,
            _set_and_reset_are_audit_logged_with_the_reason,
            _the_final_ranking_override_reaches_the_public_only_when_published,
            _resetting_after_publishing_is_an_unpublished_change_too,
            _a_knockout_ranking_applies_the_override_in_display_order,
            _award_gameplay_override_set_show_audit_reset_and_total,
            Group(
                "cut_stage",
                [
                    _qualification_override_set_show_audit_reset,
                    _advance_pre_ticks_follow_the_qualification_override,
                    _a_form_opened_before_another_hosts_override_is_refused,
                    _the_qualification_list_starts_empty_and_an_empty_set_hits_the_guard,
                ],
            ),
        ],
        client=client,
        public_tournament=public_tournament,
        league=league,
        host=host,
        stage=stage,
        lazy={"cut_stage": cut_stage},
    )
