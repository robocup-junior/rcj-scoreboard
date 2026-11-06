"""U010 + C-MAT-1: hand-in messages, the blank rule and every saved version kept."""

import os
from datetime import timedelta

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, DocumentFile, TeamDocument, TeamDocumentVersion
from rescue.materials import ensure_soccer_materials
from rescue.portal import get_or_create_team_profile

pytestmark = pytest.mark.django_db

EN = "\u2013"


@pytest.fixture(autouse=True)
def _media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def team():
    tournament = TournamentFactory(timezone="Asia/Tokyo")
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    ensure_soccer_materials(league)
    return TeamFactory(league=league)


def _config(team, kind="poster"):
    return DocumentConfig.objects.get(league=team.league, template_key=kind)


def _set(team, kind="poster", **fields):
    config = _config(team, kind)
    for name, value in fields.items():
        setattr(config, name, value)
    config.save()
    return config


def _url(team, kind="poster"):
    token = get_or_create_team_profile(team).access_token
    return reverse(
        "materials:team_material",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": token,
            "item": _config(team, kind).pk,
        },
    )


def _last_message(response):
    return [str(m) for m in get_messages(response.wsgi_request)][-1]


def _pdf(name="a.pdf", body=b"first"):
    return SimpleUploadedFile(name, b"%PDF-1.4 " + body, content_type="application/pdf")


def _document(team, kind="poster"):
    return TeamDocument.objects.get(config=_config(team, kind))


# --- blank rule ---------------------------------------------------------------------------


def test_a_blank_text_form_is_not_saved(client, team):
    _set(team, "tdp", hand_in="form")
    # An empty rich-text editor still posts its wrapper tag.
    response = client.post(_url(team, "tdp"), {"electrical": "<p><br></p>", "software": "  "})
    assert response.status_code == 302
    assert _last_message(response) == f"Nothing entered yet {EN} this hand-in is still missing."
    document = _document(team, "tdp")
    assert document.submitted_at is None and document.answers == {}


def test_a_blank_form_without_a_file_is_not_saved(client, team):
    _set(team, hand_in="file", file_formats=["pdf"])
    response = client.post(_url(team), {})
    assert _last_message(response).startswith("Nothing entered yet")
    assert _document(team).submitted_at is None


def test_a_file_alone_counts_as_content(client, team):
    _set(team, hand_in="file", file_formats=["pdf"])
    response = client.post(_url(team), {"file": _pdf()})
    assert _last_message(response).startswith(f"Saved {EN}")
    assert _document(team).submitted_at is not None


def test_a_blank_post_keeps_the_earlier_hand_in(client, team):
    _set(team, "tdp", hand_in="form")
    client.post(_url(team, "tdp"), {"electrical": "<p>Board</p>"})
    response = client.post(_url(team, "tdp"), {"electrical": ""})
    assert "earlier hand-in is kept" in _last_message(response)
    assert _document(team, "tdp").answers == {"electrical": "<p>Board</p>"}


def test_a_blank_post_with_an_uploaded_file_already_stored_is_not_blank(client, team):
    _set(team, hand_in="file", file_formats=["pdf"])
    client.post(_url(team), {"file": _pdf()})
    response = client.post(_url(team), {})
    assert _last_message(response).startswith(f"Saved {EN}")


# --- messages -----------------------------------------------------------------------------


def test_saved_before_the_deadline_names_it_in_the_tournament_zone(client, team):
    # 2031-03-04 12:30 UTC is 21:30 in Tokyo.
    deadline = timezone.now().replace(year=2031, month=3, day=4, hour=12, minute=30)
    _set(team, "video", default_deadline=deadline)
    response = client.post(_url(team, "video"), {"link": "https://example.org/v"})
    assert _last_message(response) == (
        f"Saved {EN} changes can be made until 2031-03-04 21:30 (Asia/Tokyo)."
    )


