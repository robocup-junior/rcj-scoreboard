"""Outages of live scores: what is recorded when an update comes, and the Live section."""

import datetime as dt
import json

import pytest
from django.core.cache import cache
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from core.models import UserPreference
from core.tests.factories import FieldFactory
from soccer.models import LiveOutage, LiveState
from soccer.services import live_outages
from soccer.services.live_dropouts import dropped_out
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.live_controller import body, mint, send
from soccer.tests.live_page import live
from soccer.tests.referee_api_helpers import mint_scorer_token
from soccer.tests.simulated_phone import SimulatedPhone

pytestmark = pytest.mark.django_db
SECOND = dt.timedelta(seconds=1)


@pytest.fixture
def match(stage, tournament):
    field = FieldFactory(tournament=tournament, name="Field 2")
    return MatchFactory(stage=stage, field=field, duration=dt.timedelta(minutes=25))


@pytest.fixture
def post(client, match):
    """Posts a phone's batch."""
    cache.clear()  # the limit per link
    secret = mint_scorer_token(match)[1]

    def post(batch):
        response = client.post(
            reverse("soccer_api:match_events"),
            data=json.dumps(batch),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {secret}",
        )
        assert response.status_code == 200, response.content

    return post


def _silent(match, seconds, **over):
    """The last update came so long ago."""
    then = timezone.now() - seconds * SECOND
    LiveState.objects.filter(match=match).update(last_seen=then, sent_at=then, **over)


def _page(client, tournament, name="outages", **query):
    return client.get(reverse(f"soccer:live_{name}", args=[tournament.slug]), query)


def test_a_phone_that_comes_back_leaves_its_outage(post, match):
    phone = SimulatedPhone(match.code)
    post(phone.batch(phone.start()))
    post(phone.batch())
    assert not LiveOutage.objects.exists()  # updates every few seconds are normal
    _silent(match, 40)
    post(phone.batch())
    row = LiveOutage.objects.get()
    assert (row.match, row.field, row.key, row.next_key) == (match, match.field, *[phone.key] * 2)
    assert 40 <= row.length.total_seconds() < 45
    assert row.ending == "The same phone came back"
    post(phone.batch())
    assert LiveOutage.objects.count() == 1


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("over", "silent", "recorded"),
    [
        ({}, 4, None),
        ({}, 6, 6),  # too short for the list, but shown when the match is enlarged
        ({"game_stage": "full_time"}, 60, None),
        # Locked in the break: only what comes after its end counts.
        ({"game_stage": "half_time", "remaining_ms": 300_000}, 200, None),
        ({"game_stage": "half_time", "remaining_ms": 300_000}, 320, 20),
        ({}, 13 * 3600, 12 * 3600),  # nobody waited for it any more
    ],
)
def test_which_silence_of_a_phone_is_recorded(post, match, over, silent, recorded):
    phone = SimulatedPhone(match.code)
    post(phone.batch(phone.start()))
    _silent(match, silent, as_of=timezone.now() - silent * SECOND, **over)
    post(phone.batch())
    lengths = [round(row.length.total_seconds()) for row in LiveOutage.objects.all()]
    assert lengths == ([] if recorded is None else [pytest.approx(recorded, abs=2)])


def test_a_batch_that_a_newer_heartbeat_overtook_ends_no_silence(post, match):
    phone = SimulatedPhone(match.code)
    post(phone.batch(phone.start()))
    _silent(match, 8)
    post(phone.batch(phone.goal(), late=10 * SECOND))  # sent before that heartbeat
    assert not LiveOutage.objects.exists()
    post(phone.batch())
    assert LiveOutage.objects.count() == 1


def test_another_phone_ends_it_too_but_a_new_start_long_after_does_not(post, match):
    old, new = SimulatedPhone(match.code), SimulatedPhone(match.code)
    post(old.batch(old.start()))
    _silent(match, 90)
    post(new.batch(new.start()))
    row = LiveOutage.objects.get()
    assert (row.key, row.next_key) == (old.key, new.key)
    assert row.ending == "Another phone took over"

    # Somebody tried the match out in the morning; now it is played.
    _silent(match, 3 * 3600)
    new.new_run()
    post(new.batch(new.start()))
    assert LiveOutage.objects.count() == 1


