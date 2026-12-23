"""The Advance wizard: Teams, Seeding, Pairings, Generate, Placement.

Every step offers its default and can be skipped; the stage's own entries are the state.
"""

import datetime
import re
from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, StageEntry, StageRound, Team
from core.roles import Cap
from core.scopes import StaffSnapshot
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.fixtures import commit_proposal, fill_checks, generate_swiss_round, plan_fixtures
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.services.advance import advance_state, placement_summary
from soccer.services.stage_source import expected_team_ids, source_has_results, source_is_complete
from soccer.tests.advance_wizard_helpers import _hidden, _seeds, _team, _teams_step, _url, _walk
from soccer.tests.auto_seed_helpers import _source, _target
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _seeded(target):
    return [e.team.name for e in target.entries.select_related("team").order_by("seed", "id")]


def _flashes(response):
    return [str(m) for m in response.wsgi_request._messages]


def _snapshot(target):
    entries = _seeds(target)
    matches = [
        (m.code.split(":", 1)[-1], m.home_label, m.away_label)
        for m in Match.objects.filter(stage=target).order_by("sequence")
    ]
    return entries, matches


def test_a_swiss_source_into_a_knockout_every_step(host_client, league):
    source = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS, order=1, name="Swiss")
    SoccerStageConfigFactory(stage=source, swiss_rounds=1)
    teams = [TeamFactory(league=league, name=f"T{i}", start_number=i) for i in range(1, 7)]
    for team in teams:
        StageEntryFactory(stage=source, team=team)
    round_ = StageRound.objects.create(stage=source, index=1, paired_at=timezone.now())
    seq = 0
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            seq += 1
            MatchFactory(
                stage=source,
                sequence=seq,
                home_team=home,
                away_team=away,
                status=Match.Status.COMPLETED,
                home_goals=2,
                away_goals=0,
                home_points=3,
                away_points=0,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
                stage_round=round_,
            )
    target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
    SoccerStageConfigFactory(
        stage=target, seed_source_stage=source, se_bracket_size=4, third_place_match=False
    )

    # 1. Teams: the top four are pre-ticked and nothing is saved by looking.
    html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
    assert 'id="advance-steps"' in html and "1. Teams" in html
    assert re.findall(r'aria-label="Advance ([^"]+)"\s*checked', html) == [
        "T1",
        "T2",
        "T3",
        "T4",
    ]
    assert not target.entries.exists()
    assert 'id="advance-tie"' not in html and 'name="tie_ok"' not in html  # a clean cut
    resp = _teams_step(host_client, target, "T1", "T2", "T3", "T4")
    assert resp.url == _url(target, "soccer:advance_seeding")
    assert _seeded(target) == ["T1", "T2", "T3", "T4"]

    # 2. Seeding.
    html = host_client.get(resp.url).content.decode()
    assert "Step 2 of 5" in html and 'name="seed-' in html
    assert _url(target, "soccer:advance_preview") in html  # every step can go back
    resp = host_client.post(resp.url, {})
    assert resp.url == _url(target, "soccer:advance_pairings")

    # 3. Pairings: the proposal, nothing written.
    html = host_client.get(resp.url).content.decode()
    assert "Step 3 of 5" in html and 'id="fixture-preview"' in html
    assert 'id="update-preview"' in html
    assert not Match.objects.filter(stage=target).exists()

    # 4. Generate.
    html = host_client.get(_url(target, "soccer:advance_generate")).content.decode()
    assert "Step 4 of 5" in html and "locks the team list" in html
    resp = host_client.post(_url(target, "soccer:advance_generate"), _hidden(html))
    assert resp.status_code == 302 and resp.url == _url(target, "soccer:advance_placement")
    assert Match.objects.filter(stage=target).count() == 3

    # 5. Placement.
    html = host_client.get(resp.url).content.decode()
    assert "Step 5 of 5" in html and 'id="placement-tools"' in html


