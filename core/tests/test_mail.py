"""Regression tests for the Mail slice (core/mail_models.py,
core/mail_views.py) -- compose/send, sent log, template manager,
click/open tracking. Mirrors rescue/tests/test_documents.py's structure
and rigor.
"""

import smtplib

import pytest
from django.conf import settings as django_settings
from django.contrib.messages import get_messages
from django.core import mail
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.base import BaseEmailBackend
from django.urls import reverse

from core.mail_views import render_template
from core.models import MailTemplate, OutboundEmail
from core.tests.factories import (
    LeagueFactory,
    MailTemplateFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.factories import (
    TeamFactory as LegacyTeamFactory,
)
from rescue.models import RescueTeamProfile
from tests.helpers import make_caller


def TeamFactory(**kwargs):
    """Mail fixtures use the structured roster, as migrated production rows do."""
    team = LegacyTeamFactory(**kwargs)
    if team.mentor_email:
        team.contacts.create(email=team.mentor_email, name=team.mentor_name, kind="mentor")
    return team


pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _compose_url(tournament):
    return reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})


def _post_confirmed(client, url, data, **kwargs):
    """POST a compose form, answering the mass-mail confirm page like a host clicking Send."""
    first = client.post(url, data)
    if first.status_code == 200 and "recipient_count" in (first.context or {}):
        data = {**data, "confirm_recipients": first.context["recipient_count"]}
    return client.post(url, data, **kwargs)


def _sent_log_url(tournament):
    return reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})


def _detail_url(tournament, email):
    return reverse("tournament:mail_detail", kwargs={"slug": tournament.slug, "pk": email.pk})


def _template_list_url(tournament):
    return reverse("tournament:mail_template_list", kwargs={"slug": tournament.slug})


def _template_create_url(tournament):
    return reverse("tournament:mail_template_create", kwargs={"slug": tournament.slug})


def _template_edit_url(tournament, template):
    return reverse(
        "tournament:mail_template_edit", kwargs={"slug": tournament.slug, "pk": template.pk}
    )


def _template_delete_url(tournament, template):
    return reverse(
        "tournament:mail_template_delete", kwargs={"slug": tournament.slug, "pk": template.pk}
    )


def _click_url(token, link_key):
    return reverse("core:mail_click", kwargs={"token": token, "link_key": link_key})


def _open_url(token):
    return reverse("core:mail_open", kwargs={"token": token})


# ---------------------------------------------------------------------------
# render_template
# ---------------------------------------------------------------------------


def test_render_template_handles_empty_text():
    assert render_template("", {"a": "b"}) == ""
    assert render_template(None, {}) == ""


def test_render_template_escapes_values_only_for_html():
    variables = {"team_name": '<b>Bots</b> & "Co"'}
    assert render_template("<p>${team_name}</p>", variables, html=True) == (
        "<p>&lt;b&gt;Bots&lt;/b&gt; &amp; &quot;Co&quot;</p>"
    )
    assert render_template("Hi ${team_name}", variables) == 'Hi <b>Bots</b> & "Co"'


def test_compose_post_escapes_team_name_in_html_body_only(host_client, tournament):
    league = LeagueFactory(tournament=tournament, name="<i>Line</i>")
    team = TeamFactory(league=league, name="<img src=x>", mentor_email="one@example.test")
    host_client.post(
        _compose_url(tournament),
        {
            "teams": [team.pk],
            "subject": "Hello ${team_name}",
            "html_body": "<p>Hi ${team_name} in ${league_name}</p>",
            "plain_body": "Hi ${team_name} in ${league_name}",
        },
    )
    row = OutboundEmail.objects.get(tournament=tournament)
    assert "<p>Hi &lt;img src=x&gt; in &lt;i&gt;Line&lt;/i&gt;</p>" in row.html_body
    assert "<img src=x>" not in row.html_body
    assert row.plain_body == "Hi <img src=x> in <i>Line</i>"
    assert row.subject == "Hello <img src=x>"


# ---------------------------------------------------------------------------
# MailComposeView -- permissions
# ---------------------------------------------------------------------------


def test_compose_scorer_forbidden(scorer_client, tournament):
    resp = scorer_client.get(_compose_url(tournament))
    assert resp.status_code == 403


