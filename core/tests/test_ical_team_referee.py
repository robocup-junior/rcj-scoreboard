"""Team and referee calendar feeds and the pages that hand them out (#411)."""

import datetime as dt
from zoneinfo import ZoneInfo

import icalendar
import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.ical import links
from core.ical_models import CalendarExportLink
from core.models import Stage, StageRound, TeamContact
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
    make_event_block,
)
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match, ScheduleTemplate
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    report_match,
)

pytestmark = pytest.mark.django_db

LONDON = ZoneInfo("Europe/London")


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def world(tournament):
    ScheduleTemplate.objects.get_or_create(
        tournament=tournament, defaults={"default_match_duration": dt.timedelta(minutes=20)}
    )
    league = LeagueFactory(tournament=tournament, abbrev="SIR")
    stage = StageFactory(league=league, status=Stage.Status.OPEN)
    start = dt.datetime.combine(tournament.start_date, dt.time(10), tzinfo=LONDON)
    mine = TeamFactory(league=league, name="Mine")
    rival = TeamFactory(league=league, name="Rival")
    other = TeamFactory(league=league, name="Someone Else")
    match = MatchFactory(
        stage=stage,
        scheduled_start=start,
        home_team=mine,
        away_team=rival,
        comment="STAFF NOTE do not share",
    )
    unrelated = MatchFactory(
        stage=stage, scheduled_start=start + dt.timedelta(hours=1), home_team=other, away_team=rival
    )
    return {
        "t": tournament,
        "league": league,
        "stage": stage,
        "start": start,
        "mine": mine,
        "rival": rival,
        "other": other,
        "match": match,
        "unrelated": unrelated,
    }


def feed(link):
    response = Client().get(reverse("core:ical_feed", args=[link.token]))
    return response, list(icalendar.Calendar.from_ical(response.content).walk("VEVENT")) if (
        response.status_code == 200
    ) else []


def contact_client(team, email="mum@example.org"):
    user = UserFactory(email=email)
    TeamContact.objects.create(team=team, email=email, kind="mentor")
    client = Client()
    client.force_login(user)
    return client, user


def team_link(world, team=None):
    return links.get_or_create_link(world["t"], "team", team=team or world["mine"])[0]


# --- the team feed ------------------------------------------------------------------------


def test_team_feed_has_only_that_teams_public_rows(world):
    response, events = feed(team_link(world))
    assert response.status_code == 200
    assert len(events) == 1
    event = events[0]
    assert str(event["SUMMARY"]) == "Soccer vs Rival"
    assert event["DTSTART"].dt == world["start"].astimezone(dt.UTC)
    assert (
        event["DTEND"].dt - event["DTSTART"].dt == dt.timedelta(minutes=20)
        or event["DTEND"].dt > event["DTSTART"].dt
    )
    assert str(event["UID"]).startswith("match-")


def test_team_feed_leaks_no_referees_results_contacts_or_notes(world):
    referee = RefereeFactory(
        tournament=world["t"], person__first_name="Zelda", person__last_name="Refman"
    )
    MatchRefereeFactory(match=world["match"], referee=referee)
    report_match(world["match"], 7, 3)
    TeamContact.objects.create(team=world["mine"], email="secretcontact@example.org", name="Mum")
    response, _ = feed(team_link(world))
    text = response.content.decode()
    for needle in ("Zelda", "Refman", "secretcontact", "STAFF NOTE", "7 : 3", "7:3", "Mum"):
        assert needle not in text, needle
    assert "Soccer vs Rival" in text


def test_team_feed_excludes_cancelled_internal_and_other_teams(world):
    stage = world["stage"]
    MatchFactory(
        stage=stage,
        scheduled_start=world["start"] + dt.timedelta(hours=2),
        home_team=world["mine"],
        away_team=world["rival"],
        status=Match.Status.CANCELLED,
    )
    MatchFactory(
        stage=stage,
        scheduled_start=world["start"] + dt.timedelta(hours=3),
        home_team=world["mine"],
        away_team=world["rival"],
        visibility="internal",
    )
    _, events = feed(team_link(world))
    assert len(events) == 1
    _, other_events = feed(team_link(world, world["other"]))
    assert len(other_events) == 1 and "Someone Else" not in str(other_events[0]["SUMMARY"])