def test_skipping_every_step_gives_what_one_click_advance_gives(
    host_client,
    tournament,
    advanceable,
    league,
):
    one_click = advanceable(n=5, size=4)
    resp = host_client.post(_url(one_click, "soccer:advance_confirm"))
    assert resp.status_code == 302  # nothing changed, so it asks nothing
    want = _snapshot(one_click)

    # A second, identical league, walked through with "Next" everywhere.
    other = LeagueFactory(tournament=tournament, abbrev="OT", name="Other")
    source = StageFactory(league=other, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
    target = StageFactory(league=other, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
    SoccerStageConfigFactory(
        stage=target, seed_source_stage=source, se_bracket_size=4, third_place_match=False
    )
    for i in range(1, 6):
        StageEntryFactory(
            stage=source, team=TeamFactory(league=other, name=f"Team{i}", start_number=i)
        )
    teams = {t.name: t for t in other.teams.all()}
    seq = 0
    for i in range(1, 6):
        for j in range(i + 1, 6):
            seq += 1
            MatchFactory(
                stage=source,
                group=1,
                sequence=seq,
                home_team=teams[f"Team{i}"],
                away_team=teams[f"Team{j}"],
                status=Match.Status.COMPLETED,
                home_goals=2,
                away_goals=0,
                home_points=3,
                away_points=0,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
            )
    resp = _walk(host_client, target)
    assert resp.status_code == 302 and resp.url == _url(target, "soccer:advance_placement")
    got = _snapshot(target)
    assert got[0] == want[0]  # the same seeds
    strip = lambda rows: [(c.rsplit("#", 1)[-1], h, a) for c, h, a in rows]  # noqa: E731
    assert strip(got[1]) == strip(want[1])


def _skip(client, target, *names, **extra):
    ids = [_team(target, n).pk for n in names]
    return client.post(
        _url(target, "soccer:advance_confirm"), {"selection": "1", "advance": ids, **extra}
    )


def _entry(target, name):
    return StageEntry.objects.get(stage=target, team=_team(target, name))


def test_the_teams_and_seeding_steps_keep_hand_seeds_and_refuse_stale_forms(
    host_client, host, advanceable, league
):
    """One stage walked through Teams, Seeding and the stale Generate form (each step needs the
    one before it, so the facets share a world instead of building a source ranking each)."""
    TeamFactory(league=league, name="Guest")
    target = advanceable(n=6, size=4)
    preview_url = _url(target, "soccer:advance_preview")
    seeding_url = _url(target, "soccer:advance_seeding")
    gen_url = _url(target, "soccer:advance_generate")

    # V1-28: the step bar marks the span, and nothing is ticked yet.
    html = host_client.get(preview_url).content.decode()
    assert re.search(r'<span class="pill ok" aria-current="step">1\. Teams', html)
    assert "<li" in html and not re.search(r"<li[^>]*aria-current", html)
    assert 'name="confirm"' not in html
    assert "✓" not in html

    # Without teams the Seeding step sends the host back; one team is too few and writes nothing.
    resp = host_client.get(seeding_url)
    assert resp.status_code == 302 and resp.url == preview_url
    resp = _teams_step(host_client, target, "Team1")
    assert resp.url == preview_url and not target.entries.exists()
    assert any("at least 2" in m for m in _flashes(resp))

    # V1-23: only teams this page chose count as chosen earlier.
    StageEntryFactory(stage=target, team=_team(target, "Team5"), seed=1)  # entered by hand
    assert b"advance-resumed" not in host_client.get(preview_url).content
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
    assert b"advance-resumed" in host_client.get(preview_url).content
    created = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(StageEntry),
        action=LogEntry.Action.CREATE,
        object_pk__in=[str(pk) for pk in target.entries.values_list("pk", flat=True)],
    )
    assert created.count() == 4, "the selection is audited"

    # A number below one is refused; a number moves that team up and the others make room.
    refused = host_client.post(seeding_url, {f"seed-{_entry(target, 'Team3').pk}": 0})
    assert refused.url == seeding_url
    assert _seeds(target) == {"Team1": 1, "Team2": 2, "Team3": 3, "Team4": 4}
    resp = host_client.post(seeding_url, {f"seed-{_entry(target, 'Team3').pk}": 1})
    assert resp.url == _url(target, "soccer:advance_pairings")
    assert _seeds(target) == {"Team3": 1, "Team1": 2, "Team2": 3, "Team4": 4}
    log = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(StageEntry),
        object_pk=str(_entry(target, "Team3").pk),
        action=LogEntry.Action.UPDATE,
    )
    assert log.exists() and log.first().actor == host, "the seed override is audited"
    # V1-8: a larger number puts the team exactly there.
    host_client.post(seeding_url, {f"seed-{_entry(target, 'Team1').pk}": 3})
    assert _seeds(target) == {"Team3": 1, "Team2": 2, "Team1": 3, "Team4": 4}

    # The ranking order can be restored, and the page says what goes.
    host_client.post(seeding_url, {f"seed-{_entry(target, 'Team4').pk}": 1})
    html = host_client.get(seeding_url).content.decode()
    assert 'id="seeding-reset"' in html and "<strong>Replaces:</strong>" in html
    assert "including any you set by hand" in html
    assert "Team4 1" in html  # the hand-set seed that goes
    assert "the order of the ranking: " in html and "Team4 4" in html
    resp = host_client.post(seeding_url, {"reset": "1"})
    assert resp.url == seeding_url
    assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]

    # Changing the teams first names who goes and who comes; nothing is written yet.
    ids = [_team(target, n).pk for n in ("Team1", "Team2", "Team3", "Team5")]
    resp = host_client.post(
        _url(target, "soccer:advance_teams"), {"selection": "1", "advance": ids}
    )
    html = resp.content.decode()
    assert resp.status_code == 200
    assert "removes 1 team (Team4) and adds 1 (Team5)" in html
    assert 'name="confirm_replace"' in html
    assert "Team4" in _seeded(target) and "Team5" not in _seeded(target)

    # V1-26: a seeding form rendered for other entries is refused, a fresh one is taken.
    html = host_client.get(seeding_url).content.decode()
    token = re.search(r'name="entries_token" value="([^"]+)"', html).group(1)
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team5")  # another tab
    before = _seeds(target)
    entry = _entry(target, "Team1")
    resp = host_client.post(seeding_url, {"entries_token": token, f"seed-{entry.pk}": 3})
    assert resp.url == seeding_url and _seeds(target) == before
    assert any("changed since" in m for m in _flashes(resp))
    fresh = re.search(
        r'name="entries_token" value="([^"]+)"', host_client.get(seeding_url).content.decode()
    )
    ok = host_client.post(seeding_url, {"entries_token": fresh.group(1), f"seed-{entry.pk}": 3})
    assert ok.url == _url(target, "soccer:advance_pairings")

    # Pairings write nothing, and Generate refuses a stale preview (V1-7: keeping the hand edits).
    benched = _team(target, "Team2").pk
    html = host_client.get(gen_url, {"bench": benched}).content.decode()
    fields = _hidden(html)
    assert fields["bench"] == [str(benched)] and not Match.objects.filter(stage=target).exists()
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")  # after the host looked
    resp = host_client.post(gen_url, fields)
    assert resp.status_code == 200 and not Match.objects.filter(stage=target).exists()
    assert _hidden(resp.content.decode())["bench"] == [str(benched)]
    assert host_client.post(gen_url, {}).status_code in (200, 400)  # no fingerprint: refused
    assert not Match.objects.filter(stage=target).exists()

    # V1-9: skipping the steps keeps the seeds set by hand.
    host_client.post(seeding_url, {f"seed-{_entry(target, 'Team3').pk}": 1})
    by_hand = _seeds(target)
    assert by_hand["Team3"] == 1
    _skip(host_client, target, "Team1", "Team2", "Team3", "Team4")
    assert _seeds(target) == by_hand and Match.objects.filter(stage=target).exists()


