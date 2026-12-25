"""P-M15': the Send a mail screen: template picker, tree rule, recipients, four buttons, drafts."""

import datetime as dt
import json

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.audience import Audience
from core.mail.models import Mailing, MailTemplate, OutboundEmail
from core.models import TeamContact, TournamentMembership
from core.notifications import outbox
from core.tests.factories import (
    LeagueFactory,
    MailTemplateFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from documents.tests.factories import DocumentFactory, SubmissionFactory
from soccer.models import RefereeLeagueEligibility
from soccer.tests.factories import RefereeFactory
from tests.world import module_world

pytestmark = pytest.mark.django_db


def _build():
    from types import SimpleNamespace

    t = TournamentFactory(timezone="Europe/Berlin")
    se = LeagueFactory(tournament=t, abbrev="SE", league_type="soccer")
    rl = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    poster = DocumentFactory(league=se, name="Poster", requirement="required")
    done, gap = TeamFactory(league=se, name="Done"), TeamFactory(league=se, name="Gap")
    rescuers = TeamFactory(league=rl, name="Rescuers")
    for team in (done, gap, rescuers):
        TeamContact.objects.create(team=team, email=f"m{team.pk}@x.test", kind="mentor")
    TeamContact.objects.create(team=gap, email="mem@x.test", kind="member")
    SubmissionFactory(team=done, document=poster, submitted_at=timezone.now())
    ref = RefereeFactory(tournament=t, person__email="ref@x.test")
    RefereeLeagueEligibility.objects.create(referee=ref, league=se)
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=t, role="host")
    return SimpleNamespace(
        t=t, se=se, rl=rl, done=done, gap=gap, rescuers=rescuers, host=host, poster=poster
    )


built = module_world(_build)


@pytest.fixture
def world(built, client):
    built.c = client
    client.force_login(built.host)
    return built


def _url(w):
    return reverse("tournament:mail_compose", kwargs={"slug": w.t.slug})


def _audience(w):
    return {
        "sections": [
            {
                "kind": "teams",
                "discipline": "soccer",
                "leagues": [w.se.pk],
                "contacts": ["member", "mentor"],
            }
        ]
    }


def _form(w, **extra):
    """The posted compose form: the tree's ticked values, as the shared tree posts them."""
    audience = _audience(w)
    data = {
        "subject": "Poster, please",
        "html_body": "<p>Hi ${team_name}</p>",
        "audience": Audience.from_json(audience).to_values(),
        "handin": "missing",
        "items": ["Poster"],
        "teams_shown": "1",
        "teams": [w.gap.pk],
        "action": "send_now",
    }
    return data | extra


def _latest_mailing():
    return Mailing.objects.order_by("pk").last()


