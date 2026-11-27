"""Conflict tokens refuse a second editor without changing the current row."""

import datetime

import pytest
from django import forms
from django.urls import reverse
from django.utils import timezone

from core.concurrency import FORM_STALE, Stale, TokenFormMixin, check_token, token_for
from core.fields.locations import room
from core.models import TeamEvent

pytestmark = pytest.mark.django_db


def make_item(tournament):
    now = timezone.now()
    item = TeamEvent.objects.create(
        tournament=tournament,
        name="Poster",
        starts_at=now,
        ends_at=now + datetime.timedelta(minutes=20),
    )
    item.fields.set([room(tournament, "Hall")])
    return item


def test_timestamp_token_and_missing_token(tournament):
    item = make_item(tournament)
    seen = token_for(item)
    check_token(item, seen)
    item.name = "Other editor"
    item.save()
    for token in (seen, None):
        with pytest.raises(Stale, match="Nothing was saved"):
            check_token(item, token)


def test_match_version_token(stage):
    from soccer.tests.factories import MatchFactory

    match = MatchFactory(stage=stage)
    check_token(match, match.version)
    with pytest.raises(Stale):
        check_token(match, match.version - 1)


def test_form_uses_fresh_database_row(tournament):
    class ItemForm(TokenFormMixin, forms.ModelForm):
        class Meta:
            model = TeamEvent
            fields = ["name"]

    item = make_item(tournament)
    seen = ItemForm(instance=item).initial["token"]
    form = ItemForm({"name": "My draft", "token": seen}, instance=item)
    other = TeamEvent.objects.get(pk=item.pk)
    other.name = "Their edit"
    other.save()
    assert not form.is_valid()
    assert FORM_STALE in str(form.non_field_errors())
    item.refresh_from_db()
    assert item.name == "Their edit"


def test_stale_event_move_returns_current_state_and_preserves_database(host_client, tournament):
    import json

    item = make_item(tournament)
    seen = token_for(item)
    item.name = "New name"
    item.save()
    before = item.starts_at
    response = host_client.post(
        reverse("tournament:calendar_event_move", kwargs={"slug": tournament.slug}),
        json.dumps({"event": item.pk, "token": seen, "start": "2027-04-09T10:00"}),
        content_type="application/json",
    )
    assert response.status_code == 409
    body = response.json()
    assert body["stale"] and "state" in body and "Nothing was saved" in body["message"]
    item.refresh_from_db()
    assert item.starts_at == before


def test_the_stale_sentence_says_just_now_and_one_minute_and_names_every_item(tournament):
    """RA-S8: no "0 minutes ago" / "1 minutes ago"; a list names all refused items."""
    from auditlog.models import LogEntry

    first, second = make_item(tournament), make_item(tournament)
    first.name = "First"
    first.save()
    second.name = "Second"
    second.save()
    assert "changed by" in str(Stale(first)) and "just now" in str(Stale(first))
    assert "0 minutes" not in str(Stale(first))
    LogEntry.objects.filter(object_pk=str(first.pk)).update(
        timestamp=timezone.now() - datetime.timedelta(minutes=1, seconds=5)
    )
    assert "1 minute ago" in str(Stale(first)) and "1 minutes" not in str(Stale(first))
    LogEntry.objects.filter(object_pk=str(first.pk)).update(
        timestamp=timezone.now() - datetime.timedelta(minutes=7, seconds=5)
    )
    assert "7 minutes ago" in str(Stale(first))
    both = str(Stale(first, second))
    assert "First" in both and "Second" in both and both.count("Nothing was saved.") == 1


def test_a_list_command_names_every_stale_item_and_writes_nothing(host_client, tournament):
    import json

    from tests.calendar_tokens import with_tokens

    one, two = make_item(tournament), make_item(tournament)
    url = reverse("tournament:calendar_publish", kwargs={"slug": tournament.slug})
    sent = with_tokens(
        {"verb": "publish", "items": [{"kind": "event", "id": e.pk} for e in (one, two)]},
        host_client,
        url,
    )
    for item in (one, two):
        item.staff = "Elsewhere"
        item.save()
    r = host_client.post(url, json.dumps(sent), content_type="application/json")
    assert r.status_code == 409
    message = r.json()["message"]
    assert message.count("Poster") == 2 and message.count("Nothing was saved.") == 1
