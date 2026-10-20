"""#257: hand-built core forms show the "Not saved" summary and return 400 on a failed save."""

import pytest
from django.urls import reverse

from core.models import RegionAdmin, TournamentMembership
from core.tests.factories import (
    MailTemplateFactory,
    RegionFactory,
    ShortLinkFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _assert_not_saved(response, field_id):
    html = response.content.decode()
    assert response.status_code == 400
    assert "data-error-summary" in html
    assert "Not saved" in html
    assert f'<a href="#{field_id}" class="alert-link">' in html


def _host_client(client):
    tournament = TournamentFactory()
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    client.force_login(user)
    return tournament


def _region_admin(client):
    user = UserFactory()
    region = RegionFactory()
    RegionAdmin.objects.create(user=user, region=region)
    client.force_login(user)
    return region


def test_catigoal_import_preview(client):
    region = _region_admin(client)
    response = client.post(
        reverse("core:catigoal_import"),
        {"slug": "", "region": region.pk, "points_win": 3, "points_draw": 1, "points_loss": 0},
    )
    _assert_not_saved(response, "id_slug")


def test_tournament_create(client):
    region = _region_admin(client)
    response = client.post(
        reverse("core:tournament_create"),
        {
            "name": "X",
            "slug": "Invalid Slug!",
            "region": region.pk,
            "start_date": "2026-06-01",
            "end_date": "2026-06-03",
            "timezone": "Europe/Bratislava",
        },
    )
    _assert_not_saved(response, "id_slug")


def test_mail_compose(client):
    tournament = _host_client(client)
    response = client.post(
        reverse("tournament:mail_compose", kwargs={"slug": tournament.slug}),
        {"subject": "", "html_body": "<p>Hi</p>"},
    )
    _assert_not_saved(response, "id_subject")


def test_mail_template_create(client):
    tournament = _host_client(client)
    response = client.post(
        reverse("tournament:mail_template_create", kwargs={"slug": tournament.slug}),
        {"name": "", "subject": "S", "html_body": "<p>B</p>"},
    )
    _assert_not_saved(response, "id_name")


def test_mail_template_edit(client):
    tournament = _host_client(client)
    template = MailTemplateFactory(tournament=tournament, is_system=False)
    response = client.post(
        reverse(
            "tournament:mail_template_edit", kwargs={"slug": tournament.slug, "pk": template.pk}
        ),
        {"name": "", "subject": "S", "html_body": "<p>B</p>"},
    )
    _assert_not_saved(response, "id_name")


def test_short_link_create(client):
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    response = client.post(
        reverse("core:shortlink_create"),
        {"name": "Bad", "code": "not a slug!", "target_url": "https://example.test"},
    )
    _assert_not_saved(response, "id_code")


def test_short_link_edit(client):
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    link = ShortLinkFactory()
    response = client.post(
        reverse("core:shortlink_edit", kwargs={"pk": link.pk}),
        {"name": "Bad", "code": "not a slug!", "target_url": "https://example.test"},
    )
    _assert_not_saved(response, "id_code")