def test_a_controller_sends_less_often_and_a_phone_may_take_over(
    client, post, match, tournament, host
):
    _token, secret = mint(tournament, host)
    clock = {"clock": {"elapsed_s": 60, "remaining_s": 540}}
    assert send(client, secret, body(match, 1, **clock)).status_code == 202
    for seq, silent in ((2, 12), (3, 20), (4, 50)):
        _silent(match, silent)
        send(client, secret, body(match, seq, **clock))
    lengths = sorted(round(row.length.total_seconds()) for row in LiveOutage.objects.all())
    assert lengths == [pytest.approx(20, abs=2), pytest.approx(50, abs=2)]
    _silent(match, 40)
    phone = SimulatedPhone(match.code)
    post(phone.batch(phone.start()))
    assert LiveOutage.objects.latest("pk").ending == "A phone took over"
    listed = live_outages.outages(tournament, timezone.now())
    assert sorted(round(row.length.total_seconds()) for row in listed) == [
        pytest.approx(40, abs=2),
        pytest.approx(50, abs=2),
    ]


def test_an_outage_that_no_update_ends_lasts_until_the_result(match, tournament):
    live(match, silent=100 * SECOND)
    (row,) = live_outages.outages(tournament, timezone.now())
    assert row.still and row.length.total_seconds() == pytest.approx(100, abs=5)
    report_match(match, 2, 1)
    match.reported_at = timezone.now() - 40 * SECOND
    match.save()
    (row,) = live_outages.outages(tournament, timezone.now())
    assert not row.still and row.length.total_seconds() == pytest.approx(60, abs=5)
    assert row.ending.startswith("A result was entered")
    assert not LiveOutage.objects.exists()


def _record(match, silent, ago, *, key="k", source="phone"):
    began = timezone.now() - ago * SECOND
    return LiveOutage.objects.create(
        match=match,
        field=match.field,
        source=source,
        key=key,
        next_key=key,
        began_at=began,
        ended_at=began + silent * SECOND,
    )


def test_short_gaps_show_only_when_the_match_is_enlarged(
    client_for, tournament, match, played_live
):
    _record(match, 7, 300)
    _record(match, 80, 200)
    client = client_for("soccer.committee")
    page = _page(client, tournament)
    assert [row.kind for row in page.context["rows"]] == ["todo"]
    assert page.context["enlarged"] is None
    (lane,) = page.context["line"]["lanes"]
    assert len(lane["marks"]) == 1
    big = client.get(page.request["PATH_INFO"] + lane["matches"][0]["url"])
    assert [gap.kind for gap in big.context["enlarged"]["gaps"]] == ["gap", "todo"]
    assert len(big.context["rows"]) == 1


@pytest.fixture
def played_live(post, match):
    """A match that a phone reported from ten minutes ago until now."""
    phone = SimulatedPhone(match.code)
    post(phone.batch(phone.start()))
    began = timezone.now() - 600 * SECOND
    match.live_events.update(at=began, lag=dt.timedelta(), received_at=began)
    LiveState.objects.update(began_at=began)
    return phone


def test_the_filters_are_saved_but_the_day_is_not(client_for, tournament, match, played_live):
    _record(match, 20, 300, key=played_live.key)
    client = client_for("host")
    today = _page(client, tournament).context["days"][-1]["date"]
    assert not _page(client, tournament, day=today, least="60").context["rows"]
    again = _page(client, tournament)
    assert again.context["state"].restored and again.context["count_label"] == "0 of 1 outage"
    assert UserPreference.objects.get(key="live_outages").value == {"least": "60"}


def test_reliability_counts_the_playing_time_without_breaks(tournament, match, played_live):
    _record(match, 60, 300, key=played_live.key)
    now = timezone.now()
    matches = live_outages.played(tournament, now)
    fields, senders = live_outages.reliability(matches, live_outages.outages(tournament, now))
    share = fields[match.field]
    assert share.played.total_seconds() == pytest.approx(600, abs=3)
    assert share.percent == pytest.approx(90, abs=0.5) == senders[played_live.key].percent

    # Five of the ten minutes were the break, with the outage in it.
    event = match.live_events.get()
    for ago, stage in ((400, "half_time"), (100, "second_half")):
        event.pk, event.event_id = None, f"00000000-0000-4000-8000-000000000{ago}"
        event.type, event.game_stage = "stage_change", stage
        event.at = event.received_at = now - ago * SECOND
        event.save()
    parts = live_outages.played(tournament, now)[match]
    assert [round((end - start).total_seconds()) for start, end, _ in parts] == [200, 100]
    fields, _ = live_outages.reliability({match: parts}, live_outages.outages(tournament, now))
    assert fields[match.field].percent == 100


