"""#257: hand-built core forms show the "Not saved" summary and return 400 on a failed save."""

import pytest

from core.tests.factories import MailTemplateFactory, ShortLinkFactory
from tests.helpers import assert_not_saved, url

pytestmark = pytest.mark.django_db


def test_a_failed_save_shows_the_not_saved_summary_and_returns_400(
    client, region_admin, host, admin_user, tournament
):
    bad_slug = {"slug": "", "region": tournament.region, "points_win": 3, "points_draw": 1}
    template = MailTemplateFactory(tournament=tournament, is_system=False)
    link = ShortLinkFactory()
    bad_code = {"name": "Bad", "code": "not a slug!", "target_url": "https://example.test"}
    bad_name = {"name": "", "subject": "S", "html_body": "<p>B</p>"}
    for who, page_url, data, field in (
        (
            region_admin,
            url("core:catigoal_import"),
            {**bad_slug, "points_loss": 0},
            "id_slug",
        ),
        (
            region_admin,
            url("core:tournament_create"),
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
            host,
            url("mail_compose", tournament),
            {"subject": "", "html_body": "<p>Hi</p>"},
            "id_subject",
        ),
        (
            host,
            url("mail_template_create", tournament),
            bad_name,
            "id_name",
        ),
        (
            host,
            url("mail_template_edit", tournament, template),
            bad_name,
            "id_name",
        ),
        (admin_user, url("core:shortlink_create"), bad_code, "id_code"),
        (admin_user, url("core:shortlink_edit", link), bad_code, "id_code"),
    ):
        client.force_login(who)
        assert_not_saved(client.post(page_url, data), field)
