"""What the volunteer-application tests share: a signed-in volunteer, the page's URL and the
ranked picker's POST. Import the fixtures into the test module (``x as x``)."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import PrivacyNotice
from core.people.consent import BUILT_IN_NOTICE, current_notice, notice_token, record_answers
from core.tests.factories import UserFactory, make_applicant


def ticked(body=BUILT_IN_NOTICE):
    """The notice confirmed as the page posts it: the tick, and the token of the words shown."""
    return {"privacy_notice": "on", "shown_notice": notice_token(PrivacyNotice(body=body))}


TICK = ticked()
NEW_WORDS = "We now also print your name on a badge."


def confirmed(tournament, user=None, **fields):
    """An applicant who confirmed the notice ``tournament`` shows now."""
    person = make_applicant(tournament=tournament, **({"user": user} if user else {}), **fields)
    record_answers(person, notice=current_notice(tournament))
    return person


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def volunteer(client):
    user = UserFactory(first_name="Grace", last_name="Hopper")
    client.force_login(user)
    return user


def volunteer_url(tournament):
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def wishes(*roles):
    """The ranked picker's POST: ``wish_roles_<pk>=<rank>``, best first."""
    return {f"wish_roles_{role.pk}": str(rank) for rank, role in enumerate(roles, start=1)}


def sent(*roles, tick=True, **answers):
    """What a new applicant sends: their name, the privacy notice confirmed (unless ``tick`` is
    false), wishes for ``roles`` (best first) and ``answers``."""
    names = {"first_name": "Grace", "last_name": "Hopper", **(TICK if tick else {})}
    return {**names, **wishes(*roles), **answers}
