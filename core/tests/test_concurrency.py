"""Conflict tokens refuse a second editor without changing the current row."""

import datetime

import pytest
from django import forms
from django.urls import reverse
from django.utils import timezone

from core.concurrency import FORM_STALE, Stale, TokenFormMixin, check_token, token_for
from core.models import TeamEvent

pytestmark = pytest.mark.django_db


def make_item(tournament):
    now = timezone.now()
    return TeamEvent.objects.create(
        tournament=tournament,
        name="Poster",
        starts_at=now,
        ends_at=now + datetime.timedelta(minutes=20),
        place="Hall",
    )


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