def test_pending_swiss_row_has_no_opponent_and_a_window(world):
    stage = StageFactory(league=world["league"], status=Stage.Status.OPEN, stage_type="swiss")
    from core.models import StageEntry

    StageEntry.objects.create(stage=stage, team=world["mine"], seed=1, status="active")
    round_ = StageRound.objects.create(stage=stage, index=3, paired_at=None)
    MatchFactory(
        stage=stage,
        stage_round=round_,
        scheduled_start=world["start"] + dt.timedelta(hours=4),
        home_team=None,
        away_team=None,
    )
    _, events = feed(team_link(world))
    pending = [e for e in events if "to be decided" in str(e["SUMMARY"])]
    assert len(pending) == 1
    assert "Rival" not in str(pending[0]["SUMMARY"])
    assert str(pending[0]["UID"]).startswith("round-")


def test_team_feed_has_rescue_runs(world):
    stage = StageFactory(
        league=LeagueFactory(tournament=world["t"], league_type="rescue", abbrev="RL"),
        league_app="rescue",
        stage_type="line",
        status=Stage.Status.OPEN,
    )
    team = TeamFactory(league=stage.league, name="Rescuers")
    RescueRunFactory(stage=stage, team=team, start_time=world["start"])
    _, events = feed(team_link(world, team))
    assert [str(e["SUMMARY"]) for e in events] == ["Rescue run"]
    assert events[0]["DTEND"].dt > events[0]["DTSTART"].dt


# --- the referee feed ---------------------------------------------------------------------


def test_referee_feed_has_own_assignments_without_co_referees(world):
    me = RefereeFactory(tournament=world["t"], person__first_name="Me", person__last_name="Myself")
    co = RefereeFactory(
        tournament=world["t"], person__first_name="Colleague", person__last_name="Private"
    )
    RefereeAvailabilityFactory(referee=co)
    MatchRefereeFactory(match=world["match"], referee=me)
    MatchRefereeFactory(match=world["match"], referee=co, role="assistant")
    MatchRefereeFactory(match=world["unrelated"], referee=co)
    link = links.get_or_create_link(world["t"], "referee", referee=me)[0]
    response, events = feed(link)
    assert len(events) == 1
    summary = str(events[0]["SUMMARY"])
    assert summary == "Referee (Main): Mine v Rival (SIR)"
    text = response.content.decode()
    assert "Colleague" not in text and "Private" not in text and "STAFF NOTE" not in text


def test_referee_feed_skips_cancelled_and_internal(world):
    me = RefereeFactory(tournament=world["t"])
    cancelled = MatchFactory(
        stage=world["stage"], scheduled_start=world["start"], status=Match.Status.CANCELLED
    )
    draft = MatchFactory(
        stage=StageFactory(league=world["league"]),
        scheduled_start=world["start"],
        visibility="internal",
    )
    for match in (cancelled, draft):
        MatchRefereeFactory(match=match, referee=me)
    link = links.get_or_create_link(world["t"], "referee", referee=me)[0]
    assert feed(link)[1] == []


# --- who may create, rotate and see ------------------------------------------------------