@pytest.mark.parametrize("event", [True, False])
def test_a_silence_belongs_to_whoever_should_have_sent(tournament, match, played_live, event):
    """Another sender takes over after 300 of 600 seconds, the last 60 of them silent. Not every
    controller that does so sends an event."""
    now, new = timezone.now(), "00000000-0000-4000-8000-0000000000aa"
    if event:
        row = match.live_events.get()
        row.pk, row.event_id, row.key, row.run, row.type = None, new, "new", new, "takeover"
        row.at = row.received_at = now - 300 * SECOND
        row.save()
    LiveState.objects.update(key="new", run=new, began_at=now - 300 * SECOND)
    _record(match, 60, 360, key=played_live.key)
    _, senders = live_outages.reliability(
        live_outages.played(tournament, now), live_outages.outages(tournament, now)
    )
    assert senders[played_live.key].percent == pytest.approx(80, abs=1)
    assert senders["new"].percent == pytest.approx(100, abs=0.5)
    assert senders["new"].outages == 0


@pytest.mark.parametrize("until_the_break", [False, True])
def test_a_try_out_hours_before_is_no_play(tournament, match, played_live, until_the_break):
    now, row = timezone.now(), match.live_events.get()
    if until_the_break:
        row.pk, row.event_id = None, "00000000-0000-4000-8000-0000000000bb"
        row.type, row.game_stage = "stage_change", "half_time"
        row.at = row.received_at = now
        row.save()
    match.live_events.update(at=F("at") - dt.timedelta(hours=3), lag=dt.timedelta())
    new = "00000000-0000-4000-8000-0000000000aa"
    row.pk, row.event_id, row.run, row.type, row.game_stage = (
        None,
        new,
        new,
        "clock_start",
        ("first_half"),
    )
    row.at = row.received_at = now - 300 * SECOND
    row.save()
    LiveState.objects.update(run=new, began_at=row.at)
    ((start, end, _key),) = live_outages.played(tournament, now)[match]
    assert (end - start).total_seconds() == pytest.approx(300, abs=3)


def test_the_time_after_a_reopening_counts(tournament, match, played_live):
    now = timezone.now()
    match.reported_at = now - 400 * SECOND
    match.save()
    ((start, end, _key),) = live_outages.played(tournament, now)[match]
    assert (end - start).total_seconds() == pytest.approx(600, abs=3)
    report_match(match, 1, 0)
    match.refresh_from_db()
    match.reported_at = now - 400 * SECOND
    match.save()
    ((start, end, _key),) = live_outages.played(tournament, now)[match]
    assert (end - start).total_seconds() == pytest.approx(200, abs=3)


def test_a_phone_that_dies_early_is_not_the_better_one(tournament, match, played_live):
    """The match went on for its planned 25 minutes, 20 of them without an update."""
    LiveState.objects.update(last_seen=timezone.now() - 300 * SECOND)
    later = timezone.now() + dt.timedelta(minutes=30)
    fields, _ = live_outages.reliability(
        live_outages.played(tournament, later), live_outages.outages(tournament, later)
    )
    assert fields[match.field].percent == pytest.approx(20, abs=1)


def test_outages_at_the_same_moment_on_three_fields_are_named(
    host_client, tournament, stage, match
):
    for n, ago in ((3, 302), (4, 304)):
        field = FieldFactory(tournament=tournament, name=f"Field {n}")
        _record(MatchFactory(stage=stage, field=field), 20, ago)
    _record(match, 20, 900)
    assert _page(host_client, tournament).context["together"] == []
    _record(match, 20, 300)
    ((_began, count),) = _page(host_client, tournament).context["together"]
    assert count == 3


def test_now_shows_the_running_matches_and_their_senders(client_for, tournament, stage, match):
    live(match, silent=90 * SECOND)
    live(MatchFactory(stage=stage), game_stage="full_time")
    part = _page(client_for("soccer.committee"), tournament, "now", part="now")
    text = part.content.decode()
    assert "<html" not in text and text.count("<tr>") == 2
    assert "2\N{EN DASH}1" in text and "1 min 30 s ago · to-do" in text and "Phone " in text


def test_hosts_choose_when_the_to_do_appears(client_for, tournament, match):
    live(match, silent=90 * SECOND)
    _record(match, 90, 600)
    host, url = client_for("host"), reverse("soccer:live_settings", args=[tournament.slug])
    old = host.get(url).context["form"]
    posted = {name: old[name].value() for name in old.fields}
    posted |= {"n_live_dropout": "2", "u_live_dropout": "minutes"}
    assert host.post(url, posted).status_code == 302
    assert not dropped_out(tournament, timezone.now())
    assert [r.todo for r in _page(host, tournament).context["rows"]] == [False, False]
    live(match, silent=130 * SECOND)
    assert len(dropped_out(tournament, timezone.now())) == 1

    assert host.post(url, posted).status_code == 409  # a page from before that save
    seen = client_for("soccer.committee").get(url)
    assert not seen.context["may_change"] and b"<fieldset disabled>" in seen.content
    assert client_for("soccer.committee").post(url, posted).status_code == 403
