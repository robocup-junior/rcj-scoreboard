"""Conflict tokens refuse a second editor without changing the current row."""

import datetime

import pytest
from django import forms
from django.utils import timezone

from core.concurrency import FORM_STALE, Stale, TokenFormMixin, check_token, token_for
from core.fields.locations import room
from core.models import TeamEvent
from tests.helpers import change, post_json, url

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


@pytest.mark.sweep
def test_timestamp_token_and_missing_token(tournament):
    item = make_item(tournament)
    seen = token_for(item)
    check_token(item, seen)
    change(item, name="Other editor")
    for token in (seen, None):
        with pytest.raises(Stale, match="Nothing was saved"):
            check_token(item, token)


@pytest.mark.sweep
def test_match_version_token(stage):
    from soccer.tests.factories import MatchFactory

    match = MatchFactory(stage=stage)
    check_token(match, match.version)
    with pytest.raises(Stale):
        check_token(match, match.version - 1)


@pytest.mark.sweep
def test_form_uses_fresh_database_row(tournament):
    class ItemForm(TokenFormMixin, forms.ModelForm):
        class Meta:
            model = TeamEvent
            fields = ["name"]

    item = make_item(tournament)
    seen = ItemForm(instance=item)["token"].value()
    form = ItemForm({"name": "My draft", "token": seen}, instance=item)
    other = TeamEvent.objects.get(pk=item.pk)
    change(other, name="Their edit")
    assert not form.is_valid()
    assert FORM_STALE in str(form.non_field_errors())
    item.refresh_from_db()
    assert item.name == "Their edit"


@pytest.mark.sweep
def test_a_stale_calendar_command_refuses_and_changes_nothing(host_client, tournament):

    from tests.calendar_tokens import with_tokens

    # A stale event move returns the current state and preserves the database.
    item = make_item(tournament)
    seen = token_for(item)
    change(item, name="New name")
    before = item.starts_at
    response = post_json(
        host_client,
        url("calendar_event_move", tournament),
        {"event": item.pk, "token": seen, "start": "2027-04-09T10:00"},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["stale"] and "state" in body and "Nothing was saved" in body["message"]
    item.refresh_from_db()
    assert item.starts_at == before

    # A list command names every stale item and writes nothing.
    one, two = make_item(tournament), make_item(tournament)
    page_url = url("calendar_publish", tournament)
    sent = with_tokens(
        {"verb": "publish", "items": [{"kind": "event", "id": e.pk} for e in (one, two)]},
        host_client,
        page_url,
    )
    for stale in (one, two):
        change(stale, staff="Elsewhere")
    r = post_json(host_client, page_url, sent)
    assert r.status_code == 409
    message = r.json()["message"]
    assert message.count("Poster") == 2 and message.count("Nothing was saved.") == 1


def test_the_stale_sentence_says_just_now_and_one_minute_and_names_every_item(tournament):
    """RA-S8: no "0 minutes ago" / "1 minutes ago"; a list names all refused items."""
    from auditlog.models import LogEntry

    first, second = make_item(tournament), make_item(tournament)
    change(first, name="First")
    change(second, name="Second")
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


@pytest.mark.sweep
@pytest.mark.parametrize("view", ["edit", "stage_edit"])
def test_editors_refuse_a_draft_over_a_concurrent_update(host_client, stage, view):
    obj = stage if view == "stage_edit" else stage.league.tournament
    page_url = url(view, obj)
    page = host_client.get(page_url)
    token = page.context["form"]["token"].value()
    assert f'name="token" value="{token}"'.encode() in page.content
    change(obj, name="Already saved")

    response = host_client.post(page_url, {"name": "My draft", "token": token})

    assert response.status_code == 409
    draft = response.context["form"]
    assert draft["token"].value() == token
    assert draft["name"].value() == "My draft"
    assert b"data-stale-reload" in response.content
    obj.refresh_from_db()
    assert obj.name == "Already saved"


@pytest.mark.sweep
def test_project_model_forms_use_the_shared_guard():
    """Catch a new page bypassing the guard: a bare Django ModelForm, or a guarded form that
    turns off the check in ``clean`` without a view that checks it under its lock."""
    from pathlib import Path

    from django.apps import apps
    from django.conf import settings

    from core.forms.team import TeamContactForm
    from soccer.stages.forms import StageEntryBulkForm

    unguarded = {TeamContactForm: "checked as a group with the team page's own token"}
    checked_by_view = {
        StageEntryBulkForm: "StageEntryBulkUpdateView checks each edited field under the stage lock",
    }

    def descendants(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from descendants(sub)

    unexpected = []
    for form in set(descendants(forms.ModelForm)):
        app = apps.get_containing_app_config(form.__module__)
        if not app or Path(app.path).parent != settings.BASE_DIR:
            continue
        if form.__module__.endswith(".admin") or ".tests." in form.__module__:
            continue
        if not issubclass(form, TokenFormMixin):
            if form not in unguarded:
                unexpected.append(f"{form.__module__}.{form.__name__}: no token")
        elif not form.check_in_clean and form not in checked_by_view:
            unexpected.append(f"{form.__module__}.{form.__name__}: check_in_clean is off")
    assert not unexpected, f"Use core.concurrency.ModelForm and its check: {sorted(unexpected)}"


def test_a_browser_tab_opened_before_the_guard_cannot_overwrite_a_role(host_client, tournament):
    from core.tests.factories import RoleFactory

    role = RoleFactory(tournament=tournament, name="Welcome")
    page_url = url("role_edit", tournament, role)
    page = host_client.get(page_url)
    response = host_client.post(
        page_url,
        {
            "name": "Older tab",
            "position": 3,
            "csrfmiddlewaretoken": str(page.context["csrf_token"]),
        },
    )
    assert response.status_code == 409
    assert not response.context["form"]["token"].value()
    role.refresh_from_db()
    assert role.name == "Welcome"