def test_saved_without_a_deadline_makes_no_date_promise(client, team):
    _set(team, "video", default_deadline=None)
    response = client.post(_url(team, "video"), {"link": "https://example.org/v"})
    assert _last_message(response) == f"Saved {EN} changes can still be made."


def test_saved_after_the_deadline_is_marked_late(client, team):
    _set(
        team,
        "video",
        default_deadline=timezone.now() - timedelta(hours=1),
        late_policy="accept_late",
    )
    response = client.post(_url(team, "video"), {"link": "https://example.org/v"})
    assert _last_message(response) == f"Saved after the deadline {EN} marked as late."


def test_a_closed_form_is_read_only_and_says_when_it_closed(client, team):
    deadline = timezone.now().replace(year=2020, month=1, day=2, hour=3, minute=0)
    _set(team, "video", default_deadline=deadline, late_policy="closed")
    html = client.get(_url(team, "video")).content.decode()
    assert "Submissions closed on" in html and "Thu 2 Jan 12:00 Asia/Tokyo" in html
    assert 'name="link"' not in html


# --- the on-time version ------------------------------------------------------------------


def _late_config(team, **extra):
    return _set(
        team,
        default_deadline=timezone.now() + timedelta(days=1),
        late_policy="accept_late",
        hand_in="file",
        file_formats=["pdf"],
        **extra,
    )


def _pass_the_deadline(team):
    _set(team, default_deadline=timezone.now() - timedelta(hours=1))


def _versions(team, kind="poster"):
    return list(reversed(_document(team, kind).versions.all()))  # oldest first


def test_every_save_keeps_a_version_with_answers_and_files(client, team):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("one.pdf", b"one")})
    first_name = DocumentFile.objects.get().file.name
    client.post(_url(team), {"file": _pdf("two.pdf", b"two")})
    one, two = _versions(team)
    assert [f["original_name"] for f in one.files] == ["one.pdf"]
    assert one.files[0]["name"] == first_name
    assert [f["original_name"] for f in two.files] == ["two.pdf"]
    assert not one.late and not two.late and one.saved_by is None
    # The replaced file is still in storage: version one refers to it.
    live = DocumentFile.objects.get()
    assert os.path.exists(os.path.join(live.file.storage.location, first_name))


def test_a_version_keeps_text_answers(client, team):
    _set(
        team,
        "tdp",
        hand_in="form",
        default_deadline=timezone.now() + timedelta(days=1),
        late_policy="accept_late",
    )
    client.post(_url(team, "tdp"), {"electrical": "<p>v1</p>"})
    _set(team, "tdp", default_deadline=timezone.now() - timedelta(hours=1))
    client.post(_url(team, "tdp"), {"electrical": "<p>v2</p>"})
    document = _document(team, "tdp")
    assert document.answers == {"electrical": "<p>v2</p>"}
    v1, v2 = _versions(team, "tdp")
    assert v1.answers == {"electrical": "<p>v1</p>"} and not v1.late
    assert v2.answers == {"electrical": "<p>v2</p>"} and v2.late
    assert document.on_time_version() == v1


def test_the_on_time_version_is_the_last_one_before_the_deadline(client, team):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("a.pdf", b"a")})
    client.post(_url(team), {"file": _pdf("b.pdf", b"b")})
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf("c.pdf", b"c")})
    _, b, c = _versions(team)
    assert _document(team).on_time_version() == b and c.late


def test_a_blank_save_makes_no_version(client, team):
    _late_config(team)
    client.post(_url(team), {})
    assert not TeamDocumentVersion.objects.exists()


def test_a_hand_in_from_before_versions_is_kept_at_the_next_save(client, team):
    _late_config(team)
    document = TeamDocument.objects.create(
        profile=get_or_create_team_profile(team),
        config=_config(team),
        answers={"x": "old"},
        submitted_at=timezone.now() - timedelta(hours=2),
    )
    client.post(_url(team), {"file": _pdf("new.pdf", b"new")})
    old, new = _versions(team)
    assert old.answers == {"x": "old"} and new.files
    assert document.versions.count() == 2


