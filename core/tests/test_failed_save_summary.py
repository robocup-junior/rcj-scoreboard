"""#257: hand-built core forms show the "Not saved" summary and return 400 on a failed save."""

import pytest
from django.urls import reverse

from core.tests.factories import MailTemplateFactory, ShortLinkFactory
from tests.helpers import assert_not_saved

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_a_failed_save_shows_the_not_saved_summary_and_returns_400(
    region_admin_client, host_client, admin_client, tournament
):
    mail_kwargs = {"slug": tournament.slug}
    bad_slug = {"slug": "", "region": tournament.region, "points_win": 3, "points_draw": 1}
    template = MailTemplateFactory(tournament=tournament, is_system=False)
    link = ShortLinkFactory()
    bad_code = {"name": "Bad", "code": "not a slug!", "target_url": "https://example.test"}
    bad_name = {"name": "", "subject": "S", "html_body": "<p>B</p>"}
    for client, url, data, field in (
        (
            region_admin_client,
            reverse("core:catigoal_import"),
            {**bad_slug, "points_loss": 0},
            "id_slug",
        ),
        (
            region_admin_client,
            reverse("core:tournament_create"),
            {
                "name": "X",
                "slug": "Invalid Slug!",
                "region": tournament.region,
                "start_date": "2026-06-01",
                "end_date": "2026-06-03",
                "timezone": "Europe/Bratislava",
            },
            "id_slug",
        ),
        (
            host_client,
            reverse("tournament:mail_compose", kwargs=mail_kwargs),
            {"subject": "", "html_body": "<p>Hi</p>"},
            "id_subject",
        ),
        (
            host_client,
            reverse("tournament:mail_template_create", kwargs=mail_kwargs),
            bad_name,
            "id_name",
        ),
        (
            host_client,
            reverse("tournament:mail_template_edit", kwargs={**mail_kwargs, "pk": template.pk}),
            bad_name,
            "id_name",
        ),
        (admin_client, reverse("core:shortlink_create"), bad_code, "id_code"),
        (admin_client, reverse("core:shortlink_edit", kwargs={"pk": link.pk}), bad_code, "id_code"),
    ):
        assert_not_saved(client.post(url, data), field)