def test_the_teams_step_slots_new_teams_by_rank_and_skip_names_who_goes(
    host_client, advanceable, league
):
    TeamFactory(league=league, name="Guest")
    target = advanceable(n=6, size=4)
    seeding_url = _url(target, "soccer:advance_seeding")
    preview_url = _url(target, "soccer:advance_preview")

    # New teams are slotted in by their source rank.
    _teams_step(host_client, target, "Team2", "Team3", "Team4", "Team5")
    assert _seeded(target) == ["Team2", "Team3", "Team4", "Team5"]  # no hand seeds: by rank
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
    assert _seeded(target) == ["Team1", "Team2", "Team3", "Team4"]
    _teams_step(host_client, target, "Team2", "Team3", "Team4", "Team5")
    host_client.post(seeding_url, {f"seed-{_entry(target, 'Team5').pk}": 1})
    assert _seeded(target) == ["Team5", "Team2", "Team3", "Team4"]
    # Team4 out, Team1 (the best ranked) in: the hand-set Team5 stays first, Team2 and
    # Team3 keep their order, and Team1 goes in at its rank's place, not after them.
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team5")
    assert _seeded(target) == ["Team1", "Team5", "Team2", "Team3"]
    # Team3 out, Team4 in (3rd by rank of the four): slotted at index 2, before Team2.
    _teams_step(host_client, target, "Team1", "Team2", "Team4", "Team5")
    assert _seeded(target) == ["Team1", "Team5", "Team4", "Team2"]

    # A changed team set keeps the seeds the host set for the teams that stay.
    host_client.post(seeding_url, {"reset": "1"})
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")
    host_client.post(seeding_url, {f"seed-{_entry(target, 'Team4').pk}": 1})
    assert _seeded(target) == ["Team4", "Team1", "Team2", "Team3"]
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4")  # the same teams again
    assert _seeded(target) == ["Team4", "Team1", "Team2", "Team3"]
    resp = _teams_step(host_client, target, "Team1", "Team2", "Team4", "Team5")
    assert _seeded(target) == ["Team4", "Team1", "Team2", "Team5"]
    assert any("kept" in m for m in _flashes(resp))
    _teams_step(host_client, target, "Team1", "Team2", "Team5", "Team6")  # the hand-seeded team out
    assert _seeded(target) == ["Team1", "Team2", "Team5", "Team6"]

    # Back on the page: the teams chosen earlier, and the picker offers every league team.
    _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team6")
    html = host_client.get(preview_url).content.decode()
    checked = r'aria-label="Advance ([^"]+)"\s*checked'
    assert re.findall(checked, html) == ["Team1", "Team2", "Team3", "Team6"]
    assert 'id="advance-resumed"' in html
    for name in ("Team1", "Team6", "Guest"):
        assert f'aria-label="Advance {name}"' in html
    html = host_client.get(preview_url + "?qualifiers=1").content.decode()
    assert re.findall(checked, html) == ["Team1", "Team2", "Team3", "Team4"]

    # Skipping the steps first names who goes and who comes, then does the one-click work.
    resp = host_client.post(_url(target, "soccer:advance_confirm"))
    html = resp.content.decode()
    assert resp.status_code == 200 and "<strong>Replaces:</strong>" in html
    assert "removes 1 team (Team6) and adds 1 (Team4)" in html
    assert 'name="confirm_replace"' in html
    assert f'action="{_url(target, "soccer:advance_confirm")}"' in html
    assert "Team6" in _seeded(target) and not Match.objects.filter(stage=target).exists()
    resp = host_client.post(_url(target, "soccer:advance_confirm"), {"confirm_replace": "1"})
    assert resp.status_code == 302
    assert "Team6" not in _seeded(target) and "Team4" in _seeded(target)
    assert Match.objects.filter(stage=target).count() == 3


