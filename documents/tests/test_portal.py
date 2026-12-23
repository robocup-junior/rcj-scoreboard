"""The team portal has no private link: a signed-in contact of the team opens it, staff open it with
View as team, an anonymous visitor is sent to the sign-in, everyone else gets a 404."""

import datetime
import json
from urllib.parse import quote, urlparse

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.ical import links
from core.models import League, NotificationSettings, RoleAssignment
from core.roles import REVIEWER_ROLES, Sport
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    add_member,
    add_staff,
    make_rescue_league,
)
from core.views.auth import SESSION_NEXT_KEY
from documents.answers_view import _other_answers
from documents.blocks import render_blocks
from documents.models import Document, Submission, SubmissionImage
from documents.portal import back_label, can_view_as_team, portal_url
from documents.tests.factories import (
    REQUIRED_TEXT_QUESTION,
    CabinetFileFactory,
    DocumentFactory,
    png_upload,
    portal_answer,
    portal_home_url,
    team_contact,
    team_document_url,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(
        league=team.league,
        blocks=[{"block_id": "b1", "title": "Robot", "questions": [REQUIRED_TEXT_QUESTION]}],
    )
    return team


world = module_world(build)


@pytest.fixture
def team(world):
    return world


def _pages(team):
    """Every portal page of ``team``, by name."""
    tournament = team.league.tournament
    document = Document.objects.get(league=team.league)
    file = CabinetFileFactory(tournament=tournament, team=team)
    base = {"slug": tournament.slug, "team_pk": team.pk}
    return {
        "home": portal_home_url(tournament, team),
        "calendar": reverse("portal:calendar", kwargs=base),
        "document": team_document_url(tournament, team, document),
        "upload_image": team_document_url(tournament, team, document, "document_upload_image"),
        "answer": team_document_url(tournament, team, document, "answer"),
        "answer_file": team_document_url(tournament, team, document, "answer_file"),
        "answer_file_remove": team_document_url(tournament, team, document, "answer_file_remove"),
        "submit": team_document_url(tournament, team, document, "submit"),
        "documents": reverse("portal:documents", kwargs=base),
        "files": reverse("portal:files", kwargs=base),
        "calendar_data": reverse("portal:calendar_data", kwargs=base),
        "cabinet_file": reverse("portal:cabinet_file", kwargs={**base, "file_pk": file.pk}),
    }


def test_an_anonymous_visitor_is_sent_to_the_sign_in_and_cannot_tell_what_exists(client, team):
    for name, url in _pages(team).items():
        resp = client.get(url)
        assert resp.status_code == 302, name
        assert resp["Location"] == f"{reverse('accounts:login')}?next={quote(url, safe='/')}", name
    # A write is sent to the sign-in too, and changes nothing.
    assert client.post(_pages(team)["document"], {"q_text": "hi"}).status_code == 302
    assert not Submission.objects.exists()

    existing = portal_url(team)
    missing = existing.replace(f"/team/{team.pk}/", "/team/999999999/")
    gone_tournament = existing.replace(team.league.tournament.slug, "no-such-tournament")
    for url in (missing, gone_tournament):
        resp = client.get(url)
        assert resp.status_code == 302
        assert resp["Location"] == f"{reverse('accounts:login')}?next={quote(url, safe='/')}"

    client.post(reverse("accounts:login"), {"email": "x@example.org", "next": portal_url(team)})
    assert client.session.get(SESSION_NEXT_KEY) == portal_url(team)


def test_a_contact_uses_the_portal_pages_images_hand_ins_and_the_calendar_link(
    client, team, tmp_path, settings
):
    """The contact's whole portal visit on one team: slow because each step is a request on the
    same team, and they share its document, images and files."""
    settings.MEDIA_ROOT = tmp_path
    tournament = team.league.tournament
    contact = team_contact(team)
    client.force_login(contact)
    pages = _pages(team)

    resp = client.get(portal_url(team))
    assert resp.status_code == 200 and b"Alpha" in resp.content
    assert b"Private team portal" not in resp.content, "it opens even on a private tournament"
    for name, url in pages.items():
        if name in (
            "calendar",
            "upload_image",
            "answer",
            "answer_file",
            "answer_file_remove",
            "submit",
        ):
            continue  # POST-only
        response = client.get(url)
        assert response.status_code == 200, name
        if response.streaming:
            b"".join(response.streaming_content)

    html = client.get(portal_url(team)).content.decode()
    assert f'"data": "{pages["calendar_data"]}"' in html
    assert html.index('id="portal-calendar"') < html.index('id="portal-stay-up-to-date"')
    assert "Add your schedule to your calendar" in html and "Create calendar link" in html
    assert "← Your teams" in html
    assert "/schedule/" not in html
    assert client.get(portal_url(team) + "schedule/").status_code == 404

    docs = client.get(pages["documents"]).content.decode()
    assert Document.objects.get(league=team.league).name in docs
    own = CabinetFileFactory(tournament=tournament, team=team, original_name="own.pdf")
    other = CabinetFileFactory(
        tournament=tournament, team=TeamFactory(league=team.league), original_name="other.pdf"
    )
    base = {"slug": tournament.slug, "team_pk": team.pk}
    html = client.get(reverse("portal:files", kwargs=base)).content.decode()
    assert "own.pdf" in html and "other.pdf" not in html
    ok = client.get(reverse("portal:cabinet_file", kwargs={**base, "file_pk": own.pk}))
    assert ok.status_code == 200
    b"".join(ok.streaming_content)
    refused = client.get(reverse("portal:cabinet_file", kwargs={**base, "file_pk": other.pk}))
    assert refused.status_code == 404, "the cabinet lists only what the team can see"

    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    home = portal_url(team)
    toggle = reverse("tournament:my_notifications", kwargs={"slug": tournament.slug})
    resp = client.post(toggle, {"action": "on", "next": home}, follow=True)
    assert resp.redirect_chain[-1][0] == home and "Schedule emails on" in resp.content.decode()
    resp = client.post(toggle, {"action": "off", "next": home}, follow=True)
    assert "Email me reminders" in resp.content.decode()

    assert client.post(pages["calendar"], {"action": "create"}).status_code == 302
    link = links.active_link(tournament, "team", team=team)
    assert link is not None
    html = client.get(portal_url(team)).content.decode()
    assert link.token in html and "Open in calendar app" in html
    client.post(pages["calendar"], {"action": "revoke"})
    assert links.active_link(tournament, "team", team=team) is not None, "a contact cannot revoke"
    client.force_login(add_member(tournament, "host"))
    html = client.get(portal_url(team)).content.decode()
    assert "Open in calendar app" in html and "Make a new link" in html
    assert "Email me reminders" not in html, "staff viewing as the team see no reminder switch"
    assert client.post(pages["calendar"], {"action": "revoke"}).status_code == 302
    assert links.active_link(tournament, "team", team=team) is None
    client.force_login(contact)

    resp = client.post(pages["upload_image"], {"question_id": "q_text", "file": png_upload()})
    assert resp.status_code == 200
    image_url = resp.json()["url"]
    assert str(team.pk) not in urlparse(image_url).path.strip("/").split("/")
    served = Client().get(image_url)  # the key is the capability: no sign-in
    assert served.status_code == 200
    b"".join(served.streaming_content)
    html = f'<p><img src="{image_url}"></p>'
    assert portal_answer(client, pages["answer"], "q_text", html).status_code == 200
    submission = Submission.objects.get(team=team)
    assert "<img" in submission.answers["q_text"]
    check = client.post(
        pages["submit"], json.dumps({"check": True}), content_type="application/json"
    )
    assert check.json()["missing"] == [], "an image-only answer counts as answered"

    document = Document.objects.get(league=team.league)
    document.default_deadline = timezone.now() - datetime.timedelta(days=1)
    document.late_policy = "closed"
    document.save()
    images = SubmissionImage.objects.count()
    resp = client.post(pages["upload_image"], {"question_id": "q_text", "file": png_upload()})
    assert resp.status_code == 409 and SubmissionImage.objects.count() == images
    body = json.dumps({"question_id": "q_text", "value": "Must not save"})
    resp = client.post(pages["answer"], body, content_type="application/json")
    assert resp.status_code == 409, "a contact has no deadline bypass"
    assert not RoleAssignment.objects.filter(person__user=contact).exists()
    assert (
        client.get(reverse("cabinet:browse", kwargs={"slug": tournament.slug})).status_code == 403
    )

    document.default_deadline = None
    document.late_policy = "accept_late"
    document.blocks = [
        {
            "block_id": "b1",
            "title": "Robot",
            "questions": [
                {
                    "question_id": "q_pdf",
                    "type": "file",
                    "formats": ["pdf"],
                    "title": "PDF",
                    "required": True,
                }
            ],
        }
    ]
    document.save()
    pdf = SimpleUploadedFile("t.pdf", b"%PDF-1.4 x", content_type="application/pdf")
    uploaded = client.post(pages["answer_file"], {"question_id": "q_pdf", "file": pdf})
    submitted = client.post(pages["submit"], "{}", content_type="application/json")
    assert uploaded.status_code == 200 and submitted.status_code == 200
    submission = Submission.objects.get(team=team)
    assert submission.files.count() == 1
    assert submission.versions.order_by("pk").last().saved_by is None, (
        "a contact's save has no staff name"
    )

    link = {"question_id": "q_link", "type": "url", "title": "Video"}
    document.blocks = [{"block_id": "b1", "title": "Robot", "questions": [link]}]
    document.save(update_fields=["blocks"])
    raw = "https://example.org/<script>alert(1)</script>"
    url = team_document_url(tournament, team, document, "answer")
    assert portal_answer(client, url, "q_link", raw).status_code == 200
    # The organizer turns the question into rich text; the team then submits unchanged.
    document.blocks = [
        {"block_id": "b1", "title": "Robot", "questions": [{**link, "type": "input"}]}
    ]
    document.save(update_fields=["blocks"])
    submit_url = team_document_url(tournament, team, document, "submit")
    response = client.post(submit_url, json.dumps({}), content_type="application/json")
    assert response.status_code == 200
    submission = Submission.objects.get(team=team, document=document)
    version = submission.submitted_version()
    (shown,) = render_blocks(document, submission, version)[0]["questions"]
    assert "<script" not in shown["answer"]
    (draft,) = render_blocks(document, submission)[0]["questions"]  # the team's own page
    assert "<script" not in draft["answer"]
    (other_answer,) = _other_answers(document, version.answers)
    assert "<script" not in other_answer["value"]

    tournament.is_archived = True
    tournament.archived_at = timezone.now()
    tournament.save()
    versions = submission.versions.count()
    assert client.get(pages["home"]).status_code == 200
    assert client.get(pages["document"]).status_code == 200
    assert client.post(pages["answer"], "{}", content_type="application/json").status_code == 423
    assert client.post(pages["submit"], "{}", content_type="application/json").status_code == 423
    remove = client.post(pages["answer_file_remove"], "{}", content_type="application/json")
    assert remove.status_code == 423
    assert client.post(pages["answer_file"], {}).status_code == 423
    assert client.post(pages["calendar"], {"action": "create"}).status_code == 423
    assert Submission.objects.get(team=team).versions.count() == versions, (
        "an archived one writes nothing"
    )


def test_who_may_open_the_portal_and_view_as_team_and_what_ends_access(client, team):
    tournament = team.league.tournament
    league = team.league
    other = TeamFactory(league=league)
    pages = _pages(other)
    user = team_contact(team)
    client.force_login(user)
    for name, url in pages.items():
        assert client.get(url).status_code == 404, name
    assert client.post(pages["document"], {"q_text": "x"}).status_code == 404
    assert client.post(pages["upload_image"], {}).status_code == 404
    assert not Submission.objects.exists()

    foreign = TeamFactory()
    assert client.get(portal_url(foreign)).status_code == 404
    wrong_slug = portal_url(team).replace(tournament.slug, foreign.league.tournament.slug)
    assert client.get(wrong_slug).status_code == 404

    def staff(role):
        return add_staff(tournament, role)

    assert can_view_as_team(add_member(tournament, "host"), team)
    assert can_view_as_team(UserFactory(is_superuser=True), team)
    assert can_view_as_team(staff("rescue.committee"), team)
    assert not can_view_as_team(staff(REVIEWER_ROLES[Sport.RESCUE]), team)
    assert not can_view_as_team(staff("rescue.judge"), team)
    assert not can_view_as_team(staff("soccer.committee"), team)
    assert not can_view_as_team(UserFactory(), team)
    soccer = TeamFactory(
        league=LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    )
    assert league != soccer.league
    assert can_view_as_team(add_member(tournament, "host"), soccer)

    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    client.force_login(add_member(tournament, "host"))
    host = client.get(url).content.decode()
    assert "View as team" in host
    assert f"{portal_url(team)}?next=" in host
    assert "Copy portal link" not in host and "Regenerate" not in host
    client.force_login(add_staff(tournament, REVIEWER_ROLES[Sport.RESCUE]))
    assert "View as team" not in client.get(url).content.decode()

    slug = tournament.slug
    assert back_label(reverse("tournament:team_list_all", kwargs={"slug": slug})) == "Teams"
    assert back_label(reverse("cabinet:everyone", kwargs={"slug": slug})) == "Cabinet"
    assert back_label(reverse("documents:hub", kwargs={"slug": slug})) == "Documents"
    assert back_label("/nowhere/at/all/") == "the team list"

    own_pages = _pages(team)
    client.force_login(user)
    assert client.get(own_pages["home"]).status_code == 200
    team.contacts.all().delete()
    assert all(client.get(url).status_code == 404 for url in own_pages.values())
    team.contacts.create(email=user.email)
    assert client.get(own_pages["home"]).status_code == 200
    user.is_active = False
    user.save()
    assert client.get(own_pages["home"]).status_code == 302  # signed out: sent to the sign-in
