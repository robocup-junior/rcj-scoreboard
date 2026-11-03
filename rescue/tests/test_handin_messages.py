"""U010 + Q13: hand-in messages, the blank rule and the on-time version kept at the first late
save."""

import os
from datetime import timedelta

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, DocumentFile, TeamDocument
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
    return DocumentConfig.objects.get(league=team.league, kind=kind)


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
            "kind": kind,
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
    assert "Submissions closed on 2020-01-02 12:00 (Asia/Tokyo)" in html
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


def test_the_first_late_save_keeps_the_on_time_answers_and_files(client, team):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("ontime.pdf", b"on time")})
    on_time_name = DocumentFile.objects.get().file.name
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf("late.pdf", b"late")})
    document = _document(team)
    assert document.late
    snapshot = document.on_time_snapshot
    assert [f["original_name"] for f in snapshot["files"]] == ["ontime.pdf"]
    assert snapshot["files"][0]["name"] == on_time_name
    assert snapshot["deadline"] and snapshot["submitted_at"]
    # The live file is the late one; the on-time file is still in storage.
    live = DocumentFile.objects.get()
    assert live.original_name == "late.pdf" and live.file.name != on_time_name
    assert os.path.exists(os.path.join(live.file.storage.location, on_time_name))


def test_the_snapshot_keeps_text_answers(client, team):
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
    assert document.on_time_snapshot["answers"] == {"electrical": "<p>v1</p>"}


def test_a_second_late_save_keeps_the_first_snapshot_and_frees_other_files(
    client, team, django_capture_on_commit_callbacks
):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("ontime.pdf", b"on time")})
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf("late1.pdf", b"one")})
    late1 = DocumentFile.objects.get().file.name
    with django_capture_on_commit_callbacks(execute=True):
        client.post(_url(team), {"file": _pdf("late2.pdf", b"two")})
    document = _document(team)
    assert document.on_time_snapshot["files"][0]["original_name"] == "ontime.pdf"
    root = DocumentFile.objects.get().file.storage.location
    assert not os.path.exists(os.path.join(root, late1))  # not in the snapshot: replaced as before
    assert os.path.exists(os.path.join(root, document.on_time_snapshot["files"][0]["name"]))


def test_no_snapshot_without_an_on_time_hand_in(client, team):
    _late_config(team)
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf()})
    document = _document(team)
    assert document.late and document.on_time_snapshot is None


def test_an_on_time_save_makes_no_snapshot(client, team):
    _late_config(team)
    client.post(_url(team), {"file": _pdf()})
    client.post(_url(team), {"file": _pdf("b.pdf", b"b")})
    assert _document(team).on_time_snapshot is None


def test_a_staff_edit_after_the_deadline_makes_no_snapshot(client, team):
    _late_config(team)
    client.post(_url(team), {"file": _pdf()})
    _pass_the_deadline(team)
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=team.league.tournament, role="host")
    client.force_login(host)
    token = "account"
    url = reverse(
        "materials:team_material",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": token,
            "kind": "poster",
        },
    )
    client.post(url, {"file": _pdf("host.pdf", b"host")})
    document = _document(team)
    assert not document.late and document.on_time_snapshot is None


def test_deleting_the_document_removes_the_kept_files(
    client, team, django_capture_on_commit_callbacks
):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("ontime.pdf", b"on time")})
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf("late.pdf", b"late")})
    document = _document(team)
    root = DocumentFile.objects.get().file.storage.location
    kept = os.path.join(root, document.on_time_snapshot["files"][0]["name"])
    assert os.path.exists(kept)
    with django_capture_on_commit_callbacks(execute=True):
        document.delete()
    assert not os.path.exists(kept)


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
            "kind": kind,
            **extra,
        },
    )


def test_review_and_hub_show_both_versions(client, team, reviewed):
    _late_config(team)
    client.post(_url(team), {"file": _pdf("ontime.pdf", b"on time")})
    _pass_the_deadline(team)
    client.post(_url(team), {"file": _pdf("late.pdf", b"late")})
    live = DocumentFile.objects.get()
    client.force_login(reviewed)
    page = client.get(_review_url(team, "team", team_pk=team.pk)).content.decode()
    assert "Latest (late)" in page
    assert "On-time version (as of" in page and "Asia/Tokyo" in page
    assert "ontime.pdf" in page and "late.pdf" in page
    file_url = _review_url(team, "file", team_pk=team.pk, file_pk=live.pk)
    assert f"{file_url}?on_time=1" in page
    # The live link serves the late file, the on_time link the kept one.
    assert b"late" in b"".join(client.get(file_url).streaming_content)
    kept = b"".join(client.get(f"{file_url}?on_time=1").streaming_content)
    assert kept.endswith(b"on time")
    hub = client.get(reverse("materials:hub", kwargs={"slug": team.league.tournament.slug}))
    html = hub.content.decode()
    assert "1 late" in html and "1 with an on-time version" in html


def test_review_without_a_snapshot_shows_one_version(client, team, reviewed):
    _late_config(team)
    client.post(_url(team), {"file": _pdf()})
    client.force_login(reviewed)
    page = client.get(_review_url(team, "team", team_pk=team.pk)).content.decode()
    assert "On-time version" not in page and "Latest (late)" not in page
    live = DocumentFile.objects.get()
    response = client.get(
        _review_url(team, "file", team_pk=team.pk, file_pk=live.pk) + "?on_time=1"
    )
    assert response.status_code == 404