def test_a_manual_add_a_seed_override_and_a_swap_survive_generate_and_placement_follows(
    host_client, league, advanceable, monkeypatch
):
    TeamFactory(league=league, name="Guest", start_number=99)
    target = advanceable(n=6, size=4)
    html = host_client.get(_url(target, "soccer:advance_placement")).content.decode()
    assert 'id="placement-nothing"' in html  # a stage without matches has nothing to place

    # Teams: untick Team4, bring in Guest (a league team outside the source).
    resp = _teams_step(host_client, target, "Team1", "Team2", "Team3", "Guest")
    assert resp.url == _url(target, "soccer:advance_seeding")
    assert _seeded(target) == ["Team1", "Team2", "Team3", "Guest"]

    # Seeding: Team3 becomes the top seed.
    body = {f"seed-{e.pk}": e.seed for e in target.entries.all()}
    body[f"seed-{_entry(target, 'Team3').pk}"] = 1
    resp = host_client.post(_url(target, "soccer:advance_seeding"), body)
    assert resp.url == _url(target, "soccer:advance_pairings")
    assert _seeded(target) == ["Team3", "Team1", "Team2", "Guest"]

    # Pairings: swap the away team of the first semi with the home team of the second.
    html = host_client.get(resp.url).content.decode()
    seats = re.findall(r'name="seat-([^"]+)"', html)
    assert len(seats) == 4
    ids = {n: _team(target, n).pk for n in ("Team1", "Team2", "Team3", "Guest")}
    # Seeds 1 v 4 and 2 v 3 before the swap: Team3 v Guest, Team1 v Team2.
    edits = {
        f"seat-{seats[0]}": ids["Team3"],
        f"seat-{seats[1]}": ids["Team1"],
        f"seat-{seats[2]}": ids["Guest"],
        f"seat-{seats[3]}": ids["Team2"],
    }
    assert "Team3" in host_client.get(resp.url, edits).content.decode()

    # Generate carries the edits, and the matches keep them.
    gen = host_client.get(_url(target, "soccer:advance_generate"), edits).content.decode()
    resp = host_client.post(_url(target, "soccer:advance_generate"), _hidden(gen))
    assert resp.url == _url(target, "soccer:advance_placement")
    semis = list(Match.objects.filter(stage=target, code__regex=r"SF\d").order_by("sequence"))
    assert [(m.home_team.name, m.away_team.name) for m in semis] == [
        ("Team3", "Team1"),
        ("Guest", "Team2"),
    ]
    # The manual add and the seed override are what the stage holds (the swap moved the
    # seats it was made for, as hand edits always do).
    assert _seeded(target)[0] == "Team3"
    assert set(_seeded(target)) == {"Team1", "Team2", "Team3", "Guest"}

    # Placement without planned times: the tools are offered and nothing is placed.
    url = _url(target, "soccer:advance_placement")
    html = host_client.get(url).content.decode()
    assert 'id="placement-kept"' not in html
    assert "None of them has a time yet" in html
    assert _url(target, "tournament:stage_autoplace_confirm") in html
    assert _url(target, "soccer:stage_schedule") in html
    assert "Suggested" in html
    assert not target.matches.filter(scheduled_start__isnull=False).exists()

    # V1-24: planning the referees needs the referee right.
    assert b"Plan the referees" in host_client.get(url).content
    original = StaffSnapshot.caps
    monkeypatch.setattr(
        StaffSnapshot,
        "caps",
        lambda self, *a, **k: original(self, *a, **k) - {Cap.REFEREES_MANAGE},
    )
    page = host_client.get(url)
    assert page.status_code == 200 and b"Plan the referees" not in page.content
    monkeypatch.undo()

    # After generate the earlier steps lead to placement, and the Teams page says why.
    for name in ("advance_seeding", "advance_pairings", "advance_generate"):
        resp = host_client.get(_url(target, f"soccer:{name}"))
        assert resp.url == url, name
    html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
    assert "already has fixtures" in html


