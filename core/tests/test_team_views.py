"""Team roster (per-league and tournament-wide) and CRUD views."""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import Team
from core.tests.factories import (
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

BLANK = {
    "contacts-TOTAL_FORMS": "0",
    "contacts-INITIAL_FORMS": "0",
    "start_number": "",
    "seed": "",
    "mentor_name": "",
    "mentor_email": "",
    "members": "",
}


def _url(name, league, **kwargs):
    return reverse(
        f"tournament:{name}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, **kwargs},
    )


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Goner", mentor_name="Parent Name")


NO_SCHEDULE_BUTTON = "Public team schedule"


def test_create_integrity_race_becomes_form_error(host_client, league, monkeypatch):
    from django.db import IntegrityError

    def racing_save(self, *args, **kwargs):
        raise IntegrityError("simulated race")

    monkeypatch.setattr(Team, "save", racing_save)
    response = host_client.post(_url("team_create", league), {"name": "X", **BLANK})
    assert response.status_code == 400
    assert "name or start_number" in str(response.context["form"].non_field_errors())


def test_creating_a_team_says_which_team_was_created(host_client, league):
    response = host_client.post(_url("team_create", league), {"name": "Daegu Dynamos", **BLANK})
    assert response.status_code == 302
    assert [str(m) for m in get_messages(response.wsgi_request)] == [
        "Created the team Daegu Dynamos."
    ]


def test_stale_team_edits_are_blocked_and_keep_the_draft(host_client, host, league, team):
    from auditlog.context import set_actor

    url = _url("team_edit", league, pk=team.pk)
    missing = host_client.post(url, {**BLANK, "name": "Missing token"})
    assert missing.status_code == 409
    team.refresh_from_db()
    assert team.name == "Goner"

    contact = team.contacts.create(name="Mentor", kind="mentor", email="mentor@example.test")
    opened = host_client.get(url).context["form"]["token"].value()
    assert contact.email not in opened
    # A contact edit by someone else blocks the whole team save.
    contact.name = "Edited mentor"
    with set_actor(host):
        contact.save()
    response = host_client.post(
        url,
        {
            **BLANK,
            "name": "Draft",
            "token": opened,
            "contacts-TOTAL_FORMS": 1,
            "contacts-INITIAL_FORMS": 1,
            "contacts-0-id": contact.pk,
            "contacts-0-kind": contact.kind,
            "contacts-0-email": contact.email,
            "contacts-0-name": "My mentor",
        },
    )
    assert response.status_code == 409
    assert response.context["contact_formset"][0]["name"].value() == "My mentor"
    editor = host.get_full_name() or str(host)
    assert editor in " ".join(response.context["form"].non_field_errors())
    team.refresh_from_db()
    contact.refresh_from_db()
    assert (team.name, contact.name) == ("Goner", "Edited mentor")

    # A team edit by someone else: a failed save keeps the first token and the draft.
    with set_actor(host):
        team.name = "Other editor"
        team.save()
    invalid = host_client.post(url, {**BLANK, "name": "", "token": opened})
    form = invalid.context["form"]
    assert form.has_error("name")
    assert form["token"].value() == opened
    retry = host_client.post(url, {**BLANK, "name": "My draft", "token": form["token"].value()})
    assert retry.status_code == 409
    draft = retry.context["form"]
    assert draft["name"].value() == "My draft"
    assert draft["token"].value() == opened
    assert editor in " ".join(draft.non_field_errors())
    team.refresh_from_db()
    assert team.name == "Other editor"


def test_team_delete_confirms_blocks_on_stage_use_then_deletes(host_client, league, team):
    url = _url("team_delete", league, pk=team.pk)
    assert host_client.delete(url).status_code == 405
    # A stage entry and/or a match blocks the delete and the message names each blocker.
    stage = StageFactory(league=league)
    cases = [  # entered, home, away, named, not named
        (False, True, False, ["plays in one or more matches"], ["entered in one or more stages"]),
        (True, False, True, ["entered in one or more stages", "plays in one or more matches"], []),
    ]
    for entered, home, away, present, absent in cases:
        blocked = TeamFactory(league=league)
        if entered:
            StageEntryFactory(stage=stage, team=blocked)
        if home:
            MatchFactory(stage=stage, home_team=blocked)
        if away:
            MatchFactory(stage=stage, away_team=blocked)
        response = host_client.post(_url("team_delete", league, pk=blocked.pk))
        assert response.status_code == 200
        assert Team.objects.filter(pk=blocked.pk).exists()
        error = response.context["delete_error"]
        assert "cannot be deleted" in response.content.decode()
        assert all(text in error for text in present), error
        assert not any(text in error for text in absent), error
    response = host_client.post(url)
    assert response.status_code == 302
    assert response.url == _url("team_list", league)
    assert not Team.objects.filter(pk=team.pk).exists()