def test_the_compose_screen_and_its_recipient_tree(world, system_mail_templates):
    MailTemplateFactory(tournament=world.t, name="Welcome desk", purpose="")
    page = world.c.get(_url(world))
    html = page.content.decode()
    for text in ("Send now", "Send to these recipients at…", "Send to everyone who matches at…"):
        assert text in html, text
    assert "Save as draft" in html and "Soccer teams" in html and "Soccer referees" in html
    assert html.index("Message templates the app uses") < html.index("Other message templates")

    # Entry points prefill the rule.
    reminder = world.c.get(_url(world), {"purpose": "handin_reminder", "league": world.se.pk})
    rule = json.loads(reminder.context["rule_json"])
    assert rule["handin"] == "missing" and rule["audience"]["sections"][0]["leagues"] == [
        world.se.pk
    ]
    assert reminder.context["form"].initial["purpose"] == "handin_reminder"
    picked = world.c.get(
        _url(world),
        {"purpose": "handin_reminder", "league": world.se.pk, "teams": [world.done.pk]},
    )
    rule = json.loads(picked.context["rule_json"])
    # Listed teams are reached whether or not they handed in.
    assert rule["handin"] == "any" and rule["audience"]["sections"][0]["teams"] == [world.done.pk]
    assert "s:teams:rescue" not in picked.context["form"]["audience"].value()

    # A new message starts with every team ticked and offers the league rows.
    ticked = set(page.context["form"]["audience"].value())
    assert {"s:teams:rescue", "s:teams:soccer"} <= ticked
    assert not any(v.startswith(("s:referees", "s:volunteers", "everyone")) for v in ticked)
    # League groups stay in the tree to untick one league.
    assert f'value="l:teams:{world.se.pk}"' in html and f'value="l:teams:{world.rl.pk}"' in html
    url = reverse("tournament:mail_recipients", kwargs={"slug": world.t.slug})
    listed = world.c.post(url, {"audience": sorted(ticked), "handin": "any"}).content.decode()
    assert "3 teams match" in listed and "Rescuers" in listed  # one message, every league
    template = MailTemplateFactory(tournament=world.t, name="Welcome", purpose="")
    from_template = world.c.get(_url(world), {"template": template.pk})
    assert "s:teams:rescue" in from_template.context["form"]["audience"].value()

    # The recipients block lists matching teams and counts the unticked.
    data = {"audience": _form(world)["audience"], "handin": "any"}
    html = world.c.post(url, data).content.decode()
    assert "2 teams match" in html and "3 addresses" in html and "Done" in html and "Gap" in html
    html = world.c.post(url, {**data, "excluded": [world.done.pk]}).content.decode()
    assert "1 unticked" in html and "2 addresses" in html
    html = world.c.post(url, {**data, "handin": "missing", "items": ["Poster"]}).content.decode()
    assert "1 team matches" in html and "Missing items" in html and "Poster" in html
    assert "Done" not in html
    other = {"sections": [{"kind": "referees", "discipline": "soccer", "all": True}], "people": []}
    referees = world.c.post(
        url, {"audience": Audience.from_json(other).to_values(), "handin": "any"}
    )
    assert "Referees (1)" in referees.content.decode()
    # The hand-in filter only narrows teams; the tree posts members and mentors.
    html = world.c.post(
        url,
        {
            "audience": ["s:teams:soccer", "s:referees:soccer"],
            "handin": "missing",
            "items": ["Poster"],
        },
    ).content.decode()
    assert "1 team matches" in html and "Referees (1)" in html
    both = world.c.post(url, {"audience": ["s:teams:soccer", "c:soccer:member", "c:soccer:mentor"]})
    only_mentors = world.c.post(url, {"audience": ["s:teams:soccer", "c:soccer:mentor"]})
    assert "3 addresses" in both.content.decode()
    assert "2 addresses" in only_mentors.content.decode()

    # A draft saved before the swap opens with the same ticks. The old script compiled sections
    # with an empty teams list and people, no keys of the shared shape (everyone, disciplines).
    old = {
        "sections": [
            {
                "kind": "teams",
                "discipline": "soccer",
                "leagues": [world.se.pk],
                "teams": [world.gap.pk],
                "people": [],
                "contacts": ["member"],
            },
            {"kind": "referees", "discipline": "soccer", "leagues": [], "all": True},
        ],
        "people": [world.host.pk],
    }
    draft = Mailing.objects.create(
        tournament=world.t,
        status=Mailing.Status.DRAFT,
        subject="Old draft",
        html_body="<p>x</p>",
        recipient_rule={"audience": old, "handin": "any", "items": [], "excluded": []},
        created_by=world.host,
    )
    page = world.c.get(_url(world), {"draft": draft.pk})
    ticked = set(page.context["form"]["audience"].value())
    assert {
        f"l:teams:{world.se.pk}",
        f"t:{world.gap.pk}",
        "s:referees:soccer",
        f"u:{world.host.pk}",
        "c:soccer:member",
    } <= ticked
    assert "c:soccer:mentor" not in ticked
    # Posting what the page shows keeps the rule's meaning.
    from core.mail.recipients import evaluate, rule_from_post

    class Post(dict):
        def getlist(self, key):
            return self.get(key, [])

    again = rule_from_post(Post(audience=sorted(ticked)), world.t)["audience"]
    before = evaluate({"audience": old}, tournament=world.t)
    after = evaluate({"audience": again}, tournament=world.t)
    assert {h.team.pk for h in before.teams} == {h.team.pk for h in after.teams}
    assert before.addresses() == after.addresses()

    # A committee without referee rights cannot reach referees or people, and the tree offers
    # it only what it may mail.
    rule = {
        "audience": {
            "sections": [{"kind": "referees", "discipline": "soccer", "all": True}],
            "people": [world.host.pk],
        },
        "scope": {"leagues": [world.se.pk], "referees": False, "people": False},
    }
    assert not evaluate(rule, tournament=world.t).addresses()
    rule["scope"]["referees"] = True
    assert len(evaluate(rule, tournament=world.t).addresses()) == 1
    from core.forms.mail import MailDirectory

    narrowed = MailDirectory(
        world.t, {"leagues": [world.rl.pk], "referees": False, "people": False}
    )
    assert list(narrowed.by_discipline) == ["rescue"]
    assert set(narrowed.teams) == {world.rescuers.pk}
    assert narrowed.referees == {} and narrowed.accounts == set()
    host = MailDirectory(
        world.t, {"leagues": [world.se.pk, world.rl.pk], "referees": True, "people": True}
    )
    assert set(host.by_discipline) == {"soccer", "rescue"} and host.referees