def test_planned_times_are_kept_and_the_rest_can_be_placed(host_client, advanceable, tournament):
    target = advanceable(n=4, size=4)
    host_client.post(_url(target, "tournament:stage_plan_fixtures_confirm"))
    start = timezone.make_aware(
        datetime.datetime.combine(tournament.start_date, datetime.time(9, 0))
    )
    rows = list(Match.objects.filter(stage=target).order_by("sequence"))
    for i, match in enumerate(rows[:2]):
        match.scheduled_start = start + datetime.timedelta(hours=i)
        match.save(update_fields=["scheduled_start"])
    assert _walk(host_client, target).status_code == 302
    url = _url(target, "soccer:advance_placement")
    summary = placement_summary(target)
    assert (summary.total, summary.placed, summary.unplaced) == (3, 2, 1)
    html = host_client.get(url).content.decode()
    assert "2 of them already have a time" in html and "1 still needs a time" in html
    assert 'id="placement-tools"' in html

    rows[2].scheduled_start = start + datetime.timedelta(hours=2)
    rows[2].save(update_fields=["scheduled_start"])
    before = {m.code: m.scheduled_start for m in target.matches.all()}
    html = host_client.get(url).content.decode()
    assert 'id="placement-kept"' in html and "3 of them already have a time" in html
    assert "Nothing is left to schedule." in html and 'id="placement-tools"' not in html
    assert {m.code: m.scheduled_start for m in target.matches.all()} == before


