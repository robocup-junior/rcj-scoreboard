"""#257: hand-built core forms show the "Not saved" summary and return 400 on a failed save."""

import pytest
from django.urls import reverse

from core.tests.factories import MailTemplateFactory, ShortLinkFactory
from tests.helpers import assert_not_saved

pytestmark = pytest.mark.django_db


def test_catigoal_import_preview(region_admin_client, tournament):
    response = region_admin_client.post(
        reverse("core:catigoal_import"),
        {
            "slug": "",
            "region": tournament.region_id,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
        },
    )
    assert_not_saved(response, "id_slug")


def test_tournament_create(region_admin_client, tournament):
    response = region_admin_client.post(
        reverse("core:tournament_create"),
        {
            "name": "X",
            "slug": "Invalid Slug!",
            "region": tournament.region_id,
            "start_date": "2026-06-01",
            "end_date": "2026-06-03",
            "timezone": "Europe/Bratislava",
        },
    )
    assert_not_saved(response, "id_slug")


def test_mail_compose(host_client, tournament):
    response = host_client.post(
        reverse("tournament:mail_compose", kwargs={"slug": tournament.slug}),
        {"subject": "", "html_body": "<p>Hi</p>"},
    )
    assert_not_saved(response, "id_subject")


def test_mail_template_create(host_client, tournament):
    response = host_client.post(
        reverse("tournament:mail_template_create", kwargs={"slug": tournament.slug}),
        {"name": "", "subject": "S", "html_body": "<p>B</p>"},
    )
    assert_not_saved(response, "id_name")


def test_mail_template_edit(host_client, tournament):
    template = MailTemplateFactory(tournament=tournament, is_system=False)
    response = host_client.post(
        reverse(
            "tournament:mail_template_edit", kwargs={"slug": tournament.slug, "pk": template.pk}
        ),
        {"name": "", "subject": "S", "html_body": "<p>B</p>"},
    )
    assert_not_saved(response, "id_name")


def test_short_link_create(admin_client):
    response = admin_client.post(
        reverse("core:shortlink_create"),
        {"name": "Bad", "code": "not a slug!", "target_url": "https://example.test"},
    )
    assert_not_saved(response, "id_code")


def test_short_link_edit(admin_client):
    link = ShortLinkFactory()
    response = admin_client.post(
        reverse("core:shortlink_edit", kwargs={"pk": link.pk}),
        {"name": "Bad", "code": "not a slug!", "target_url": "https://example.test"},
    )
    assert_not_saved(response, "id_code")
