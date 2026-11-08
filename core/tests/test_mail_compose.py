"""P-M15': the Send a mail screen: template picker, tree rule, recipients, four buttons, drafts."""

import datetime as dt
import json

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.audience import to_values
from core.mail_models import Mailing, MailTemplate, OutboundEmail
from core.models import TeamContact, TournamentMembership
from core.notifications import outbox
from core.tests.factories import (
    LeagueFactory,
    MailTemplateFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from documents.tests.factories import SubmissionFactory, TeamPortalFactory, seed_item
from soccer.models import RefereeLeagueEligibility
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client):
    t = TournamentFactory(timezone="Europe/Berlin")
    se = LeagueFactory(tournament=t, abbrev="SE", league_type="soccer")
    rl = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    poster, _ = seed_item(se, "poster")
    done, gap = TeamFactory(league=se, name="Done"), TeamFactory(league=se, name="Gap")
    rescuers = TeamFactory(league=rl, name="Rescuers")
    for team in (done, gap, rescuers):
        TeamContact.objects.create(team=team, email=f"m{team.pk}@x.test", kind="mentor")
    TeamContact.objects.create(team=gap, email="mem@x.test", kind="member")
    SubmissionFactory(
        portal=TeamPortalFactory(team=done), document=poster, submitted_at=timezone.now()
    )
    ref = RefereeFactory(tournament=t, login_email="ref@x.test")
    RefereeLeagueEligibility.objects.create(referee=ref, league=se)
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=t, role="host")
    client.force_login(host)
    return type(
        "W",
        (),
        dict(
            t=t,
            se=se,
            rl=rl,
            done=done,
            gap=gap,
            rescuers=rescuers,
            host=host,
            poster=poster,
            c=client,
        ),
    )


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
        "audience": to_values(audience),
        "handin": "missing",
        "items": ["Poster"],
        "teams_shown": "1",
        "teams": [w.gap.pk],
        "action": "send_now",
    }
    return data | extra


def test_the_screen_has_the_picker_the_tree_the_filter_and_the_four_buttons(world):
    MailTemplateFactory(tournament=world.t, name="Welcome desk", purpose="")
    # A transactional test elsewhere may have flushed the migration-seeded system templates.
    MailTemplateFactory(tournament=None, name="System one", is_system=True, purpose="")
    html = world.c.get(_url(world)).content.decode()
    for text in (
        "Template",
        "Saved texts",
        "Your templates",
        "System templates",
        "Save as template…",
        "Manage templates",
        "Who gets it",
        "Additionally include these people",
        "Still has to hand in",
        "Send now",
        "Send to these recipients at…",
        "Send to everyone who matches at…",
        "Save as draft",
        "Soccer teams",
        "Soccer referees",
        "General volunteers",
    ):
        assert text in html, text
    assert html.index("Saved texts") < html.index("Your templates") < html.index("System templates")


def test_entry_points_prefill_the_rule(world):
    reminder = world.c.get(_url(world), {"purpose": "handin_reminder", "league": world.se.pk})
    rule = json.loads(reminder.context["rule_json"])
    assert rule["handin"] == "missing" and rule["audience"]["sections"][0]["leagues"] == [
        world.se.pk
    ]
    assert reminder.context["form"].initial["purpose"] == "handin_reminder"
    link = world.c.get(
        _url(world), {"purpose": "handin_link", "league": world.se.pk, "teams": [world.gap.pk]}
    )
    rule = json.loads(link.context["rule_json"])
    assert rule["handin"] == "any" and rule["audience"]["sections"][0]["teams"] == [world.gap.pk]


def test_the_recipients_block_lists_matching_teams_and_counts_the_unticked(world):
    url = reverse("tournament:mail_recipients", kwargs={"slug": world.t.slug})
    data = {"audience": _form(world)["audience"], "handin": "any"}
    html = world.c.post(url, data).content.decode()
    assert "2 teams match" in html and "3 addresses" in html and "Done" in html and "Gap" in html
    html = world.c.post(url, {**data, "excluded": [world.done.pk]}).content.decode()
    assert "1 unticked" in html and "2 addresses" in html
    html = world.c.post(url, {**data, "handin": "missing", "items": ["Poster"]}).content.decode()
    assert (
        "1 team matches" in html
        and "Missing items" in html
        and "Poster" in html
        and "Done" not in html
    )
    other = {"sections": [{"kind": "referees", "discipline": "soccer", "all": True}], "people": []}
    assert (
        "Referees (1)"
        in world.c.post(url, {"audience": to_values(other), "handin": "any"}).content.decode()
    )