def test_compose_host_get_ok(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    TeamFactory(league=league, name="Alpha Team")
    resp = host_client.get(_compose_url(tournament))
    assert resp.status_code == 200
    assert b"Alpha Team" in resp.content


def test_compose_get_ticks_every_team_by_default(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    teams = [TeamFactory(league=league, name=f"Team {i}") for i in range(3)]
    resp = host_client.get(_compose_url(tournament))
    assert set(resp.context["form"].initial["teams"]) == {t.pk for t in teams}
    # The screen itself starts from the audience tree, with nothing ticked (P-M15b).
    assert b'name="audience"' in resp.content


def test_compose_get_prefills_from_template_query_param(host_client, tournament):
    template = MailTemplateFactory(
        tournament=tournament, subject="A Unique Subject Line", html_body="Unique body text"
    )
    resp = host_client.get(_compose_url(tournament), {"template": template.pk})
    assert resp.status_code == 200
    assert b"A Unique Subject Line" in resp.content
    assert b"Unique body text" in resp.content


def test_compose_get_ignores_template_from_other_tournament(host_client, tournament):
    other = TournamentFactory(is_public=False)
    foreign_template = MailTemplateFactory(
        tournament=other, subject="Should Not Appear Anywhere", html_body="nope"
    )
    resp = host_client.get(_compose_url(tournament), {"template": foreign_template.pk})
    assert resp.status_code == 200
    assert b"Should Not Appear Anywhere" not in resp.content


# ---------------------------------------------------------------------------
# MailComposeView -- send
# ---------------------------------------------------------------------------


def test_compose_post_sends_to_each_selected_team_with_email(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    t1 = TeamFactory(league=league, name="Team One", mentor_email="one@example.test")
    t2 = TeamFactory(league=league, name="Team Two", mentor_email="two@example.test")

    resp = _post_confirmed(
        host_client,
        _compose_url(tournament),
        {
            "teams": [t1.pk, t2.pk],
            "subject": "Hello ${team_name}",
            "html_body": "<p>Hi ${team_name}</p>",
            "plain_body": "",
        },
        follow=True,
    )
    assert resp.status_code == 200
    assert OutboundEmail.objects.filter(tournament=tournament).count() == 2
    assert len(mail.outbox) == 2
    assert {m.to[0] for m in mail.outbox} == {"one@example.test", "two@example.test"}
    for row in OutboundEmail.objects.filter(tournament=tournament):
        assert row.status == OutboundEmail.Status.SENT
        assert row.events[-1]["event"] == "sent"
    # One Mailing groups the rows of the send.
    from core.mail_models import Mailing

    mailing = Mailing.objects.get(tournament=tournament)
    assert mailing.status == "sent" and mailing.fixed and len(mailing.fixed_recipients) == 2
    assert mailing.emails.count() == 2


def test_compose_post_skips_team_with_no_email_and_reports_count(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    has_email = TeamFactory(league=league, mentor_email="has@example.test")
    no_email = TeamFactory(league=league, mentor_email="")

    resp = _post_confirmed(
        host_client,
        _compose_url(tournament),
        {
            "teams": [has_email.pk, no_email.pk],
            "subject": "Hi ${team_name}",
            "html_body": "<p>Hi</p>",
        },
        follow=True,
    )
    assert resp.status_code == 200
    assert OutboundEmail.objects.filter(tournament=tournament).count() == 1
    assert len(mail.outbox) == 1
    msgs = [str(m) for m in get_messages(resp.wsgi_request)]
    assert any("Skipped 1 team" in m for m in msgs)


def test_compose_post_substitutes_variables_differently_per_team(client):
    tournament = TournamentFactory(is_public=False, name="Regional Open")
    league = LeagueFactory(tournament=tournament, name="Infrared")
    t1 = TeamFactory(league=league, name="Falcons", mentor_email="falcons@example.test")
    t2 = TeamFactory(league=league, name="Hawks", mentor_email="hawks@example.test")
    client.force_login(make_caller("host", tournament))

    _post_confirmed(
        client,
        _compose_url(tournament),
        {
            "teams": [t1.pk, t2.pk],
            "subject": "Hi ${team_name} at ${tournament_name}",
            "html_body": "<p>${team_name} plays in ${league_name}, team id ${team_id}</p>",
        },
    )

    row1 = OutboundEmail.objects.get(team=t1)
    row2 = OutboundEmail.objects.get(team=t2)
    assert row1.subject != row2.subject
    assert "Falcons" in row1.subject and "Regional Open" in row1.subject
    assert "Hawks" in row2.subject and "Regional Open" in row2.subject
    assert row1.html_body != row2.html_body
    assert str(t1.pk) in row1.html_body
    assert str(t2.pk) in row2.html_body

    # The template itself is identical (not just the stored row) -- the
    # SENT outbox bodies differ per recipient too, not merely the DB rows.
    bodies = {m.to[0]: m.body for m in mail.outbox}
    assert bodies["falcons@example.test"] != bodies["hawks@example.test"]


def test_compose_post_portal_url_variable_is_click_tracked(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league, mentor_email="mentor@example.test")

    host_client.post(
        _compose_url(tournament),
        {
            "teams": [team.pk],
            "subject": "Portal link",
            "html_body": '<p>Visit <a href="${portal_url}">your portal</a></p>',
        },
    )

    row = OutboundEmail.objects.get(team=team)
    assert row.click_map  # one entry minted
    assert "/mail/click/" in row.html_body
    link_key, raw_url = next(iter(row.click_map.items()))
    assert raw_url.startswith("http") and team.portal_token in raw_url
    assert not RescueTeamProfile.objects.filter(team=team).exists()  # no profile row is needed
    assert _click_url(row.tracking_token, link_key) in row.html_body
    # The actual sent HTML alternative carries the tracked link too.
    sent = mail.outbox[0]
    html_alt = sent.alternatives[0][0]
    assert "/mail/click/" in html_alt


def test_compose_post_omits_portal_url_tracking_when_not_referenced(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league, mentor_email="mentor@example.test")

    host_client.post(
        _compose_url(tournament),
        {"teams": [team.pk], "subject": "No links here", "html_body": "<p>Just text</p>"},
    )

    row = OutboundEmail.objects.get(team=team)
    assert row.click_map == {}
    assert not RescueTeamProfile.objects.filter(team=team).exists()


def test_compose_post_smtp_failure_for_one_recipient_does_not_abort_others(
    host_client, tournament, monkeypatch
):
    league = LeagueFactory(tournament=tournament)
    good_team = TeamFactory(league=league, mentor_email="good@example.test")
    bad_team = TeamFactory(league=league, mentor_email="bad@example.test")

    original_send = EmailMultiAlternatives.send

    def flaky_send(self, *args, **kwargs):
        if "bad@example.test" in self.to:
            raise smtplib.SMTPException("simulated SMTP failure")
        return original_send(self, *args, **kwargs)

    monkeypatch.setattr(EmailMultiAlternatives, "send", flaky_send)

    resp = _post_confirmed(
        host_client,
        _compose_url(tournament),
        {
            "teams": [good_team.pk, bad_team.pk],
            "subject": "Hi ${team_name}",
            "html_body": "<p>Hi ${team_name}</p>",
        },
        follow=True,
    )
    assert resp.status_code == 200
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["good@example.test"]

    good_row = OutboundEmail.objects.get(team=good_team)
    bad_row = OutboundEmail.objects.get(team=bad_team)
    assert good_row.status == OutboundEmail.Status.SENT
    assert bad_row.status == OutboundEmail.Status.ERROR
    assert bad_row.events[-1]["event"] == "error"

    msgs = [str(m) for m in get_messages(resp.wsgi_request)]
    assert any("1 email(s) failed" in m for m in msgs)
    assert any("Sent 1 email" in m for m in msgs)


class FlakyBackend(BaseEmailBackend):
    """Records opens/sends; the first send on each connection fails."""

    opens = 0
    sent_to = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_open = False
        self.failed_once = False

    def open(self):
        if self.is_open:
            return False
        FlakyBackend.opens += 1
        self.is_open = True
        return True

    def close(self):
        self.is_open = False

    def send_messages(self, email_messages):
        assert self.is_open, "bulk send must reuse the already opened connection"
        if not FlakyBackend.sent_to and not self.failed_once:
            self.failed_once = True
            raise smtplib.SMTPServerDisconnected("simulated drop")
        FlakyBackend.sent_to.extend(m.to[0] for m in email_messages)
        return len(email_messages)


def test_compose_bulk_send_reuses_connection_and_continues_after_failure(
    host_client, tournament, settings
):
    settings.EMAIL_BACKEND = "core.tests.test_mail.FlakyBackend"
    FlakyBackend.opens = 0
    FlakyBackend.sent_to = []
    league = LeagueFactory(tournament=tournament)
    teams = [
        TeamFactory(league=league, name=f"T{i}", mentor_email=f"t{i}@example.test")
        for i in range(4)
    ]

    _post_confirmed(
        host_client,
        _compose_url(tournament),
        {"teams": [t.pk for t in teams], "subject": "Hi", "html_body": "<p>Hi</p>"},
    )

    statuses = list(OutboundEmail.objects.order_by("pk").values_list("status", flat=True))
    assert statuses.count(OutboundEmail.Status.ERROR) == 1
    assert statuses.count(OutboundEmail.Status.SENT) == 3
    assert len(FlakyBackend.sent_to) == 3
    # One connection for the batch, plus one reopen after the failed send.
    assert FlakyBackend.opens == 2


def test_smtp_backend_uses_bounded_email_timeout():
    connection = get_connection("django.core.mail.backends.smtp.EmailBackend")
    assert connection.timeout == django_settings.EMAIL_TIMEOUT
    assert connection.timeout is not None and connection.timeout > 0


def test_compose_stops_at_batch_deadline_and_reports_unsent_teams(
    host_client, tournament, settings, monkeypatch
):
    settings.MAIL_BATCH_SECONDS = 5
    clock = iter(range(0, 1000, 4))  # deadline at t=0+5; checks at t=4, 8, 12
    monkeypatch.setattr("core.mail_views.time.monotonic", lambda: next(clock))
    league = LeagueFactory(tournament=tournament)
    teams = [
        TeamFactory(league=league, name=f"T{i}", mentor_email=f"t{i}@example.test")
        for i in range(3)
    ]

    resp = _post_confirmed(
        host_client,
        _compose_url(tournament),
        {"teams": [t.pk for t in teams], "subject": "Hi", "html_body": "<p>Hi</p>"},
        follow=True,
    )

    assert len(mail.outbox) == 1
    assert OutboundEmail.objects.count() == 1
    msgs = [str(m) for m in get_messages(resp.wsgi_request)]
    assert any("2 recipient(s) were not emailed" in m for m in msgs)


# ---------------------------------------------------------------------------
# Outgoing mails (the old sent log) / MailDetailView
# ---------------------------------------------------------------------------


def test_sent_log_scorer_forbidden(scorer_client, tournament):
    resp = scorer_client.get(_sent_log_url(tournament))
    assert resp.status_code == 403


def test_sent_log_lists_rows_and_filters_by_team_and_subject(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    t1 = TeamFactory(league=league, name="Alpha")
    t2 = TeamFactory(league=league, name="Beta")
    from core.tests.factories import OutboundEmailFactory

    OutboundEmailFactory(
        tournament=tournament, team=t1, subject="Welcome pack", to_email="a@x.test"
    )
    OutboundEmailFactory(tournament=tournament, team=t2, subject="Nudge", to_email="b@x.test")

    resp = host_client.get(_sent_log_url(tournament))
    assert resp.status_code == 200
    assert b"Welcome pack" in resp.content
    assert b"Nudge" in resp.content

    resp = host_client.get(_sent_log_url(tournament), {"team": t1.pk})
    assert b"Welcome pack" in resp.content
    assert b"Nudge" not in resp.content

    resp = host_client.get(_sent_log_url(tournament), {"q": "nudge"})
    assert b"Nudge" in resp.content
    assert b"Welcome pack" not in resp.content


def test_sent_log_only_shows_this_tournaments_rows(host_client, tournament):
    other = TournamentFactory(is_public=False)
    from core.tests.factories import OutboundEmailFactory

    OutboundEmailFactory(tournament=other, subject="Foreign email")

    resp = host_client.get(_sent_log_url(tournament))
    assert b"Foreign email" not in resp.content


def test_detail_view_shows_body_and_events(host_client, tournament):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(
        tournament=tournament,
        html_body="<p>Unique HTML marker</p>",
        plain_body="Unique plain marker",
    )
    row.record_event("queued")

    resp = host_client.get(_detail_url(tournament, row))
    assert resp.status_code == 200
    assert b"Unique HTML marker" in resp.content
    assert b"Unique plain marker" in resp.content
    assert b"queued" in resp.content


def test_detail_view_404s_for_other_tournaments_row(host_client, tournament):
    other = TournamentFactory(is_public=False)
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(tournament=other)

    resp = host_client.get(_detail_url(tournament, row))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# MailTemplate CRUD
# ---------------------------------------------------------------------------


def test_template_list_shows_system_and_tournament_templates(
    host_client, tournament, system_mail_templates
):
    MailTemplateFactory(tournament=tournament, name="My Custom Template")

    resp = host_client.get(_template_list_url(tournament))
    assert resp.status_code == 200
    assert b"My Custom Template" in resp.content
    # Seeded system templates (migration 0022) should be visible too.
    assert MailTemplate.objects.filter(is_system=True).exists()
    for name in MailTemplate.objects.filter(is_system=True).values_list("name", flat=True):
        assert name.encode() in resp.content


def test_template_create_view_host_creates_tournament_scoped_template(host_client, tournament):

    resp = host_client.post(
        _template_create_url(tournament),
        {"name": "New Tpl", "subject": "Subject ${team_name}", "html_body": "<p>Body</p>"},
        follow=True,
    )
    assert resp.status_code == 200
    template = MailTemplate.objects.get(name="New Tpl")
    assert template.tournament_id == tournament.id
    assert template.is_system is False


def test_template_edit_view_updates_own_tournament_template(host_client, tournament):
    template = MailTemplateFactory(tournament=tournament, name="Old Name")

    resp = host_client.post(
        _template_edit_url(tournament, template),
        {"name": "New Name", "subject": template.subject, "html_body": template.html_body},
        follow=True,
    )
    assert resp.status_code == 200
    template.refresh_from_db()
    assert template.name == "New Name"


def test_template_edit_view_blocks_system_template(host_client, tournament, system_mail_templates):
    system_template = MailTemplate.objects.filter(is_system=True).first()
    assert system_template is not None

    resp = host_client.get(_template_edit_url(tournament, system_template))
    assert resp.status_code == 403


def test_template_edit_view_404s_for_other_tournaments_template(host_client, tournament):
    other = TournamentFactory(is_public=False)
    foreign_template = MailTemplateFactory(tournament=other)

    resp = host_client.get(_template_edit_url(tournament, foreign_template))
    assert resp.status_code == 404


def test_template_delete_view_deletes_own_tournament_template(host_client, tournament):
    template = MailTemplateFactory(tournament=tournament)

    resp = host_client.post(_template_delete_url(tournament, template), follow=True)
    assert resp.status_code == 200
    assert not MailTemplate.objects.filter(pk=template.pk).exists()


def test_template_delete_view_blocks_system_template(
    host_client, tournament, system_mail_templates
):
    system_template = MailTemplate.objects.filter(is_system=True).first()
    assert system_template is not None

    resp = host_client.post(_template_delete_url(tournament, system_template))
    assert resp.status_code == 403
    assert MailTemplate.objects.filter(pk=system_template.pk).exists()


def test_template_views_scorer_forbidden(scorer_client, tournament):
    assert scorer_client.get(_template_list_url(tournament)).status_code == 403
    assert scorer_client.get(_template_create_url(tournament)).status_code == 403


# ---------------------------------------------------------------------------
# Click tracking
# ---------------------------------------------------------------------------


def test_click_tracking_redirects_and_bumps_status(client):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(status="sent", click_map={"lk1": "https://example.test/portal/"})
    row.record_event("sent")

    resp = client.get(_click_url(row.tracking_token, "lk1"))
    assert resp.status_code == 302
    assert resp.url == "https://example.test/portal/"
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.CLICKED
    assert row.events[-1]["event"] == "clicked"


def test_click_tracking_does_not_downgrade_already_clicked_row(client):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(status="clicked", click_map={"lk1": "https://example.test/x/"})
    row.record_event("clicked")
    event_count_before = len(row.events)

    resp = client.get(_click_url(row.tracking_token, "lk1"))
    assert resp.status_code == 302
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.CLICKED
    # Repeat clicks are still logged, just never downgrade status.
    assert len(row.events) == event_count_before + 1


def test_click_tracking_does_not_promote_error_row(client):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(status="error", click_map={"lk1": "https://example.test/x/"})

    client.get(_click_url(row.tracking_token, "lk1"))
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.ERROR


def test_click_tracking_garbage_token_redirects_gracefully(client):
    resp = client.get(_click_url("does-not-exist", "lk1"))
    assert resp.status_code == 302


def test_click_tracking_unknown_link_key_redirects_gracefully(client):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(status="sent", click_map={"lk1": "https://example.test/x/"})
    resp = client.get(_click_url(row.tracking_token, "does-not-exist"))
    assert resp.status_code == 302
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.SENT  # unchanged


# ---------------------------------------------------------------------------
# Open tracking
# ---------------------------------------------------------------------------


def test_open_tracking_returns_pixel_and_bumps_status(client):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(status="sent")
    row.record_event("sent")

    resp = client.get(_open_url(row.tracking_token))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/gif"
    assert resp.content.startswith(b"GIF89a")
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.OPENED
    assert row.events[-1]["event"] == "opened"


def test_open_tracking_does_not_downgrade_clicked_row(client):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(status="clicked")

    client.get(_open_url(row.tracking_token))
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.CLICKED


def test_open_tracking_does_not_re_downgrade_opened_row_but_logs_event(client):
    from core.tests.factories import OutboundEmailFactory

    row = OutboundEmailFactory(status="opened")
    before = len(row.events)

    client.get(_open_url(row.tracking_token))
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.OPENED
    assert len(row.events) == before + 1


def test_open_tracking_garbage_token_returns_pixel_not_500(client):
    resp = client.get(_open_url("does-not-exist"))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/gif"


# ---------------------------------------------------------------------------
# Committees: mail reaches only the teams of their own sport
# ---------------------------------------------------------------------------


@pytest.fixture
def two_sports():
    from core.tests.factories import OutboundEmailFactory

    tournament = TournamentFactory(is_public=False)
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    soccer = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    rescue_team = TeamFactory(league=rescue, name="Rescuers", mentor_email="r@example.test")
    soccer_team = TeamFactory(league=soccer, name="Kickers", mentor_email="k@example.test")
    return {
        "tournament": tournament,
        "rescue_team": rescue_team,
        "soccer_team": soccer_team,
        "rescue_email": OutboundEmailFactory(
            tournament=tournament, team=rescue_team, subject="To rescue"
        ),
        "soccer_email": OutboundEmailFactory(
            tournament=tournament, team=soccer_team, subject="To soccer"
        ),
    }


def _committee(tournament, role_key):
    from core.models import StaffGrant

    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role=role_key)
    return user


def _compose_post(tournament, team):
    return {"teams": [team.pk], "subject": "Hello", "html_body": "<p>Hi</p>", "plain_body": ""}


def test_rescue_committee_compose_lists_only_rescue_teams(client, two_sports):
    t = two_sports["tournament"]
    client.force_login(_committee(t, "rescue.committee"))

    resp = client.get(_compose_url(t))

    assert resp.status_code == 200
    assert b"Rescuers" in resp.content
    assert b"Kickers" not in resp.content


def test_rescue_committee_cannot_mail_a_soccer_team(client, two_sports):
    t = two_sports["tournament"]
    client.force_login(_committee(t, "rescue.committee"))

    resp = client.post(_compose_url(t), _compose_post(t, two_sports["soccer_team"]))

    assert resp.status_code == 400
    assert OutboundEmail.objects.filter(subject="Hello").count() == 0
    assert len(mail.outbox) == 0


def test_rescue_committee_mails_a_rescue_team(client, two_sports):
    t = two_sports["tournament"]
    client.force_login(_committee(t, "rescue.committee"))

    resp = client.post(_compose_url(t), _compose_post(t, two_sports["rescue_team"]))

    assert resp.status_code == 302
    assert OutboundEmail.objects.filter(subject="Hello", team=two_sports["rescue_team"]).exists()


def test_rescue_committee_sent_log_hides_soccer_emails(client, two_sports):
    t = two_sports["tournament"]
    client.force_login(_committee(t, "rescue.committee"))

    resp = client.get(_sent_log_url(t))

    assert resp.status_code == 200
    assert b"To rescue" in resp.content
    assert b"To soccer" not in resp.content
    assert b"Kickers" not in resp.content


def test_rescue_committee_detail_of_a_soccer_email_is_404(client, two_sports):
    t = two_sports["tournament"]
    client.force_login(_committee(t, "rescue.committee"))

    assert client.get(_detail_url(t, two_sports["rescue_email"])).status_code == 200
    assert client.get(_detail_url(t, two_sports["soccer_email"])).status_code == 404


def test_host_sees_every_sport_in_compose_log_and_detail(client, two_sports):
    t = two_sports["tournament"]
    client.force_login(make_caller("host", t))

    compose = client.get(_compose_url(t))
    log = client.get(_sent_log_url(t))

    assert b"Rescuers" in compose.content and b"Kickers" in compose.content
    assert b"To rescue" in log.content and b"To soccer" in log.content
    assert client.get(_detail_url(t, two_sports["soccer_email"])).status_code == 200


def test_committee_manages_templates(client, two_sports):
    t = two_sports["tournament"]
    template = MailTemplateFactory(tournament=t, name="Old Name")
    client.force_login(_committee(t, "soccer.committee"))

    assert client.get(_template_list_url(t)).status_code == 200
    created = client.post(
        _template_create_url(t), {"name": "New", "subject": "S", "html_body": "<p>x</p>"}
    )
    assert created.status_code == 302
    assert MailTemplate.objects.filter(tournament=t, name="New").exists()
    edited = client.post(
        _template_edit_url(t, template),
        {"name": "Renamed", "subject": "S", "html_body": "<p>x</p>"},
    )
    assert edited.status_code == 302
    assert client.post(_template_delete_url(t, template)).status_code == 302
    assert not MailTemplate.objects.filter(pk=template.pk).exists()


def test_mail_sidebar_link_shows_for_committee_not_for_judge(client, two_sports):
    t = two_sports["tournament"]
    dashboard = reverse("tournament:dashboard", kwargs={"slug": t.slug})

    client.force_login(_committee(t, "rescue.committee"))
    assert _sent_log_url(t).encode() in client.get(dashboard).content

    client.force_login(_committee(t, "rescue.judge"))
    assert _sent_log_url(t).encode() not in client.get(dashboard).content


# ---------------------------------------------------------------------------
# Mass mail: more than one team's worth of recipients needs a confirm
# ---------------------------------------------------------------------------


def _two_teams(tournament):
    league = LeagueFactory(tournament=tournament)
    one = TeamFactory(league=league, name="Falcons", mentor_email="falcons@example.test")
    two = TeamFactory(league=league, name="Hawks", mentor_email="hawks@example.test")
    two.contacts.create(email="coach@example.test", kind="member")
    return one, two


def _body(*teams, **extra):
    return {"teams": [t.pk for t in teams], "subject": "Hi", "html_body": "<p>Hi</p>", **extra}


def test_several_teams_show_the_recipient_count_and_send_nothing(host_client, tournament):
    one, two = _two_teams(tournament)
    resp = host_client.post(_compose_url(tournament), _body(one, two))
    assert resp.status_code == 200
    assert "mail/compose_confirm.html" in [t.name for t in resp.templates]
    assert resp.context["recipient_count"] == 3
    assert b"Send to 3 recipients" in resp.content
    assert b'name="confirm_recipients" value="3"' in resp.content
    assert b'name="subject" value="Hi"' in resp.content
    assert mail.outbox == []
    assert OutboundEmail.objects.count() == 0


def test_several_teams_send_once_confirmed(host_client, tournament):
    one, two = _two_teams(tournament)
    resp = host_client.post(
        _compose_url(tournament), _body(one, two, confirm_recipients="3"), follow=True
    )
    assert resp.status_code == 200
    assert len(mail.outbox) == 3


@pytest.mark.parametrize("claimed", ["", "0", "2", "4", "all", "on"])
def test_a_wrong_or_stale_confirmation_is_shown_again_not_sent(host_client, tournament, claimed):
    one, two = _two_teams(tournament)
    resp = host_client.post(_compose_url(tournament), _body(one, two, confirm_recipients=claimed))
    assert resp.status_code == 200
    assert resp.context["recipient_count"] == 3
    assert mail.outbox == []


def test_a_confirmation_goes_stale_when_a_contact_is_added_meanwhile(host_client, tournament):
    one, two = _two_teams(tournament)
    two.contacts.create(email="late@example.test", kind="mentor")
    resp = host_client.post(_compose_url(tournament), _body(one, two, confirm_recipients="3"))
    assert resp.context["recipient_count"] == 4
    assert mail.outbox == []


def test_one_team_needs_no_confirm_even_with_several_contacts(host_client, tournament):
    _one, two = _two_teams(tournament)
    resp = host_client.post(_compose_url(tournament), _body(two))
    assert resp.status_code == 302
    assert len(mail.outbox) == 2


def test_the_confirm_page_does_not_hide_the_mentors_only_choice(host_client, tournament):
    one, two = _two_teams(tournament)
    resp = host_client.post(_compose_url(tournament), _body(one, two, mentors_only="on"))
    assert resp.context["recipient_count"] == 2
    assert b'name="mentors_only" value="on"' in resp.content


# --- mail outlives its team (Q4) ----------------------------------------------------


def test_each_mail_stores_its_sport_and_team_name_when_sent(client, two_sports):
    t = two_sports["tournament"]
    client.force_login(make_caller("host", t))
    client.post(_compose_url(t), _compose_post(t, two_sports["rescue_team"]))

    sent = OutboundEmail.objects.get(subject="Hello")
    assert (sent.sport, sent.team_name) == ("rescue", "Rescuers")
    assert two_sports["soccer_email"].sport == "soccer"
    assert two_sports["soccer_email"].team_name == "Kickers"


def test_committee_keeps_the_mail_of_a_deleted_team_and_its_name(client, two_sports):
    t = two_sports["tournament"]
    two_sports["rescue_team"].delete()  # stays possible: no PROTECT
    two_sports["rescue_email"].refresh_from_db()
    assert two_sports["rescue_email"].team_id is None

    client.force_login(_committee(t, "rescue.committee"))
    log = client.get(_sent_log_url(t))
    assert b"To rescue" in log.content and b"Rescuers" in log.content
    assert b"To soccer" not in log.content
    assert client.get(_detail_url(t, two_sports["rescue_email"])).status_code == 200
    assert client.get(_detail_url(t, two_sports["soccer_email"])).status_code == 404

    # Another sport's committee never gains it, and hosts keep it.
    client.force_login(_committee(t, "soccer.committee"))
    assert b"To rescue" not in client.get(_sent_log_url(t)).content
    client.force_login(make_caller("host", t))
    assert b"Rescuers" in client.get(_sent_log_url(t)).content


def test_the_backfill_copies_sport_and_name_from_the_team(two_sports):
    import importlib

    from django.apps import apps

    migration = importlib.import_module("core.migrations.0038_notifications")
    OutboundEmail.objects.update(sport="", team_name="")
    migration.backfill(apps, None)

    rescue = OutboundEmail.objects.get(subject="To rescue")
    soccer = OutboundEmail.objects.get(subject="To soccer")
    assert (rescue.sport, rescue.team_name) == ("rescue", "Rescuers")
    assert (soccer.sport, soccer.team_name) == ("soccer", "Kickers")


def test_compose_blank_plain_body_sends_text_part_with_link_url(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league, name="Team One", mentor_email="one@example.test")
    host_client.post(
        _compose_url(tournament),
        {
            "teams": [team.pk],
            "subject": "Hello",
            "html_body": '<p>Hi ${team_name}</p><p><a href="https://portal.test/x">Open portal</a></p>',
            "plain_body": "",
        },
    )
    row = OutboundEmail.objects.get(tournament=tournament)
    assert row.plain_body == "Hi Team One\n\nOpen portal (https://portal.test/x)"
    sent = mail.outbox[-1]
    assert sent.body == row.plain_body
    assert sent.alternatives[0][1] == "text/html"


def test_a_composed_mail_in_test_mode_is_marked_sent_and_not_delivered(host_client, tournament):
    from django.test import override_settings

    from core.mail_models import TEST_MODE_REASON

    row = OutboundEmail.objects.create(
        tournament=tournament, to_email="a@example.test", subject="Hi", html_body="<p>Hi</p>"
    )
    from core.mail_views import send_outbound_email

    with override_settings(MAIL_TEST_MODE=True):
        send_outbound_email(row)
    row.refresh_from_db()
    assert not mail.outbox
    assert row.status == "sent" and row.reason == TEST_MODE_REASON == (
        "would have been sent (test mode)"
    )