def test_a_staff_save_after_the_deadline_is_not_marked_late_but_its_version_is(client, team):
    _late_config(team)
    client.post(_url(team), {"file": _pdf()})
    _pass_the_deadline(team)
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=team.league.tournament, role="host")
    client.force_login(host)
    url = reverse(
        "materials:team_material",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": "account",
            "item": _config(team, "poster").pk,
        },
    )
    client.post(url, {"file": _pdf("host.pdf", b"host")})
    assert not _document(team).late
    first, second = _versions(team)
    assert second.saved_by == host and second.late and not first.late


def test_deleting_the_document_removes_the_kept_files(
    client, team, django_capture_on_commit_callbacks
):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("ontime.pdf", b"on time")})
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf("late.pdf", b"late")})
    document = _document(team)
    root = DocumentFile.objects.get().file.storage.location
    names = [f["name"] for v in document.versions.all() for f in v.files]
    assert len(set(names)) == 2 and all(os.path.exists(os.path.join(root, n)) for n in names)
    with django_capture_on_commit_callbacks(execute=True):
        document.delete()
    assert not any(os.path.exists(os.path.join(root, n)) for n in names)


def test_the_team_page_shows_only_the_latest_version(client, team):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("one.pdf", b"one")})
    client.post(_url(team), {"file": _pdf("two.pdf", b"two")})
    page = client.get(_url(team)).content.decode()
    assert "two.pdf" in page and "one.pdf" not in page and "Versions" not in page


# --- review and hub -----------------------------------------------------------------------


@pytest.fixture
def reviewed(team):
    league = team.league
    reviewer = UserFactory()
    TournamentMembership.objects.create(user=reviewer, tournament=league.tournament, role="host")
    return reviewer


def _review_url(team, page, kind="poster", **extra):
    return reverse(
        f"materials:review_{page}",
        kwargs={
            "slug": team.league.tournament.slug,
            "abbrev": team.league.abbrev,
            "item": _config(team, kind).pk,
            **extra,
        },
    )


def test_review_lists_versions_and_opens_each(client, team, reviewed):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("ontime.pdf", b"on time")})
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf("late.pdf", b"late")})
    live = DocumentFile.objects.get()
    on_time, latest = _versions(team)
    client.force_login(reviewed)
    review = _review_url(team, "team", team_pk=team.pk)
    page = client.get(review).content.decode()
    assert "Latest (late)" in page and "Versions (2)" in page
    assert 'class="table-success"' in page  # the on-time row is highlighted
    assert page.count("On-time version") == 1
    assert f"?version={on_time.pk}" in page and f"?version={latest.pk}" not in page
    opened = client.get(f"{review}?version={on_time.pk}").content.decode()
    assert "Version of" in opened and "ontime.pdf" in opened
    file_url = _review_url(team, "file", team_pk=team.pk, file_pk=live.pk)
    assert f"{file_url}?version={on_time.pk}" in opened
    # The live link serves the late file, the version link the kept one.
    assert b"late" in b"".join(client.get(file_url).streaming_content)
    kept = b"".join(client.get(f"{file_url}?version={on_time.pk}").streaming_content)
    assert kept.endswith(b"on time")
    assert client.get(f"{file_url}?version=999999").status_code == 404
    assert client.get(f"{file_url}?version=x").status_code == 404
    hub = client.get(reverse("materials:hub", kwargs={"slug": team.league.tournament.slug}))
    html = hub.content.decode()
    assert "1 late" in html and "1 with an on-time version" in html


def test_review_with_one_version_has_no_version_list(client, team, reviewed):
    _late_config(team)
    client.post(_url(team), {"file": _pdf()})
    client.force_login(reviewed)
    page = client.get(_review_url(team, "team", team_pk=team.pk)).content.decode()
    assert "Versions (" not in page and "Latest (late)" not in page