def test_a_tie_at_the_cut_is_shown_decided_by_the_host_and_skip_needs_the_tick(
    host_client, advanceable, tournament
):
    target = advanceable(n=4, size=2, draws=True)
    preview_url = _url(target, "soccer:advance_preview")
    html = host_client.get(preview_url).content.decode()
    assert 'id="advance-tie"' in html and "decided by start number" in html
    assert 'id="advance-tied"' in html and 'name="tie_ok"' in html

    # "Next" with the pre-ticked teams and no decision: back to the page, nothing written.
    resp = _teams_step(host_client, target, "Team1", "Team2")
    assert resp.url == preview_url and not target.entries.exists()
    assert any("level at the cut line" in m for m in _flashes(resp))
    # Keeping the order is the decision; so is ticking the other tied team.
    resp = _teams_step(host_client, target, "Team1", "Team2", tie_ok="1")
    assert resp.url == _url(target, "soccer:advance_seeding")
    assert _seeded(target) == ["Team1", "Team2"]
    resp = _teams_step(host_client, target, "Team1", "Team3")
    assert resp.url == _url(target, "soccer:advance_seeding")
    assert set(_seeded(target)) == {"Team1", "Team3"}

    # The wizard and the tie page agree.
    state = advance_state(target)
    assert state.tie_at_cut and state.cut.tie_at_cut
    assert state.cut_snapshot == state.plan.snapshot
    assert state.source is not None
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={
            "slug": target.league.tournament.slug,
            "abbrev": target.league.abbrev,
            "pk": target.pk,
        },
    )
    html = host_client.get(url).content.decode()
    assert "Confirm qualification decided by start number" in html

    # V1-9: skipping the steps needs the tick on a tie at the cut.
    names = [t.name for t in Team.objects.filter(pk__in=state.plan.suggested_ids)]
    refused = _skip(host_client, target, *names)
    assert refused.status_code == 302 and refused.url == preview_url
    assert not Match.objects.filter(stage=target).exists()
    accepted = _skip(host_client, target, *names, tie_ok="1", confirm_replace="1")
    assert accepted.status_code == 302 and accepted.url != preview_url
    assert Match.objects.filter(stage=target).exists()

    # The wizard writes nothing when the tournament is archived.
    held = set(target.entries.values_list("team_id", flat=True))
    tournament.is_archived = True
    tournament.save()
    resp = _teams_step(host_client, target, "Team1", "Team2")
    assert resp.status_code == 423
    assert set(target.entries.values_list("team_id", flat=True)) == held


def test_a_source_without_results_is_refused_at_every_step_and_the_league_page_says_why(
    host_client, advanceable, league
):
    target = advanceable(n=4, size=4, complete=False)
    Match.objects.filter(stage=target.soccer_config.seed_source_stage).delete()
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    html = host_client.get(url).content.decode()
    assert 'data-advance-reason="source_no_results"' in html
    assert "has no results yet" in html
    # The to-do list may name the step, marked as waiting; the stage row has no link.
    for hit in re.finditer("advance/preview/", html):
        assert "todo-wait" in html[hit.end() : hit.end() + 400]

    state = advance_state(target)
    assert not state.is_eligible and state.reason == "source_no_results"
    assert "has no results yet" in state.reason_copy
    html = host_client.get(_url(target, "soccer:advance_preview")).content.decode()
    assert 'id="advance-no-results"' in html and 'id="advance-form"' not in html
    resp = _teams_step(host_client, target, "Team1", "Team2")
    assert resp.url == _url(target, "soccer:advance_preview")
    assert not target.entries.exists()
    for name in ("advance_seeding", "advance_pairings", "advance_generate"):
        assert host_client.get(_url(target, f"soccer:{name}")).status_code == 302
    resp = host_client.post(_url(target, "soccer:advance_generate"), {})
    assert resp.status_code == 302 and not Match.objects.filter(stage=target).exists()
    # The one-click path refuses too, in the same words.
    resp = host_client.post(_url(target, "soccer:advance_confirm"))
    report = host_client.get(resp.url).content.decode()
    assert "has no results yet" in report and not target.entries.exists()


def test_a_second_advance_post_keeps_the_first_report_and_hands_over_to_placement(
    host_client, advanceable
):
    target = advanceable(n=4, size=4)
    ids = [t.pk for t in Team.objects.filter(league=target.league)]
    body = {"selection": "1", "advance": ids}
    first = host_client.post(_url(target, "soccer:advance_confirm"), body)
    assert first.status_code == 302 and first.url == _url(target, "soccer:advance_report")
    second = host_client.post(_url(target, "soccer:advance_confirm"), body)
    assert second.status_code == 302 and second.url == _url(target, "soccer:advance_report")
    page = host_client.get(second.url)
    assert b"already has fixtures" not in page.content
    assert _url(target, "soccer:advance_placement") in page.content.decode()  # the same step
    assert b"Generated" in page.content or b"match" in page.content