def test_sending_now_scheduling_and_refused_posts(world):
    # Send now reaches the ticked teams and the other people.
    audience = _audience(world)
    audience["sections"].append({"kind": "referees", "discipline": "soccer", "all": True})
    data = _form(
        world,
        audience=Audience.from_json(audience).to_values(),
        handin="any",
        teams=[world.done.pk, world.gap.pk],
    )
    confirm = world.c.post(_url(world), data)
    assert "Send now" in confirm.content.decode() and "other address" in confirm.content.decode()
    data["confirm_recipients"] = confirm.context["recipient_count"]
    assert world.c.post(_url(world), data).status_code == 302
    assert {m.to[0] for m in mail.outbox} == {
        f"m{world.done.pk}@x.test",
        f"m{world.gap.pk}@x.test",
        "mem@x.test",
        "ref@x.test",
    }
    mailing = Mailing.objects.get()
    assert mailing.status == "sent" and OutboundEmail.objects.filter(mailing=mailing).count() == 4

    # An unticked team is left out.
    data = _form(world, handin="any", teams=[world.gap.pk])  # Done is not ticked
    data["confirm_recipients"] = "2"
    world.c.post(_url(world), data)
    assert {r.team_id for r in _latest_mailing().emails.all()} == {world.gap.pk}

    # A scheduled send asks, naming the button, then queues a fixed list.
    before = Mailing.objects.count()
    sent = len(mail.outbox)
    when = (timezone.now() + dt.timedelta(days=1)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M")
    data = _form(
        world,
        action="send_fixed",
        send_at_fixed=when,
        handin="any",
        teams=[world.done.pk, world.gap.pk],
    )
    confirm = world.c.post(_url(world), data)
    html = confirm.content.decode()
    assert "Send to these recipients at" in html and "The list is fixed now" in html
    assert Mailing.objects.count() == before and len(mail.outbox) == sent
    data["confirm_recipients"] = confirm.context["recipient_count"]
    world.c.post(_url(world), data)
    scheduled = _latest_mailing()
    assert Mailing.objects.count() == before + 1
    assert scheduled.status == "scheduled" and scheduled.fixed
    assert len(scheduled.fixed_recipients) == 3
    assert len(mail.outbox) == sent

    # A time in the past or none is refused, and the chosen time survives the refused post.
    for value in ("", "2001-01-01T10:00"):
        data = _form(world, action="send_fixed", send_at_fixed=value, handin="any")
        past = world.c.post(_url(world), data)
        assert past.status_code == 400
    assert 'name="send_at_fixed" value="2001-01-01T10:00"' in past.content.decode()
    when_rule = (timezone.now() + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    nobody = world.c.post(
        _url(world),
        _form(world, action="send_rule", send_at_rule=when_rule, audience=[], teams=[]),
    )
    assert nobody.status_code == 400
    assert f'name="send_at_rule" value="{when_rule}"' in nobody.content.decode()
    assert Mailing.objects.count() == before + 1
    # A refused post keeps the unticked teams unticked, but not those the filter left out: Done
    # handed in its Poster, so the "still has to hand in" filter never showed it.
    data = _form(world, action="send_fixed", send_at_fixed="", handin="any", teams=[world.gap.pk])
    page = world.c.post(_url(world), data)
    assert page.status_code == 400
    excluded = json.loads(page.context["rule_json"])["excluded"]
    assert world.done.pk in excluded and world.gap.pk not in excluded
    data = _form(world, action="send_fixed", send_at_fixed="", teams=[world.gap.pk])
    page = world.c.post(_url(world), data)
    assert page.status_code == 400
    assert json.loads(page.context["rule_json"])["excluded"] == []

    # A rule send is worked out again at the time.
    when = (timezone.now() + dt.timedelta(hours=2)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M")
    data = _form(world, action="send_rule", send_at_rule=when, teams=[world.gap.pk])
    confirm = world.c.post(_url(world), data)
    assert "worked out again at that time" in confirm.content.decode()
    data["confirm_recipients"] = confirm.context["recipient_count"]
    world.c.post(_url(world), data)
    mailing = _latest_mailing()
    assert not mailing.fixed and mailing.recipient_rule["handin"] == "missing"
    assert mailing.recipient_rule["scope"]["referees"] is True
    assert "Gap" not in mailing.who() and "SE" in mailing.who()
    # Gap hands in before the time: the list is checked again and Gap is left out
    SubmissionFactory(team=world.gap, document=world.poster, submitted_at=timezone.now())
    mailing.send_at = timezone.now() - dt.timedelta(minutes=1)
    mailing.save()
    assert outbox.expand_due_mailings(timezone.now()) == []
    assert not mailing.emails.exists()
    mailing.refresh_from_db()
    assert mailing.status == "sent"


def test_drafts_localhost_links_and_the_plain_text(world):
    # Save as draft lists it, and open and send reuse the same row.
    response = world.c.post(_url(world), _form(world, action="save_draft"))
    assert response.status_code == 302 and response.url.endswith("/mail/drafts/")
    draft = Mailing.objects.get()
    assert draft.status == "draft" and draft.recipient_rule["handin"] == "missing"
    listing = world.c.get(response.url).content.decode()
    assert "Poster, please" in listing and "SE teams still missing the Poster" in listing
    opened = world.c.get(_url(world), {"draft": draft.pk})
    rule = json.loads(opened.context["rule_json"])
    assert rule["handin"] == "missing" and rule["items"] == ["Poster"]
    assert "Draft" in opened.content.decode()
    again = _form(world, action="save_draft", draft=draft.pk, subject="Poster, now")
    world.c.post(_url(world), again)
    assert Mailing.objects.count() == 1 and Mailing.objects.get().subject == "Poster, now"
    # The page opened before that save neither saves over it nor sends its old text.
    first = opened.context["draft_token"]
    for action in ("save_draft", "send_now"):
        old = _form(world, action=action, draft=draft.pk, draft_token=first, subject="My words")
        refused = world.c.post(_url(world), old | {"confirm_recipients": "2"})
        assert refused.status_code == 409 and "My words" in refused.content.decode()
        assert refused.context["draft_token"] == first
    assert Mailing.objects.get().subject == "Poster, now" and not mail.outbox
    now = world.c.get(_url(world), {"draft": draft.pk}).context["draft_token"]
    send = _form(world, draft=draft.pk, draft_token=now, handin="any", teams=[world.gap.pk])
    send["confirm_recipients"] = "2"
    assert world.c.post(_url(world), send).status_code == 302
    assert Mailing.objects.count() == 1 and Mailing.objects.get().status == "sent"
    # A second click on "Send now", or a save from another tab, finds the draft sent.
    for action in ("send_now", "save_draft"):
        assert world.c.post(_url(world), send | {"action": action}).status_code == 409
    assert Mailing.objects.get().status == "sent"
    assert len(mail.outbox) == 2  # Gap's member and mentor, once

    # A post without who is refused, and the older team list still works.
    data = _form(world, audience=[], handin="any")
    data["teams"] = []
    assert world.c.post(_url(world), data).status_code == 400  # nobody
    legacy = {"subject": "Hi", "html_body": "<p>x</p>", "teams": [world.gap.pk]}
    assert world.c.post(_url(world), legacy).status_code in (200, 302)
    assert world.c.post(_url(world), {"subject": "Hi", "html_body": "<p>x</p>"}).status_code == 400

    # A localhost link asks in red before saving and sending.
    mail.outbox.clear()
    body = '<p>Hi ${team_name}, <a href="http://localhost:8000/t/x/">your portal</a></p>'
    draft = _form(world, action="save_draft", html_body=body)
    count = Mailing.objects.count()
    asked = world.c.post(_url(world), draft)
    page = asked.content.decode()
    assert asked.status_code == 200 and Mailing.objects.count() == count
    assert "alert-danger" in page and "http://localhost:8000/t/x/" in page
    assert "Save with the localhost link" in page
    draft["confirm_localhost"] = asked.context["localhost_agreed"]  # confirmed: it is saved
    assert world.c.post(_url(world), draft).status_code == 302
    assert _latest_mailing().status == "draft" and Mailing.objects.count() == count + 1
    # Sending asks again; another localhost link than the confirmed one asks once more.
    send = _form(world, html_body=body, handin="any", teams=[world.gap.pk])
    send["audience"] = Audience.from_json(
        {"sections": [{"kind": "teams", "discipline": "soccer", "teams": [world.gap.pk]}]}
    ).to_values()
    asked = world.c.post(_url(world), send)
    assert "Send with the localhost link" in asked.content.decode() and not mail.outbox
    send["confirm_localhost"] = "http://localhost:9999/"
    assert world.c.post(_url(world), send).status_code == 200 and not mail.outbox
    send["confirm_localhost"] = asked.context["localhost_agreed"]
    assert world.c.post(_url(world), send).status_code == 302
    assert len(mail.outbox) == 2  # Gap's member and mentor

    # A blank plain text stays derived in a draft and is sent with numbered links.
    body = '<p>Hi ${team_name}, read <a href="https://rules.example/soccer">the rules</a>.</p>'
    world.c.post(_url(world), _form(world, action="save_draft", html_body=body, plain_body=""))
    draft = _latest_mailing()
    assert draft.plain_body == ""
    reopened = world.c.get(_url(world), {"draft": draft.pk})
    assert not reopened.context["form"]["plain_body"].value()
    send = _form(world, draft=draft.pk, html_body=body, plain_body="", handin="any")
    send["teams"] = [world.gap.pk]
    send["confirm_recipients"] = "2"
    world.c.post(_url(world), send)
    row = draft.emails.filter(team=world.gap).first()
    assert row.plain_body == ("Hi Gap, read the rules [1].\n\n[1] https://rules.example/soccer")

    # "Save as the saved text" writes the purpose row back.
    url = reverse("tournament:mail_template_save_text", kwargs={"slug": world.t.slug})
    response = world.c.post(
        url,
        {
            "purpose": "handin_reminder",
            "subject": "New subject",
            "html_body": "<p>Hi<script>x</script></p>",
        },
    )
    assert response.status_code == 200
    text = MailTemplate.objects.get(tournament=world.t, purpose="handin_reminder")
    assert text.subject == "New subject" and "<script>" not in text.html_body
    # Two pages with the same text open: the second save is refused, the first saves on.
    page = world.c.get(_url(world), {"template": "nope"})  # not an id: a plain new message
    shown = json.loads(page.context["templates_json"])[str(text.pk)]["token"]
    post = {"purpose": "handin_reminder", "html_body": "<p>x</p>"}
    saved = world.c.post(url, post | {"subject": "First", "token": shown})
    assert world.c.post(url, post | {"subject": "Second", "token": shown}).status_code == 409
    text.refresh_from_db()
    assert text.subject == "First"
    again = world.c.post(url, post | {"subject": "Third", "token": saved.json()["token"]})
    assert again.status_code == 200
    assert world.c.post(url, {"purpose": "nope", "subject": "x"}).status_code == 400


@pytest.mark.sweep
def test_localhost_links_finds_only_links_to_this_computer():
    from core.mail.compose_views import localhost_links

    html = (
        '<a href="http://localhost:8000/t/x/?a=1&amp;b=2">portal</a> '
        '<a href="https://scoreboard.example/t/x/">real</a> '
        '<a href="http://localhost.example.org/">not local</a>'
    )
    plain = "Open http://127.0.0.1/t/ or https://app.localhost/x, see http://localhost:8000/t/x/?a=1&b=2"
    assert localhost_links(html, plain) == [
        "http://localhost:8000/t/x/?a=1&b=2",
        "http://127.0.0.1/t/",
        "https://app.localhost/x",
    ]
    assert localhost_links("Write to localhost admins", "", None) == []