def test_send_now_reaches_the_ticked_teams_and_the_other_people(world):
    audience = _audience(world)
    audience["sections"].append({"kind": "referees", "discipline": "soccer", "all": True})
    data = _form(
        world, audience=to_values(audience), handin="any", teams=[world.done.pk, world.gap.pk]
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


def test_an_unticked_team_is_left_out(world):
    data = _form(world, handin="any", teams=[world.gap.pk])  # Done is not ticked
    data["confirm_recipients"] = "2"
    world.c.post(_url(world), data)
    assert {r.team_id for r in OutboundEmail.objects.all()} == {world.gap.pk}


def test_a_scheduled_send_asks_naming_the_button_then_queues_a_fixed_list(world):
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
    assert not Mailing.objects.exists() and not mail.outbox
    data["confirm_recipients"] = confirm.context["recipient_count"]
    world.c.post(_url(world), data)
    mailing = Mailing.objects.get()
    assert mailing.status == "scheduled" and mailing.fixed and len(mailing.fixed_recipients) == 3
    assert not mail.outbox


def test_a_time_in_the_past_or_none_is_refused(world):
    for value in ("", "2001-01-01T10:00"):
        data = _form(world, action="send_fixed", send_at_fixed=value, handin="any")
        assert world.c.post(_url(world), data).status_code == 400
    assert not Mailing.objects.exists()


def test_a_rule_send_is_worked_out_again_at_the_time(world):
    when = (timezone.now() + dt.timedelta(hours=2)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M")
    data = _form(world, action="send_rule", send_at_rule=when, teams=[world.gap.pk])
    confirm = world.c.post(_url(world), data)
    assert "worked out again at that time" in confirm.content.decode()
    data["confirm_recipients"] = confirm.context["recipient_count"]
    world.c.post(_url(world), data)
    mailing = Mailing.objects.get()
    assert not mailing.fixed and mailing.recipient_rule["handin"] == "missing"
    assert mailing.recipient_rule["scope"]["referees"] is True
    assert "Gap" not in mailing.who and "SE" in mailing.who
    # Gap hands in before the time: the list is checked again and Gap is left out
    SubmissionFactory(
        portal=TeamPortalFactory(team=world.gap),
        document=world.poster,
        submitted_at=timezone.now(),
    )
    mailing.send_at = timezone.now() - dt.timedelta(minutes=1)
    mailing.save()
    assert outbox.expand_due_mailings(timezone.now()) == 0
    mailing.refresh_from_db()
    assert mailing.status == "sent"


def test_save_as_draft_lists_it_and_open_and_send_reuse_the_same_row(world):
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
    send = _form(world, draft=draft.pk, handin="any", teams=[world.gap.pk])
    send["confirm_recipients"] = "2"
    world.c.post(_url(world), send)
    assert Mailing.objects.count() == 1 and Mailing.objects.get().status == "sent"


def test_a_post_without_who_is_refused_and_the_older_team_list_still_works(world):
    data = _form(world, audience=[], handin="any")
    data["teams"] = []
    assert world.c.post(_url(world), data).status_code == 400  # nobody
    legacy = {"subject": "Hi", "html_body": "<p>x</p>", "teams": [world.gap.pk]}
    legacy_confirm = world.c.post(_url(world), legacy)
    assert legacy_confirm.status_code == 302 or legacy_confirm.status_code == 200
    assert world.c.post(_url(world), {"subject": "Hi", "html_body": "<p>x</p>"}).status_code == 400


def test_a_committee_without_referee_rights_cannot_reach_referees_or_people(world):
    from core.mail_recipients import evaluate

    rule = {
        "audience": {
            "sections": [{"kind": "referees", "discipline": "soccer", "all": True}],
            "people": [world.host.pk],
        },
        "scope": {"leagues": [world.se.pk], "referees": False, "people": False},
    }
    assert len(evaluate(rule, tournament=world.t)) == 0
    rule["scope"]["referees"] = True
    assert len(evaluate(rule, tournament=world.t)) == 1


def test_save_as_the_saved_text_writes_the_purpose_row_back(world):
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
    assert world.c.post(url, {"purpose": "nope", "subject": "x"}).status_code == 400


# -- the shared audience tree (P-M15b) --------------------------------------------------------


def test_compose_renders_the_same_tree_markup_as_the_event_form(world):
    compose = world.c.get(_url(world)).content.decode()
    event = world.c.get(
        reverse("tournament:team_event_create", kwargs={"slug": world.t.slug})
    ).content.decode()
    for marker in ("data-audience-tree", 'data-mode="full"', "data-aud-live", "data-aud-people"):
        assert marker in compose and marker in event, marker
    # The old compose-only tree and its hidden JSON field are gone.
    assert 'id="audience-tree"' not in compose and 'id="audience-json"' not in compose


def test_the_old_tree_helper_is_gone():
    import core.mail_recipients as module

    assert not hasattr(module, "audience_tree")


def test_a_draft_saved_before_the_swap_opens_with_the_same_ticks(world):
    # What the old script compiled: sections with an empty teams list and people, no keys of
    # the shared shape (everyone, disciplines).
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
    from core.mail_recipients import evaluate, rule_from_post

    class Post(dict):
        def getlist(self, key):
            return self.get(key, [])

    again = rule_from_post(Post(audience=sorted(ticked)), world.t)["audience"]
    before = evaluate({"audience": old}, tournament=world.t)
    after = evaluate({"audience": again}, tournament=world.t)
    assert {h.team.pk for h in before.teams} == {h.team.pk for h in after.teams}
    assert before.counts == after.counts


def test_the_tree_posts_members_and_mentors_and_the_list_follows(world):
    url = reverse("tournament:mail_recipients", kwargs={"slug": world.t.slug})
    both = world.c.post(url, {"audience": ["s:teams:soccer", "c:soccer:member", "c:soccer:mentor"]})
    only_mentors = world.c.post(url, {"audience": ["s:teams:soccer", "c:soccer:mentor"]})
    assert "3 addresses" in both.content.decode()
    assert "2 addresses" in only_mentors.content.decode()


def test_the_hand_in_filter_only_narrows_teams(world):
    url = reverse("tournament:mail_recipients", kwargs={"slug": world.t.slug})
    html = world.c.post(
        url,
        {
            "audience": ["s:teams:soccer", "s:referees:soccer"],
            "handin": "missing",
            "items": ["Poster"],
        },
    ).content.decode()
    assert "1 team matches" in html and "Referees (1)" in html


def test_the_tree_offers_a_committee_only_what_it_may_mail(world):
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