def test_one_click_rechecks_readiness_after_the_saved_source_is_reopened(
    host_client, host, advanceable
):
    from soccer.services.match_reopen import reopen_match

    target = advanceable()
    source = target.soccer_config.seed_source_stage
    assert _teams_step(host_client, target, "Team1", "Team2", "Team3", "Team4").status_code == 302
    selected = list(target.entries.values_list("team_id", flat=True))
    source_match = source.matches.filter(status=Match.Status.COMPLETED, is_bye=False).first()
    assert reopen_match(match=source_match, actor=host, submitted_version=source_match.version).ok
    assert not advance_state(target).is_eligible

    response = host_client.post(
        _url(target, "soccer:advance_confirm"), {"selection": "1", "advance": selected}
    )

    assert response.status_code == 302
    assert not target.matches.exists()
    assert not target.entries.filter(frozen_at__isnull=False).exists()
    assert set(target.entries.values_list("team_id", flat=True)) == set(selected)


def test_v1_2_expected_team_ids_follow_the_receiving_stages_place_range():
    source, teams = _source(8)
    target = _target(source, size=4, takes_from_place=5, takes_to_place=8)
    ids, found_source = expected_team_ids(Stage.objects.get(pk=target.pk))
    assert found_source == source
    assert ids == {team.pk for team in teams[4:8]}


def test_v1_3_unpaired_planned_swiss_rows_do_not_block_an_early_end():
    source, _teams = _source(4)
    with unlogged_writes("test data: turn the round robin source into a Swiss stage"):
        Stage.objects.filter(pk=source.pk).update(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfig.objects.filter(stage=source).update(rr_legs=None, swiss_rounds=3)
    source = Stage.objects.get(pk=source.pk)
    paired = StageRound.objects.create(stage=source, index=1, paired_at=timezone.now())
    with unlogged_writes("test data: put the played matches into round 1"):
        Match.objects.filter(stage=source).update(stage_round=paired)
    for index in (2, 3):  # planned ahead, never paired
        planned = StageRound.objects.create(stage=source, index=index, paired_at=None)
        MatchFactory(stage=source, stage_round=planned, home_team=None, away_team=None)
    assert source_has_results(source)
    assert source_is_complete(source)


def test_v1_4_reset_to_source_ignores_rows_planned_ahead(host_client, league):
    first = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=1)
    SoccerStageConfigFactory(stage=first, se_bracket_size=4)
    MatchFactory(
        stage=first,
        home_team=None,
        away_team=None,
        home_placeholder="Seed 1",
        away_placeholder="Seed 4",
    )
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": first.pk},
    )

    assert host_client.get(url).status_code == 200  # the confirm page, not "unfreeze it first"

    MatchFactory(stage=first)  # a real fixture: now it refuses
    assert host_client.get(url).status_code == 302


@pytest.mark.parametrize("one_click", [False, True])
def test_v1_15_source_planned_swiss_rounds_are_kept_until_generation(
    host_client, league, one_click
):
    from soccer.tests.factories import make_soccer_stage
    from soccer.tests.swiss_fixtures_helpers import _play

    source, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3, league=league)
    round_one = generate_swiss_round(source)
    _play(round_one)
    planned = Match.objects.filter(stage=source, stage_round__paired_at__isnull=True)
    assert planned.count() == 4
    target = StageFactory(
        league=source.league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=source.order + 1
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=2, seed_source_stage=source)
    ids = [t.pk for t in Team.objects.filter(league=source.league).order_by("start_number")[:2]]

    response = host_client.post(
        _url(target, "soccer:advance_confirm" if one_click else "soccer:advance_teams"),
        {"selection": "1", "advance": ids, "confirm_replace": "1"},
    )

    assert response.status_code == 302
    assert target.entries.count() == 2
    if not one_click:
        assert planned.count() == 4  # still planned: the host may leave the wizard here

        html = host_client.get(_url(target, "soccer:advance_generate")).content.decode()
        host_client.post(_url(target, "soccer:advance_generate"), _hidden(html))

    assert Match.objects.filter(stage=target).exists()
    assert not Match.objects.filter(stage=source, stage_round__paired_at__isnull=True).exists()


