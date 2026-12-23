"""Regression tests for the Mail slice (core/mail/models.py and its view
modules views.py, compose_views.py, template_views.py) -- compose/send, sent log, template manager,
click/open tracking.
"""

import smtplib

import pytest
from django.conf import settings as django_settings
from django.contrib.messages import get_messages
from django.core import mail
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.base import BaseEmailBackend
from django.urls import reverse

from core.mail.views import render_template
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
from tests.helpers import give_permission, make_caller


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


def test_render_template_handles_empty_text():
    assert render_template("", {"a": "b"}) == ""
    assert render_template(None, {}) == ""


@pytest.mark.sweep
def test_the_compose_form_ticks_every_team_and_prefills_only_own_templates(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    teams = [TeamFactory(league=league, name=f"Team {i}") for i in range(3)]
    resp = host_client.get(_compose_url(tournament))
    assert set(resp.context["form"].initial["teams"]) == {t.pk for t in teams}
    # The screen itself starts from the audience tree, with nothing ticked (P-M15b).
    assert b'name="audience"' in resp.content

    template = MailTemplateFactory(
        tournament=tournament, subject="A Unique Subject Line", html_body="Unique body text"
    )
    resp = host_client.get(_compose_url(tournament), {"template": template.pk})
    assert resp.status_code == 200
    assert b"A Unique Subject Line" in resp.content
    assert b"Unique body text" in resp.content

    foreign_template = MailTemplateFactory(
        tournament=TournamentFactory(is_public=False),
        subject="Should Not Appear Anywhere",
        html_body="nope",
    )
    resp = host_client.get(_compose_url(tournament), {"template": foreign_template.pk})
    assert resp.status_code == 200
    assert b"Should Not Appear Anywhere" not in resp.content


@pytest.mark.sweep
def test_compose_sends_one_personal_mail_per_team(host_client, tournament):
    league = LeagueFactory(tournament=tournament, name="<i>Line</i>")
    t1 = TeamFactory(league=league, name="<img src=x>", mentor_email="one@example.test")
    t2 = TeamFactory(league=league, name="Hawks", mentor_email="two@example.test")
    no_email = TeamFactory(league=league, mentor_email="")
    resp = _post_confirmed(
        host_client,
        _compose_url(tournament),
        {
            "teams": [t1.pk, t2.pk, no_email.pk],
            "subject": "Hi ${team_name} at ${tournament_name}",
            "html_body": "<p>${team_name} plays in ${league_name}, team id ${team_id}</p>",
            "plain_body": "Hi ${team_name} in ${league_name}",
        },
        follow=True,
    )
    assert resp.status_code == 200
    rows = OutboundEmail.objects.filter(tournament=tournament)
    assert rows.count() == 2, "a team with no email is skipped"
    assert len(mail.outbox) == 2
    assert {m.to[0] for m in mail.outbox} == {"one@example.test", "two@example.test"}
    for row in rows:
        assert row.status == OutboundEmail.Status.SENT
        assert row.events[-1]["event"] == "sent"
    msgs = [str(m) for m in get_messages(resp.wsgi_request)]
    assert any("Skipped 1 team" in m for m in msgs)
    from core.mail.models import Mailing

    mailing = Mailing.objects.get(tournament=tournament)
    assert mailing.status == "sent" and mailing.fixed and len(mailing.fixed_recipients) == 2
    assert mailing.emails.count() == 2

    # Variables differ per team (in the stored rows and in the sent bodies), and the team and
    # league names are escaped in the HTML body only.
    row1, row2 = rows.get(team=t1), rows.get(team=t2)
    assert row1.subject == f"Hi <img src=x> at {tournament.name}"
    assert row2.subject == f"Hi Hawks at {tournament.name}"
    assert (
        f"<p>&lt;img src=x&gt; plays in &lt;i&gt;Line&lt;/i&gt;, team id {t1.pk}</p>"
        in row1.html_body
    )
    assert "<img src=x>" not in row1.html_body
    assert f"<p>Hawks plays in &lt;i&gt;Line&lt;/i&gt;, team id {t2.pk}</p>" in row2.html_body
    assert row1.plain_body == "Hi <img src=x> in <i>Line</i>"
    bodies = {m.to[0]: m.body for m in mail.outbox}
    assert bodies["one@example.test"] != bodies["two@example.test"]

    # ${portal_url} is click tracked; without it nothing is tracked.
    host_client.post(
        _compose_url(tournament),
        {
            "teams": [t2.pk],
            "subject": "Portal link",
            "html_body": '<p>Visit <a href="${portal_url}">your portal</a></p>',
        },
    )
    row = OutboundEmail.objects.get(team=t2, subject="Portal link")
    assert row.click_map  # one entry minted
    assert "/mail/click/" in row.html_body
    link_key, raw_url = next(iter(row.click_map.items()))
    assert raw_url.startswith("http") and raw_url.endswith(f"/team/{t2.pk}/")
    assert _click_url(row.tracking_token, link_key) in row.html_body
    assert "/mail/click/" in mail.outbox[-1].alternatives[0][0]  # the sent HTML alternative too
    host_client.post(
        _compose_url(tournament),
        {"teams": [t2.pk], "subject": "No links here", "html_body": "<p>Just text</p>"},
    )
    assert OutboundEmail.objects.get(team=t2, subject="No links here").click_map == {}

    # A blank plain body sends a text part with the link's URL.
    host_client.post(
        _compose_url(tournament),
        {
            "teams": [t2.pk],
            "subject": "Hello",
            "html_body": '<p>Hi ${team_name}</p><p><a href="https://portal.test/x">Open portal</a></p>',
            "plain_body": "",
        },
    )
    row = OutboundEmail.objects.get(team=t2, subject="Hello")
    assert row.plain_body == "Hi Hawks\n\nOpen portal [1]\n\n[1] https://portal.test/x"
    sent = mail.outbox[-1]
    assert sent.body == row.plain_body
    assert sent.alternatives[0][1] == "text/html"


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


def test_sending_survives_failures_and_stops_at_the_batch_deadline(
    host_client, tournament, settings, monkeypatch
):
    league = LeagueFactory(tournament=tournament)
    connection = get_connection("django.core.mail.backends.smtp.EmailBackend")
    assert connection.timeout == django_settings.EMAIL_TIMEOUT
    assert connection.timeout is not None and connection.timeout > 0

    # An SMTP failure for one recipient does not abort the others.
    good_team = TeamFactory(league=league, mentor_email="good@example.test")
    bad_team = TeamFactory(league=league, mentor_email="bad@example.test")
    original_send = EmailMultiAlternatives.send

    def flaky_send(self, *args, **kwargs):
        if "bad@example.test" in self.to:
            raise smtplib.SMTPException("simulated SMTP failure")
        return original_send(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(EmailMultiAlternatives, "send", flaky_send)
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
    assert OutboundEmail.objects.get(team=good_team).status == OutboundEmail.Status.SENT
    bad_row = OutboundEmail.objects.get(team=bad_team)
    assert bad_row.status == OutboundEmail.Status.ERROR
    assert bad_row.events[-1]["event"] == "error"
    msgs = [str(m) for m in get_messages(resp.wsgi_request)]
    assert any("1 email(s) failed" in m for m in msgs)
    assert any("Sent 1 email" in m for m in msgs)

    # It stops at the batch deadline and reports the unsent teams.
    mail.outbox.clear()
    teams = [
        TeamFactory(league=league, name=f"D{i}", mentor_email=f"d{i}@example.test")
        for i in range(3)
    ]
    settings.MAIL_BATCH_SECONDS = 5
    clock = iter(range(0, 1000, 4))  # deadline at t=0+5; checks at t=4, 8, 12
    with monkeypatch.context() as patch:
        patch.setattr("core.mail.compose_views.time.monotonic", lambda: next(clock))
        resp = _post_confirmed(
            host_client,
            _compose_url(tournament),
            {"teams": [t.pk for t in teams], "subject": "Deadline", "html_body": "<p>Hi</p>"},
            follow=True,
        )
    assert len(mail.outbox) == 1
    assert OutboundEmail.objects.filter(subject="Deadline").count() == 1
    msgs = [str(m) for m in get_messages(resp.wsgi_request)]
    assert any("2 recipient(s) were not emailed" in m for m in msgs)

    # A composed mail in test mode is marked sent and not delivered.
    from django.test import override_settings

    from core.mail.models import TEST_MODE_REASON
    from core.mail.views import send_outbound_email

    mail.outbox.clear()
    row = OutboundEmail.objects.create(
        tournament=tournament, to_email="a@example.test", subject="Hi", html_body="<p>Hi</p>"
    )
    with override_settings(MAIL_TEST_MODE=True):
        send_outbound_email(row)
    row.refresh_from_db()
    assert not mail.outbox
    assert row.status == "sent" and row.reason == TEST_MODE_REASON == (
        "would have been sent (test mode)"
    )

    # A bulk send reuses one connection and continues after a failed send.
    settings.EMAIL_BACKEND = "core.tests.test_mail.FlakyBackend"
    FlakyBackend.opens = 0
    FlakyBackend.sent_to = []
    teams = [
        TeamFactory(league=league, name=f"T{i}", mentor_email=f"t{i}@example.test")
        for i in range(4)
    ]
    _post_confirmed(
        host_client,
        _compose_url(tournament),
        {"teams": [t.pk for t in teams], "subject": "Bulk", "html_body": "<p>Hi</p>"},
    )
    statuses = list(OutboundEmail.objects.filter(subject="Bulk").values_list("status", flat=True))
    assert statuses.count(OutboundEmail.Status.ERROR) == 1
    assert statuses.count(OutboundEmail.Status.SENT) == 3
    assert len(FlakyBackend.sent_to) == 3
    # One connection for the batch, plus one reopen after the failed send.
    assert FlakyBackend.opens == 2


@pytest.mark.sweep
def test_the_sent_log_and_templates_stay_inside_the_tournament(
    host_client, tournament, system_mail_templates
):
    from core.tests.factories import OutboundEmailFactory

    league = LeagueFactory(tournament=tournament)
    t1 = TeamFactory(league=league, name="Alpha")
    t2 = TeamFactory(league=league, name="Beta")
    OutboundEmailFactory(
        tournament=tournament, team=t1, subject="Welcome pack", to_email="a@x.test"
    )
    OutboundEmailFactory(tournament=tournament, team=t2, subject="Nudge", to_email="b@x.test")
    other = TournamentFactory(is_public=False)
    OutboundEmailFactory(tournament=other, subject="Foreign email")

    resp = host_client.get(_sent_log_url(tournament))
    assert resp.status_code == 200
    assert b"Welcome pack" in resp.content and b"Nudge" in resp.content
    assert b"Foreign email" not in resp.content
    resp = host_client.get(_sent_log_url(tournament), {"team": t1.pk})
    assert b"Welcome pack" in resp.content and b"Nudge" not in resp.content
    resp = host_client.get(_sent_log_url(tournament), {"q": "nudge"})
    assert b"Nudge" in resp.content and b"Welcome pack" not in resp.content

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
    foreign = OutboundEmailFactory(tournament=other)
    assert host_client.get(_detail_url(tournament, foreign)).status_code == 404

    # Templates: another tournament's is a 404, and a system template is blocked.
    foreign_template = MailTemplateFactory(tournament=other)
    assert host_client.get(_template_edit_url(tournament, foreign_template)).status_code == 404
    system_template = MailTemplate.objects.filter(is_system=True).first()
    assert system_template is not None
    assert host_client.get(_template_edit_url(tournament, system_template)).status_code == 403
    resp = host_client.post(_template_delete_url(tournament, system_template))
    assert resp.status_code == 403
    assert MailTemplate.objects.filter(pk=system_template.pk).exists()


@pytest.mark.sweep
def test_click_and_open_tracking(client, tournament):
    from core.tests.factories import OutboundEmailFactory

    def make(**fields):
        return OutboundEmailFactory(tournament=tournament, **fields)

    # A click redirects and bumps the status.
    row = make(status="sent", click_map={"lk1": "https://example.test/portal/"})
    row.record_event("sent")
    resp = client.get(_click_url(row.tracking_token, "lk1"))
    assert resp.status_code == 302
    assert resp.url == "https://example.test/portal/"
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.CLICKED
    assert row.events[-1]["event"] == "clicked"
    # Repeat clicks are still logged, just never downgrade status.
    before = len(row.events)
    assert client.get(_click_url(row.tracking_token, "lk1")).status_code == 302
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.CLICKED
    assert len(row.events) == before + 1
    # An error row is not promoted; a garbage token or an unknown link key redirects gracefully.
    errored = make(status="error", click_map={"lk1": "https://example.test/x/"})
    client.get(_click_url(errored.tracking_token, "lk1"))
    errored.refresh_from_db()
    assert errored.status == OutboundEmail.Status.ERROR
    assert client.get(_click_url("does-not-exist", "lk1")).status_code == 302
    unknown = make(status="sent", click_map={"lk1": "https://example.test/x/"})
    assert client.get(_click_url(unknown.tracking_token, "does-not-exist")).status_code == 302
    unknown.refresh_from_db()
    assert unknown.status == OutboundEmail.Status.SENT  # unchanged

    # An open returns the pixel and bumps the status, but never downgrades.
    fresh = make(status="sent")
    fresh.record_event("sent")
    resp = client.get(_open_url(fresh.tracking_token))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/gif"
    assert resp.content.startswith(b"GIF89a")
    fresh.refresh_from_db()
    assert fresh.status == OutboundEmail.Status.OPENED
    assert fresh.events[-1]["event"] == "opened"
    client.get(_open_url(row.tracking_token))  # a clicked row
    row.refresh_from_db()
    assert row.status == OutboundEmail.Status.CLICKED
    before = len(fresh.events)
    client.get(_open_url(fresh.tracking_token))  # an opened row logs the event only
    fresh.refresh_from_db()
    assert fresh.status == OutboundEmail.Status.OPENED
    assert len(fresh.events) == before + 1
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
    user = UserFactory()
    give_permission(user, tournament, role_key)
    return user


def _compose_post(tournament, team):
    return {"teams": [team.pk], "subject": "Hello", "html_body": "<p>Hi</p>", "plain_body": ""}


def test_a_committee_mails_only_its_own_sports_teams_and_keeps_mail_of_deleted_teams(
    client, two_sports
):
    t = two_sports["tournament"]
    client.force_login(_committee(t, "rescue.committee"))

    resp = client.get(_compose_url(t))
    assert resp.status_code == 200
    assert b"Rescuers" in resp.content
    assert b"Kickers" not in resp.content
    resp = client.post(_compose_url(t), _compose_post(t, two_sports["soccer_team"]))
    assert resp.status_code == 400
    assert OutboundEmail.objects.filter(subject="Hello").count() == 0
    assert len(mail.outbox) == 0
    resp = client.post(_compose_url(t), _compose_post(t, two_sports["rescue_team"]))
    assert resp.status_code == 302
    # Each mail stores its sport and team name when sent.
    sent = OutboundEmail.objects.get(subject="Hello", team=two_sports["rescue_team"])
    assert (sent.sport, sent.team_name) == ("rescue", "Rescuers")
    assert two_sports["soccer_email"].sport == "soccer"
    assert two_sports["soccer_email"].team_name == "Kickers"

    # The mail sidebar link shows for a committee, not for a judge.
    dashboard = reverse("tournament:dashboard", kwargs={"slug": t.slug})
    assert _sent_log_url(t).encode() in client.get(dashboard).content
    client.force_login(_committee(t, "rescue.judge"))
    assert _sent_log_url(t).encode() not in client.get(dashboard).content

    # A deleted team keeps its mail and its name.
    two_sports["rescue_team"].delete()  # stays possible: no PROTECT
    two_sports["rescue_email"].refresh_from_db()
    assert two_sports["rescue_email"].team_id is None
    client.force_login(_committee(t, "rescue.committee"))
    log = client.get(_sent_log_url(t))
    assert b"To rescue" in log.content and b"Rescuers" in log.content
    assert b"To soccer" not in log.content
    assert client.get(_detail_url(t, two_sports["rescue_email"])).status_code == 200
    assert client.get(_detail_url(t, two_sports["soccer_email"])).status_code == 404

    # Another sport's committee never gains it, and manages the templates; hosts see all.
    client.force_login(_committee(t, "soccer.committee"))
    assert b"To rescue" not in client.get(_sent_log_url(t)).content
    template = MailTemplateFactory(tournament=t, name="Old Name")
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
    client.force_login(make_caller("host", t))
    compose = client.get(_compose_url(t))
    log = client.get(_sent_log_url(t))
    assert b"Kickers" in compose.content
    assert b"To rescue" in log.content and b"To soccer" in log.content
    assert b"Rescuers" in log.content
    assert client.get(_detail_url(t, two_sports["soccer_email"])).status_code == 200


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


@pytest.mark.sweep
def test_several_teams_need_a_confirmed_recipient_count(host_client, tournament):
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
    # A wrong or stale confirmation is shown again, not sent.
    for claimed in ("", "4"):
        resp = host_client.post(
            _compose_url(tournament), _body(one, two, confirm_recipients=claimed)
        )
        assert resp.status_code == 200, claimed
        assert resp.context["recipient_count"] == 3, claimed
        assert mail.outbox == [], claimed
    # The confirm page does not hide the mentors-only choice.
    resp = host_client.post(_compose_url(tournament), _body(one, two, mentors_only="on"))
    assert resp.context["recipient_count"] == 2
    assert b'name="mentors_only" value="on"' in resp.content

    resp = host_client.post(
        _compose_url(tournament), _body(one, two, confirm_recipients="3"), follow=True
    )
    assert resp.status_code == 200
    assert len(mail.outbox) == 3
    # One team needs no confirm, even with several contacts.
    resp = host_client.post(_compose_url(tournament), _body(two))
    assert resp.status_code == 302
    assert len(mail.outbox) == 5
    # A confirmation goes stale when a contact is added meanwhile.
    two.contacts.create(email="late@example.test", kind="mentor")
    resp = host_client.post(_compose_url(tournament), _body(one, two, confirm_recipients="3"))
    assert resp.context["recipient_count"] == 4
    assert len(mail.outbox) == 5
