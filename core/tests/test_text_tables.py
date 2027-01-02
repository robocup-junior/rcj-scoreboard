"""Texts that are looked up by a word in the code: a missing one would be English, or an error."""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import URLResolver, get_resolver

from core import mixins
from core.activity import audit, kinds, page, tags
from core.views import role_setup
from core.web import crud


def _views(patterns):
    for entry in patterns:
        if isinstance(entry, URLResolver):
            yield from _views(entry.url_patterns)
        elif view := getattr(entry.callback, "view_class", None):
            yield view


@pytest.fixture(scope="module")
def views():
    return set(_views(get_resolver().url_patterns))


def test_every_page_with_a_role_check_has_its_refusal(views):
    roles = {view.required_role for view in views if getattr(view, "required_role", None)}
    assert len(roles) > 10
    assert roles <= mixins._DENIED.keys()


def test_every_form_page_has_its_headings(views):
    forms = {view for view in views if issubclass(view, crud.TournamentFormViewMixin)}
    default = crud.TournamentFormViewMixin.get_form_title
    nouns = {view.noun for view in forms if view.get_form_title is default}
    assert nouns
    assert nouns <= crud._FORM_TITLES.keys()
    deletes = {view.noun for view in views if issubclass(view, role_setup._SetupDeleteMixin)}
    assert deletes <= role_setup._DELETE_HEADINGS.keys()


@pytest.mark.django_db
def test_every_kind_of_record_and_event_of_the_activity_log_is_marked():
    models = {*audit._SCOPES, *audit._SITE}
    names = {ContentType.objects.get_for_model(model).name for model in models}
    assert names <= set(kinds.KINDS)
    events = {event.replace("_", " ").capitalize() for event in (*tags.EVENTS, *page.ACTION_EVENTS)}
    assert events <= set(page.EVENT_LABELS)
