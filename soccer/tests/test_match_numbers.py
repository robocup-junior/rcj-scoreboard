"""Match numbers: unique per tournament, the lookup, the URLs and the old-link redirects."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from urllib.parse import quote

import pytest
from auditlog.models import LogEntry
from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db import connection
from django.urls import reverse

from core.tests.factories import StageFactory, TournamentFactory
from soccer.match_numbers import assign_numbers, find_match, parse_number
from soccer.models import Match, ScheduleTemplate
from soccer.tests.factories import MatchFactory

number_matches = import_module("soccer.migrations.0055_match_number").number_matches

pytestmark = pytest.mark.django_db


@pytest.fixture
def second_stage(league):
    return StageFactory(league=league, name="Round 2", stage_type="round_robin")


def _url(name, match, **extra):
    slug = match.stage.league.tournament.slug
    return reverse(f"soccer:{name}", kwargs={"slug": slug, "number": match.number, **extra})


def test_numbers_run_on_across_the_stages_of_a_tournament(stage, second_stage):
    a, b = MatchFactory(stage=stage), MatchFactory(stage=stage)
    c = MatchFactory(stage=second_stage)
    assert [a.number, b.number, c.number] == [1, 2, 3]


def test_two_tournaments_each_start_at_one():
    assert MatchFactory().number == MatchFactory().number == 1


def test_a_duplicate_number_is_refused_on_save(stage, second_stage):
    a = MatchFactory(stage=stage)
    other = MatchFactory(stage=second_stage)
    other.number = a.number
    with pytest.raises(ValidationError) as caught:
        other.save()
    assert "number" in caught.value.message_dict


def test_a_hole_in_the_middle_is_never_filled(stage):
    a, b, c = (MatchFactory(stage=stage) for _ in range(3))
    b.delete()
    d = MatchFactory(stage=stage)
    assert (a.number, c.number, d.number) == (1, 3, 4)


def test_a_bye_has_no_number(stage):
    bye = MatchFactory(stage=stage, is_bye=True, away_team=None)
    assert bye.number is None


def test_find_match_takes_a_number_a_hash_number_or_a_code(stage):
    match = MatchFactory(stage=stage)
    tournament = stage.league.tournament
    assert parse_number(" #7 ") == 7
    assert parse_number("SE#2:07") is None
    assert find_match(tournament, match.number) == match
    assert find_match(tournament, f"#{match.number}") == match
    assert find_match(tournament, match.code) == match
    assert find_match(tournament, "999") is None
    assert find_match(TournamentFactory(), match.number) is None


def test_the_number_url_resolves_and_the_old_code_url_redirects(stage, host_client):
    match = MatchFactory(stage=stage)
    slug = stage.league.tournament.slug
    new = _url("match_edit", match)
    assert new == f"/t/{slug}/matches/{match.number}/edit/"
    assert host_client.get(new).status_code == 200
    quoted = match.code.replace("#", "%23").replace(":", "%3A")
    response = host_client.get(f"/t/{slug}/matches/{quoted}/edit/?next=/x/")
    assert response.status_code == 308
    assert response["Location"] == new + "?next=/x/"
    schedule = host_client.get(f"/t/{slug}/matches/{quoted}/schedule/")
    assert schedule["Location"] == _url("match_schedule", match)
    assert host_client.get(f"/t/{slug}/matches/NOPE%231/edit/").status_code == 404


def test_the_jump_box_takes_a_number_and_says_so_in_place(stage, host_client):
    match = MatchFactory(stage=stage)
    url = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": stage.league.tournament.slug})
    ok = host_client.get(url, {"code": str(match.number)})
    assert ok.status_code == 302
    assert ok["Location"] == _url("match_edit", match)
    miss = host_client.get(url, {"code": "9999"}, follow=True)
    assert "There is no match 9999" in miss.content.decode()


def test_the_entry_row_popup_takes_a_number_or_a_code(stage, host_client):
    match = MatchFactory(stage=stage)
    slug = stage.league.tournament.slug
    for ref in (str(match.number), match.code):
        url = reverse("soccer:match_entry_row", kwargs={"slug": slug, "ref": ref})
        assert host_client.get(url).status_code == 200


def test_the_entry_row_popup_rejects_a_bye_code(stage, host_client):
    bye = MatchFactory(stage=stage, is_bye=True, away_team=None)
    url = reverse(
        "soccer:match_entry_row",
        kwargs={"slug": stage.league.tournament.slug, "ref": bye.code},
    )

    assert host_client.get(url).status_code == 404


def test_the_legacy_entry_row_url_redirects_to_the_supported_popup(stage, host_client):
    match = MatchFactory(stage=stage)
    slug = stage.league.tournament.slug
    old_url = f"/t/{slug}/matches/{quote(match.code, safe='')}/entry-row/?from=legacy"
    response = host_client.get(old_url, follow=True)
    expected = reverse("soccer:match_entry_row", kwargs={"slug": slug, "ref": str(match.number)})

    assert response.redirect_chain == [(expected + "?from=legacy", 308)]
    assert response.status_code == 200
    assert match.code in response.content.decode()


def test_the_display_is_number_first_with_the_global_identifier(stage):
    match = MatchFactory(stage=stage)
    league = stage.league
    assert match.label == f"#{match.number}"
    assert match.long_label == (
        f"#{match.number} ({league.tournament.slug} · {league.abbrev} · {stage.name})"
    )


def _clear_numbers(*matches):
    Match.objects.filter(pk__in=[m.pk for m in matches]).update(number=None)


def test_the_back_fill_keeps_unique_sequences(stage):
    rows = [MatchFactory(stage=stage, sequence=i) for i in (1, 2, 3)]
    _clear_numbers(*rows)
    number_matches(django_apps, None)
    assert sorted(Match.objects.values_list("number", flat=True)) == [1, 2, 3]


def test_the_back_fill_renumbers_clashing_sequences_in_stage_order_and_logs_it(stage, second_stage):
    one = MatchFactory(stage=stage, sequence=1)
    two = MatchFactory(stage=second_stage, sequence=1)  # a clash across stages
    three = MatchFactory(stage=second_stage, sequence=2)
    _clear_numbers(one, two, three)
    number_matches(django_apps, None)
    assert [Match.objects.get(pk=m.pk).number for m in (one, two, three)] == [1, 2, 3]
    tournament_id = stage.league.tournament_id
    assert LogEntry.objects.filter(additional_data__tournament_id=tournament_id).exists()


def test_deleting_the_last_match_does_not_free_its_number(stage):
    matches = [MatchFactory(stage=stage) for _ in range(40)]
    matches[-1].delete()
    assert MatchFactory(stage=stage).number == 41


def test_the_counter_never_goes_down_and_starts_above_the_highest_number(stage):
    first = MatchFactory(stage=stage)
    template = ScheduleTemplate.objects.get(tournament=stage.league.tournament)
    assert template.last_match_number == 1
    # A hand-numbered match above the counter still wins.
    first.number = 9
    first.save()
    assert MatchFactory(stage=stage).number == 10


@pytest.mark.parametrize("missing_template", [False, True])
def test_saving_a_manual_number_preserves_it_after_deletion(stage, missing_template):
    match = MatchFactory(stage=stage)
    if missing_template:
        ScheduleTemplate.objects.filter(tournament=stage.league.tournament).delete()
    match.number = 2
    match.save()
    match.delete()

    assert MatchFactory(stage=stage).number == 3


def test_the_bulk_writer_advances_the_counter_by_the_batch(stage):
    tournament_id = stage.league.tournament_id
    batch = [MatchFactory.build(stage=stage, number=None) for _ in range(3)]
    batch.insert(1, MatchFactory.build(stage=stage, is_bye=True, away_team=None, number=None))
    assign_numbers(batch, tournament_id)
    assert [m.number for m in batch] == [1, None, 2, 3]
    assert ScheduleTemplate.objects.get(tournament_id=tournament_id).last_match_number == 3


def test_the_counter_back_fill_equals_the_highest_number(stage):
    back_fill = import_module("soccer.migrations.0055_match_number").back_fill_counter
    for _i in range(3):
        MatchFactory(stage=stage)
    ScheduleTemplate.objects.filter(tournament=stage.league.tournament).update(last_match_number=0)
    back_fill(django_apps, None)
    assert ScheduleTemplate.objects.get(tournament=stage.league.tournament).last_match_number == 3


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
def test_concurrent_creates_get_distinct_numbers_pg(stage):
    def create():
        try:
            return MatchFactory(stage=stage).number
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        numbers = list(pool.map(lambda _: create(), range(12)))
    assert sorted(numbers) == list(range(1, 13))