def test_contact_creates_the_team_link_but_only_a_host_rotates_or_revokes_it(world, host_client):
    client, user = contact_client(world["mine"])
    url = reverse("core:my_team_calendar", args=[world["mine"].pk])
    page = client.get(reverse("core:my_teams")).content.decode()
    assert "Add to your calendar" in page and "Create calendar link" in page
    assert client.post(url, {"action": "create"}).status_code == 302
    link = CalendarExportLink.objects.get(scope="team")
    assert link.created_by == user and link.team == world["mine"]
    page = client.get(reverse("core:my_teams")).content.decode()
    assert (link.token in page and "don&#x27;t post it" in page) or "don't post it" in page
    # D-V3-8: no rotate or revoke control for the contact, and the server says no as well.
    assert "Make a new link" not in page and "Turn off" not in page
    assert "only the organizers can replace it" in page
    old = link.token
    for action in ("rotate", "revoke"):
        assert client.post(url, {"action": action}).status_code == 302
    link.refresh_from_db()
    assert link.token == old and link.revoked_at is None and link.rotated_at is None
    assert Client().get(reverse("core:ical_feed", args=[old])).status_code == 200
    # The host replaces it from the links page, after the in-page warning.
    tournament = world["t"]
    links_page = host_client.get(
        reverse("tournament:ical_links", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "Replace the link; subscribers lose the old one" in links_page
    rotate = reverse("tournament:ical_link_rotate", kwargs={"slug": tournament.slug, "pk": link.pk})
    assert host_client.post(rotate).status_code == 302
    link.refresh_from_db()
    assert (
        link.token != old and Client().get(reverse("core:ical_feed", args=[old])).status_code == 404
    )
    revoke = reverse("tournament:ical_link_revoke", kwargs={"slug": tournament.slug, "pk": link.pk})
    assert host_client.post(revoke).status_code == 302
    link.refresh_from_db()
    assert link.revoked_at is not None
    assert feed(link)[0].status_code == 404


def test_a_second_contact_of_the_team_shares_the_link(world):
    first, _ = contact_client(world["mine"])
    second, _ = contact_client(world["mine"], "dad@example.org")
    url = reverse("core:my_team_calendar", args=[world["mine"].pk])
    first.post(url, {"action": "create"})
    second.post(url, {"action": "create"})
    assert CalendarExportLink.objects.filter(scope="team").count() == 1
    assert (
        CalendarExportLink.objects.get().token
        in second.get(reverse("core:my_teams")).content.decode()
    )


def test_a_team_contact_cannot_touch_another_team(world):
    client, _ = contact_client(world["mine"])
    response = client.post(
        reverse("core:my_team_calendar", args=[world["other"].pk]), {"action": "create"}
    )
    assert response.status_code == 302
    assert not CalendarExportLink.objects.exists()
    foreign = team_link(world, world["other"])
    assert foreign.token not in client.get(reverse("core:my_teams")).content.decode()


def test_signed_out_visitor_is_sent_to_login(world):
    response = Client().post(
        reverse("core:my_team_calendar", args=[world["mine"].pk]), {"action": "create"}
    )
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]


def test_removing_the_contact_revokes_page_access_but_not_the_token(world):
    client, _ = contact_client(world["mine"])
    url = reverse("core:my_team_calendar", args=[world["mine"].pk])
    client.post(url, {"action": "create"})
    TeamContact.objects.all().delete()
    assert client.post(url, {"action": "rotate"}).status_code == 302
    link = CalendarExportLink.objects.get()
    assert link.rotated_at is None  # no longer a contact: nothing changed
    assert link.token not in client.get(reverse("core:my_teams")).content.decode()


def test_archived_tournament_refuses_team_link_changes(world):
    client, _ = contact_client(world["mine"])
    url = reverse("core:my_team_calendar", args=[world["mine"].pk])
    client.post(url, {"action": "create"})
    link = CalendarExportLink.objects.get()
    world["t"].is_archived = True
    world["t"].save()
    assert client.post(url, {"action": "create"}).status_code == 423
    link.refresh_from_db()
    assert link.rotated_at is None
    assert feed(link)[0].status_code == 200  # still served read-only
    page = client.get(reverse("core:my_teams")).content.decode()
    assert "Make a new link" not in page


def test_referee_subscribes_from_my_matches(world):
    user = UserFactory()
    me = RefereeFactory(tournament=world["t"], person__user=user)
    MatchRefereeFactory(match=world["match"], referee=me)
    client = Client()
    client.force_login(user)
    url = reverse("tournament:my_matches", kwargs={"slug": world["t"].slug})
    action = reverse("tournament:my_matches_calendar", kwargs={"slug": world["t"].slug})
    assert "Subscribe" in client.get(url).content.decode()
    assert client.post(action, {"action": "create"}).status_code == 302
    link = CalendarExportLink.objects.get(scope="referee")
    assert link.referee == me
    assert link.token in client.get(url).content.decode()
    client.post(action, {"action": "rotate"})
    link.refresh_from_db()
    assert link.rotated_at is not None


def test_a_non_referee_gets_404_and_other_people_never_see_the_link(world, client_for):
    action = reverse("tournament:my_matches_calendar", kwargs={"slug": world["t"].slug})
    assert client_for("host").post(action, {"action": "create"}).status_code == 404
    me = RefereeFactory(tournament=world["t"], person__user=UserFactory())
    link = links.get_or_create_link(world["t"], "referee", referee=me)[0]
    host_page = client_for("host").get(
        reverse("tournament:ical_links", kwargs={"slug": world["t"].slug})
    )
    assert link.token not in host_page.content.decode()


def test_host_sees_team_links_for_printing_committee_does_not(world, client_for):
    link = team_link(world)
    page_url = reverse("tournament:ical_links", kwargs={"slug": world["t"].slug})
    host = client_for("host").get(page_url).content.decode()
    assert "Team links" in host and link.token in host
    committee = client_for("soccer.committee").get(page_url).content.decode()
    assert link.token not in committee and "Team links" not in committee


# --- tokens stay out of mail and the log -------------------------------------------------


def test_no_mail_is_sent_and_the_log_has_no_tokens(world):
    client, _ = contact_client(world["mine"])
    url = reverse("core:my_team_calendar", args=[world["mine"].pk])
    client.post(url, {"action": "create"})
    client.post(url, {"action": "rotate"})
    token = CalendarExportLink.objects.get().token
    assert mail.outbox == []
    text = " ".join(f"{e.changes} {e.object_repr}" for e in LogEntry.objects.all())
    assert token not in text


# --- event blocks in a team feed ---------------------------------------------------------------


def _block(world, name, kind, league=None, **extra):
    t = world["t"]
    return make_event_block(
        tournament=t,
        name=name,
        date=t.start_date,
        starts_at=dt.time(12),
        ends_at=dt.time(13),
        kind=kind,
        league=league,
        grid_after="restart" if kind == "blocked" else "",
        **extra,
    )


def test_team_feed_shows_lunch_and_blocked_periods_for_its_league_only(world):
    other_league = LeagueFactory(tournament=world["t"], abbrev="OTH")
    _block(world, "Lunch", "lunch")
    _block(world, "Ceremony", "blocked", league=world["league"])
    _block(world, "Other league ceremony", "blocked", league=other_league)
    response, events = feed(team_link(world))
    assert response.status_code == 200
    names = {str(e["SUMMARY"]) for e in events}
    assert {"Lunch", "Ceremony"} <= names
    assert "Other league ceremony" not in names


def test_v3_9_draft_lunch_and_blocked_events_never_reach_a_team_feed(world):
    _block(world, "VIP visit", "blocked", public=False)
    _block(world, "Staff lunch", "lunch", public=False)
    _block(world, "Ceremony", "blocked")
    teams_only = _block(world, "Briefing break", "blocked")
    teams_only.published_at = timezone.now()
    teams_only.save(update_fields=["published_at"])
    _, events = feed(team_link(world))
    names = {str(e["SUMMARY"]) for e in events}
    assert {"Ceremony", "Briefing break"} <= names
    assert names.isdisjoint({"VIP visit", "Staff lunch"})


def test_team_feed_hides_non_public_info_blocks_and_referee_feed_has_no_blocks(world):
    _block(world, "Staff note", "info", public=False)
    _block(world, "Lunch", "lunch")
    _, events = feed(team_link(world))
    assert "Staff note" not in {str(e["SUMMARY"]) for e in events}
    referee = RefereeFactory(tournament=world["t"])
    link = links.get_or_create_link(world["t"], "referee", referee=referee)[0]
    _, ref_events = feed(link)
    assert "Lunch" not in {str(e["SUMMARY"]) for e in ref_events}


def test_team_feed_shows_info_blocks_only_when_public(world):
    _block(world, "Open day", "info", public=True)
    _block(world, "Staff briefing", "info", public=False)
    _block(world, "Soft thing", "soft", public=True)
    _, events = feed(team_link(world))
    names = {str(e["SUMMARY"]) for e in events}
    assert "Open day" in names
    assert "Staff briefing" not in names
    assert "Soft thing" not in names


# --- scoped events in the team feed (the merged calendar events) -------------------------


def test_team_feed_follows_the_scope_and_keeps_the_old_block_uid(world):
    _team_event(world, "Opening briefing", True)  # the whole competition
    _team_event(world, "Soccer talk", True, disciplines="soccer")
    _team_event(world, "Rescue talk", True, disciplines="rescue")
    _team_event(world, "Draft talk", False, disciplines="soccer")
    _team_event(
        world,
        "Lunch",
        True,
        kind="lunch",
        external_ref={"event_block_id": 77},
    )
    _team_event(world, "Soft thing", True, kind="soft")
    _, events = feed(team_link(world))
    by_name = {str(e["SUMMARY"]): e for e in events}
    assert {"Opening briefing", "Soccer talk", "Lunch"} <= set(by_name)
    assert not {"Rescue talk", "Draft talk", "Soft thing"} & set(by_name)
    assert "block-77@" in str(by_name["Lunch"]["UID"])  # a migrated block keeps its UID


# --- team events in personal feeds (U011) ---------------------------------------------------


def _team_event(world, name, published=True, *, teams=(), leagues=(), referees=(), **extra):
    from core.locations import room
    from core.models import TeamEvent

    start = dt.datetime.combine(world["t"].start_date, dt.time(15), tzinfo=LONDON)
    event = TeamEvent.objects.create(
        tournament=world["t"],
        name=name,
        starts_at=extra.pop("starts_at", start),
        ends_at=extra.pop("ends_at", start + dt.timedelta(minutes=25)),
        published_at=timezone.now() if published else None,
        public=extra.pop("public", False),
        staff=extra.pop("staff", ""),
        **extra,
    )
    event.fields.set([room(world["t"], "Room B")])
    event.teams.set(teams)
    event.leagues.set(leagues)
    event.staff_referees.set(referees)
    return event


def test_team_feed_has_its_team_visible_and_public_events_with_a_real_end(world):
    mine = _team_event(world, "Interview", True, teams=[world["mine"]], staff="Jury 2 SECRET")
    _team_event(world, "Awards", True, public=True, leagues=[world["league"]])
    _, events = feed(team_link(world))
    by_name = {str(e["SUMMARY"]): e for e in events}
    assert {"Interview", "Awards"} <= set(by_name)
    interview = by_name["Interview"]
    assert interview["DTEND"].dt - interview["DTSTART"].dt == dt.timedelta(minutes=25)
    assert str(interview["LOCATION"]) == "Room B"
    assert f"teamevent-{mine.pk}@" in str(interview["UID"])
    assert "SECRET" not in str(interview.to_ical())
    # The UID is stable across fetches.
    cache.clear()
    _, again = feed(team_link(world))
    assert {str(e["UID"]) for e in again} == {str(e["UID"]) for e in events}


def test_team_feed_leaves_out_draft_cancelled_and_other_teams_events(world):
    _team_event(world, "Draft", False, teams=[world["mine"]])
    _team_event(world, "Called off", True, teams=[world["mine"]], status="cancelled")
    _team_event(world, "Theirs", True, teams=[world["other"]])
    other_league = LeagueFactory(tournament=world["t"], abbrev="OTH")
    _team_event(world, "Other league", "published", leagues=[other_league])
    names = {str(e["SUMMARY"]) for _, evs in [feed(team_link(world))] for e in evs}
    assert names.isdisjoint({"Draft", "Called off", "Theirs", "Other league"})
    assert len(names) == 1  # only the match


def test_referee_feed_has_the_events_they_staff(world):
    me = RefereeFactory(tournament=world["t"])
    mine = _team_event(world, "Jury", True, teams=[world["mine"]], referees=[me])
    _team_event(world, "Not mine", True, teams=[world["mine"]])
    _team_event(world, "Draft jury", False, referees=[me])
    _team_event(world, "Cancelled jury", True, referees=[me], status="cancelled")
    link = links.get_or_create_link(world["t"], "referee", referee=me)[0]
    _, events = feed(link)
    assert [str(e["SUMMARY"]) for e in events] == ["Jury"]
    assert f"teamevent-{mine.pk}@" in str(events[0]["UID"])


def test_a_personal_link_asks_before_it_is_replaced_or_turned_off(world):
    user = UserFactory()
    me = RefereeFactory(tournament=world["t"], person__user=user)
    MatchRefereeFactory(match=world["match"], referee=me)
    client = Client()
    client.force_login(user)
    url = reverse("tournament:my_matches", kwargs={"slug": world["t"].slug})
    action = reverse("tournament:my_matches_calendar", kwargs={"slug": world["t"].slug})
    client.post(action, {"action": "create"})
    html = client.get(url).content.decode()
    assert html.count("<strong>Replaces:</strong>") == 2
    assert "your calendar link (the one above). It stops working at once" in html
    assert "a new link, shown here once it is made" in html
    assert "nothing: there is no link until someone creates one again" in html
