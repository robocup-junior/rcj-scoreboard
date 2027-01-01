"""An account's one profile: the same in every region, with the name the account carries."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.tests.factories import UserFactory
from regional.forms.founding import ProfileForm
from regional.models import Member, Profile, Region
from regional.profiles import PICTURE_MAX_BYTES
from regional.tests.factories import MemberFactory, RegionFactory, SeatFactory

pytestmark = pytest.mark.django_db

PERSON = {
    "first_name": "Ada",
    "last_name": "Lovelace",
    "affiliation": "A club",
    "bio": "",
    "contact": "ada@club.example",
}


def _image(image_format: str = "PNG") -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(data, image_format)
    return data.getvalue()


def test_one_profile_serves_every_region_the_account_has_a_part_in(client, user):
    MemberFactory(user=user, name="Old Name", affiliation="A school")
    MemberFactory(user=user)
    client.force_login(user)

    client.post(reverse("regional:profile"), PERSON)

    shown = {(member.name, member.affiliation) for member in Member.objects.filter(user=user)}
    assert shown == {("Ada Lovelace", "A club")}
    assert Profile.objects.filter(user=user).count() == 1


@pytest.mark.parametrize(
    ("first_name", "last_name", "name"),
    [("Ada", "Lovelace", "Ada Lovelace"), ("Ada", "", "Ada"), ("", "", "ada.l")],
)
def test_a_member_is_named_by_the_account_or_else_by_its_address(first_name, last_name, name):
    user = UserFactory(email="ada.l@example.org", first_name=first_name, last_name=last_name)

    member = Member.objects.create(region=RegionFactory(), user=user)

    assert (member.name, member.affiliation, member.picture) == (name, "", None)


def test_joining_a_second_region_rewrites_the_one_profile(client, user):
    first = MemberFactory(user=user, name="Old Name")
    second = RegionFactory(state=Region.State.FOUNDING)
    client.force_login(user)

    client.post(reverse("regional:join", args=[second.slug]), {**PERSON, "contact_public": "on"})

    first.refresh_from_db()
    joined = Member.objects.get(region=second, user=user)
    assert (first.name, first.contact, first.contact_public) == (
        "Ada Lovelace",
        "ada@club.example",
        False,
    )
    assert (joined.contact, joined.contact_public) == ("ada@club.example", True)


def test_each_region_decides_on_its_own_whether_the_contact_line_is_public(client, user):
    here, there = MemberFactory(user=user), MemberFactory(user=user)
    client.force_login(user)

    client.post(
        reverse("regional:contact_public", args=[here.region.slug]),
        {"contact_public": "on", "token": here.updated_at.isoformat()},
    )

    here.refresh_from_db()
    there.refresh_from_db()
    assert (here.contact_public, there.contact_public) == (True, False)


@pytest.mark.parametrize(
    ("name", "content", "valid"),
    [
        ("me.png", _image(), True),
        ("me.jpeg", _image("JPEG"), True),
        ("me.jpg", _image(), False),
        ("me.gif", _image("GIF"), False),
        ("me.png", b"<html>", False),
        ("me.png", _image() + b"\0" * PICTURE_MAX_BYTES, False),
    ],
)
def test_a_picture_must_be_a_small_jpeg_png_or_webp(user, name, content, valid):
    picture = SimpleUploadedFile(name, content)

    form = ProfileForm(PERSON, {"picture": picture}, user=user)

    assert form.is_valid() is valid


def test_a_new_picture_replaces_the_old_file_and_removing_leaves_none(
    client, user, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = tmp_path
    client.force_login(user)
    url = reverse("regional:profile")

    def post(**more):
        with django_capture_on_commit_callbacks(execute=True):
            client.post(url, {**PERSON, **more})
        return [path.name for path in tmp_path.rglob("*") if path.is_file()]

    first = post(picture=SimpleUploadedFile("me.png", _image()))
    second = post(picture=SimpleUploadedFile("me.png", _image()))
    shown = client.get(reverse("regional:profile_picture"))
    b"".join(shown.streaming_content)  # reading the served file to its end closes it
    none = post(remove_picture="on")

    assert len(first) == len(second) == 1
    assert first != second
    assert (shown.status_code, shown["Content-Type"]) == (200, "image/png")
    assert none == []
    assert not Profile.objects.get(user=user).picture


@pytest.mark.parametrize(("on_the_board", "status"), [(True, 200), (False, 404)])
def test_the_public_sees_only_the_pictures_of_people_with_a_public_part(
    client, settings, tmp_path, on_the_board, status
):
    settings.MEDIA_ROOT = tmp_path
    member = MemberFactory(region=RegionFactory(state=Region.State.ACCREDITED))
    member.profile.picture.save("me.png", SimpleUploadedFile("me.png", _image()))
    if on_the_board:
        SeatFactory(member=member)

    response = client.get(reverse("regional:member_picture", args=[member.region.slug, member.pk]))
    if response.streaming:
        b"".join(response.streaming_content)  # reading the served file to its end closes it

    assert response.status_code == status