def _planned_world(league):
    from soccer.schedule import autoplace as scheduling
    from soccer.tests.factories import make_soccer_stage
    from soccer.tests.scheduling_helpers import (
        eligible_referee,
        open_field,
        scheduled_match,
        slot_25,
    )
    from soccer.tests.swiss_fixtures_helpers import _play

    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=2, league=league)
    tournament = league.tournament
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_threshold_minutes = 0
    template.save(update_fields=["rest_threshold_minutes"])
    open_field(tournament, end=datetime.time(18))
    eligible_referee(league)
    commit_proposal(stage, fingerprint=plan_fixtures(stage).fingerprint())
    scheduling.autoplace_stage(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    planned = list(Match.objects.filter(stage=stage, stage_round__index=2).order_by("sequence"))
    assert all(m.scheduled_start for m in planned)
    # Every team also plays elsewhere at the first planned row's time.
    other = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=stage.order + 1)
    teams = list(Team.objects.filter(league=league).order_by("pk"))
    extra = open_field(tournament, end=datetime.time(18))
    for sequence, (home, away) in enumerate(((teams[0], teams[1]), (teams[2], teams[3]))):
        scheduled_match(
            other,
            sequence=sequence + 1,
            start=planned[0].scheduled_start,
            field=extra,
            home_team=home,
            away_team=away,
        )
    return stage, planned


def _post_next_round(client, stage, **extra):
    body = {"fingerprint": plan_fixtures(stage).fingerprint(), **extra}
    return client.post(_url(stage, "tournament:stage_next_round"), body)


def test_filling_a_planned_row_checks_its_teams_and_the_automatic_pairing_never_asks(
    host_client, league, monkeypatch
):
    """V1-16: the teams paired into a planned row get the usual overlap and rest checks."""
    stage, planned = _planned_world(league)
    with transaction.atomic():  # the automatic pairing never asks (undone for the next check)
        assert generate_swiss_round(stage, keep_planned=True).paired_at is not None
        transaction.set_rollback(True)
    template = league.tournament.schedule_template
    template.rest_threshold_minutes = 30
    template.save()
    now = [planned[0].scheduled_start - datetime.timedelta(minutes=31)]
    monkeypatch.setattr(fill_checks, "timezone", SimpleNamespace(now=lambda: now[0]))
    first = _post_next_round(host_client, stage)
    assert first.status_code == 200
    first_kinds = re.findall(r'name="confirm_kinds" value="([^"]+)"', first.content.decode())
    assert "team_overlap" in first_kinds and "short_notice" not in first_kinds
    assert b"confirm_red" in first.content and b"Generate anyway" in first.content
    assert StageRound.objects.get(stage=stage, index=2).paired_at is None
    amber_only = _post_next_round(
        host_client, stage, confirm_blocked="1", confirm_kinds=["team_overlap"]
    )
    assert amber_only.status_code == 200  # the amber button does not cover a red kind
    assert StageRound.objects.get(stage=stage, index=2).paired_at is None

    now[0] += datetime.timedelta(minutes=2)
    second = _post_next_round(host_client, stage, confirm_red="1", confirm_kinds=first_kinds)
    second_kinds = re.findall(r'name="confirm_kinds" value="([^"]+)"', second.content.decode())

    assert second.status_code == 200
    assert set(first_kinds) | {"short_notice"} <= set(second_kinds)
    assert b'name="confirm_red"' in second.content
    accepted = _post_next_round(host_client, stage, confirm_red="1", confirm_kinds=second_kinds)
    assert accepted.status_code == 302
    assert StageRound.objects.get(stage=stage, index=2).paired_at is not None
    assert Match.objects.get(pk=planned[0].pk).scheduled_start == planned[0].scheduled_start


def test_v1_27_a_refused_reset_does_not_leave_the_implied_source_link(host_client, advanceable):
    target = advanceable(n=4, size=4, complete=False)  # the source still has matches to play
    with unlogged_writes("test data: a stage whose source is only implied by its position"):
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=None)
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={
            "slug": target.league.tournament.slug,
            "abbrev": target.league.abbrev,
            "pk": target.pk,
        },
    )

    response = host_client.post(url)

    assert response.status_code == 302
    assert not target.entries.exists()
    assert SoccerStageConfig.objects.get(stage=target).seed_source_stage_id is None
