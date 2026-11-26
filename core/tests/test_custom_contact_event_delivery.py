"""Custom contact selections survive calendar writes and notification providers."""

import datetime as dt
import json

import pytest
from django.urls import reverse

from core import audience
from core.fields.locations import room
from core.models import NotificationSettings, OutboundEmail, ReminderRule, TeamEvent
from core.notifications import outbox
from core.notifications.optin import record_optin
from core.notifications.planner import plan_tournament
from core.team_events.notify import affected_recipients, team_event_items
from core.team_events.service import publish_events
from core.teams import contact_kinds
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    "selected", [("member", "mentor"), ("coach",), ("member", "mentor", "coach")]
)
def test_private_provider_and_real_planner_match_selected_contact_count(selected, settings):
    tournament = TournamentFactory(timezone="UTC", start_date=at(0).date(), end_date=at(0).date())
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    ReminderRule.objects.update_or_create(
        tournament=tournament,
        category="",
        discipline="",
        league=None,
        team=None,
        item_key="",
        defaults={"reminders": [{"before": 30}]},
    )
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    team = TeamFactory(league=league)
    contact_kinds.add_kind(tournament, "Coach")
    for kind in ("member", "mentor", "coach"):
        email = f"{kind}@example.test"
        team.contacts.create(kind=kind, name=kind.title(), email=email)
        record_optin(tournament, email, source="host")
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Private interview",
        kind="interview",
        starts_at=at(14),
        ends_at=at(14, 15),
        public=False,
        audience=audience.from_values(
            ["s:teams:soccer", *(f"c:soccer:{kind}" for kind in selected)], tournament
        ),
    )
    event.fields.set([room(tournament, "Private room")])
    event.teams.set([team])
    publish_events(tournament, [event])
    assert affected_recipients(tournament, [event])["addresses"] == len(selected)
    assert team_event_items(tournament)  # actual registered provider supplies the planner
    plan_tournament(tournament, at(8))
    plan_tournament(tournament, at(13, 30))
    sent_to = set(OutboundEmail.objects.filter(kind="reminder").values_list("to_email", flat=True))
    assert sent_to == {f"{kind}@example.test" for kind in selected}
    if selected == ("member", "mentor"):
        # A queued selected contact must still hold the selected kind when drained.
        member = team.contacts.get(kind="member")
        member.kind = "coach"
        member.save(update_fields=["kind"])
        settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"
        settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        settings.MAIL_TEST_MODE = True
        outbox.drain(at(13, 31))
        assert set(
            OutboundEmail.objects.filter(kind="reminder", sent_at__isnull=False).values_list(
                "to_email", flat=True
            )
        ) == {"mentor@example.test"}
        assert (
            OutboundEmail.objects.get(kind="reminder", to_email="member@example.test").status
            == "dropped"
        )


@pytest.mark.parametrize("coach_only", [True, False])
def test_per_team_add_events_form_keeps_custom_coach_audience(
    host_client, tournament, league, coach_only
):
    contact_kinds.add_kind(tournament, "Coach")
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    teams = [TeamFactory(league=league, name=f"Coach team {n}") for n in range(2)]
    for n, team in enumerate(teams):
        email = f"coach{n}@example.test"
        team.contacts.create(kind="coach", name="Coach", email=email)
        team.contacts.create(kind="member", name="Member", email=f"member{n}@example.test")
        record_optin(tournament, email, source="host")
    day = tournament.start_date.isoformat()
    items = [
        {
            "start": f"{day}T10:{n * 15:02d}",
            "end": f"{day}T10:{n * 15 + 10:02d}",
            "tables": [],
            "team": team.pk,
        }
        for n, team in enumerate(teams)
    ]
    response = host_client.post(
        reverse("tournament:team_event_create", kwargs={"slug": tournament.slug}),
        {
            "name": "Coaches only",
            "categories": ["interview"],
            "when": "per_team",
            "slot_teams": [team.pk for team in teams],
            "length": 10,
            "new_room": "Interview room",
            "audience": ["s:teams:soccer", *(["c:soccer:coach"] if coach_only else [])],
            "items_json": json.dumps(items),
        },
    )
    assert response.status_code == 302
    events = list(TeamEvent.objects.order_by("starts_at"))
    assert len(events) == 2
    for event, team in zip(events, teams, strict=True):
        [section] = event.audience["sections"]
        assert section["teams"] == [team.pk]
        if coach_only:
            assert section["contacts"] == ["coach"]
        reached = audience.resolve(tournament, event.audience)
        assert reached.contacts["coach"] == {(team.pk, f"coach{teams.index(team)}@example.test")}
        assert bool(reached.contacts["member"]) is not coach_only
    publish_events(tournament, events)
    assert affected_recipients(tournament, events)["addresses"] == 2
