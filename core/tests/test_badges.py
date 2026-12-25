"""Printed badges use exactly the private roster and role labels visible on the source list, plus
the host's other badges; the server draws the picked ones to a PDF."""

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from core.artwork_files import read
from core.badges.pdf import MM
from core.models import BadgeKind, BadgeLayout, CustomBadge
from core.people.service import referee_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
)

SIZE = {
    "badge_width": "90",
    "badge_height": "55",
    "paper_width": "210",
    "paper_height": "297",
    "margin": "10",
}


def faces(response):
    """The badges of a preview without their keys."""
    return [(b.name, b.role, b.group, b.kind) for b in response.context["badges"]]


def pdf_pages(content):
    doc = pdfium.PdfDocument(content)
    return [doc[i] for i in range(len(doc))]


def page_text(page):
    return page.get_textpage().get_text_range()


def one_page_pdf(pages=1):
    out = BytesIO()
    c = Canvas(out, pagesize=(200, 100))
    for _ in range(pages):
        c.setFillColorRGB(0, 0, 1)
        c.rect(0, 0, 200, 100, stroke=0, fill=1)
        c.showPage()
    c.save()
    return out.getvalue()


# -- which badges -------------------------------------------------------------------------


def test_team_badges_follow_the_filter_and_the_readers_contact_access(
    client_for, tournament, league
):
    rescue = LeagueFactory(tournament=tournament, league_type="rescue")
    TeamFactory(league=rescue, name="Red Rescue", mentor_name="Private Name")
    TeamFactory(league=league, name="Blue", mentor_name="Other Name")
    team = TeamFactory(league=league, name="Red", members="private@example.test")
    team.contacts.create(name="Ada", kind="mentor", email="ada@example.test")
    team.contacts.create(name="", kind="member", email="member@example.test")

    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    response = client_for("soccer.committee").get(url, {"badges": 1, "q": "Red"})

    assert faces(response) == [
        ("", "Member", "Red · IR", "participant"),
        ("Ada", "Mentor", "Red · IR", "mentor"),
    ]
    assert b"private@example.test" not in response.content
    assert b"member@example.test" not in response.content
    assert b"Private Name" not in response.content


@pytest.mark.sweep
def test_filtered_people_badges_use_only_the_sports_visible_roles(client_for, tournament):
    person = PersonFactory(
        tournament=tournament, first_name="Lee", disciplines="soccer,rescue", league_type="soccer"
    )
    referee = referee_role(tournament)
    RoleAssignmentFactory(person=person, role=referee)
    other = RoleFactory(tournament=tournament, sport="rescue", name="Field lead")
    RoleAssignmentFactory(person=person, role=other)
    PersonFactory(tournament=tournament, first_name="Lee", status="applied", league_type="soccer")
    PersonFactory(tournament=tournament, first_name="Lee", league_type="rescue")
    PersonFactory(tournament=tournament, first_name="Alex", league_type="soccer")
    CustomBadge.objects.create(tournament=tournament, name="Lee Press", kind="volunteer")

    url = reverse("soccer:people", kwargs={"slug": tournament.slug})
    response = client_for("soccer.committee").get(url, {"q": "Lee", "badges": 1})

    assert faces(response) == [(person.full_name, referee.name, "Soccer", "volunteer")]


# -- the PDF ------------------------------------------------------------------------------


def test_the_pdf_has_only_the_picked_badges_and_asks_for_a_pick_a_size_that_fits_and_access(
    host_client, client_for, tournament, league
):
    team = TeamFactory(league=league, name="Comets")
    eva = team.contacts.create(name="Eva Example", email="eva@example.test")
    team.contacts.create(name="Jo Sample", email="jo@example.test")
    url = reverse("tournament:team_badges_pdf", kwargs={"slug": tournament.slug})

    response = host_client.post(f"{url}?q=Comets", {"picks": f"c{eva.pk}", **SIZE})

    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response["X-Frame-Options"] == "SAMEORIGIN"  # the preview embeds it
    [page] = pdf_pages(response.content)
    text = page_text(page)
    assert "Eva Example" in text
    assert "Jo Sample" not in text
    assert "Comets · IR" in text
    assert "eva@example.test" not in text
    assert client_for("referee").post(url, {"picks": f"c{eva.pk}", **SIZE}).status_code == 403

    person = PersonFactory(tournament=tournament, first_name="Lee")
    url = reverse("tournament:people_badges_pdf", kwargs={"slug": tournament.slug})
    nothing = host_client.post(url, {"picks": "", **SIZE})
    too_big = host_client.post(url, {"picks": f"p{person.pk}", **SIZE, "badge_width": "300"})
    zero = host_client.post(url, {"picks": f"p{person.pk}", **SIZE, "badge_width": "0"})
    one_per_page = host_client.post(
        url, {"picks": f"p{person.pk}", **SIZE, "badge_width": "300", "one_per_page": "on"}
    )
    # The preview leaves the hidden paper fields out of a one-badge-per-page post.
    no_paper = {k: v for k, v in SIZE.items() if k.startswith("badge")}
    single = host_client.post(url, {"picks": f"p{person.pk}", **no_paper, "one_per_page": "on"})

    assert nothing.status_code == too_big.status_code == zero.status_code == 400
    assert b"does not fit" in too_big.content
    assert b"greater than or equal to 25" in zero.content
    assert one_per_page.status_code == single.status_code == 200
    [page] = pdf_pages(one_per_page.content)
    assert page.get_size() == pytest.approx((300 * MM, 55 * MM), abs=0.01)

    # A sport committee prints only its own sport's people.
    soccer = PersonFactory(tournament=tournament, first_name="Sam", league_type="soccer")
    rescue = PersonFactory(tournament=tournament, first_name="Rae", league_type="rescue")
    response = client_for("soccer.committee").post(
        f"{url}?sport=soccer", {"picks": f"p{soccer.pk},p{rescue.pk}", **SIZE}
    )
    text = page_text(pdf_pages(response.content)[0])
    assert soccer.full_name in text
    assert rescue.full_name not in text

    # An archived tournament still prints.
    tournament.is_archived = True
    tournament.save()
    response = host_client.post(url, {"picks": f"p{person.pk}", **SIZE})
    assert response.status_code == 200
    assert person.full_name in page_text(pdf_pages(response.content)[0])


# -- drawing ------------------------------------------------------------------------------


def kind(key, name, colour="", artwork=b""):
    badge_kind = BadgeKind(key=key, name=name, colour=colour)
    if artwork:
        badge_kind.artwork.save("artwork.png", ContentFile(artwork), save=False)
    return badge_kind


# -- setup ----------------------------------------------------------------------------------


def test_the_badge_setup_walks_kinds_artwork_other_badges_the_sample_and_the_layout(
    host_client, tournament, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    slug = {"slug": tournament.slug}
    assert [(k.key, k.built_in) for k in tournament.badge_kinds.order_by("order")] == [
        ("committee", True),
        ("participant", True),
        ("mentor", True),
        ("volunteer", True),
    ], "a new tournament has the four built-in kinds"
    setup = reverse("tournament:badge_setup", kwargs=slug)
    upload = BytesIO(one_page_pdf())
    upload.name = "press.pdf"

    created = host_client.post(
        reverse("tournament:badge_kind_create", kwargs=slug),
        {"name": "Press", "colour": "#FF00FF", "artwork_file": upload},
    )
    press = tournament.badge_kinds.get(name="Press")
    other = host_client.post(
        reverse("tournament:custom_badge_create", kwargs=slug),
        {"name": "Robin", "line1": "Daily News", "line2": "", "kind": press.key},
    )

    assert created.status_code == other.status_code == 302
    assert (press.key, press.colour, press.artwork_name, press.built_in) == (
        "press",
        "#ff00ff",
        "press.pdf",
        False,
    )
    art = Image.open(BytesIO(read(press.artwork)))
    assert art.format == "PNG"
    assert read(press.artwork_original) == upload.getvalue()
    assert art.getpixel((10, 10))[:3] == (0, 0, 255)
    assert tournament.custom_badges.get().kind == "press"
    page = host_client.get(setup)
    assert b"Robin" in page.content and b"press.pdf" in page.content

    # The sample shows one badge per kind.
    sample = host_client.get(reverse("tournament:badge_sample", kwargs=slug))
    text = "".join(page_text(p) for p in pdf_pages(sample.content))
    for name in ("Committee member", "Participant", "Mentor", "Volunteer", "Press"):
        assert name in text

    # Artwork must be one page or an image.
    url = reverse("tournament:badge_kind_create", kwargs=slug)
    two = BytesIO(one_page_pdf(pages=2))
    two.name = "two.pdf"
    notes = BytesIO(b"hello")
    notes.name = "notes.txt"
    first = host_client.post(url, {"name": "A", "artwork_file": two})
    second = host_client.post(url, {"name": "B", "artwork_file": notes})
    assert "Choose a PDF with just one page." in first.context["form"].errors["artwork_file"]
    assert "Choose a PNG, JPEG or PDF file." in second.context["form"].errors["artwork_file"]
    assert not tournament.badge_kinds.filter(name__in=["A", "B"]).exists()

    # A built-in kind can be renamed and recoloured.
    mentor = tournament.badge_kinds.get(key="mentor")
    edit = reverse("tournament:badge_kind_edit", kwargs={**slug, "pk": mentor.pk})
    bad = host_client.post(edit, {"name": "Volunteer", "colour": "green"})
    good = host_client.post(edit, {"name": "Coach", "colour": "#123456"})
    assert set(bad.context["form"].errors) == {"name", "colour"}
    assert good.status_code == 302
    mentor.refresh_from_db()
    assert (mentor.key, mentor.name, mentor.colour) == ("mentor", "Coach", "#123456")

    # Built-in kinds and kinds in use stay.
    spare = BadgeKind.objects.create(tournament=tournament, key="spare", name="Spare", order=10)

    def delete(k):
        return host_client.post(
            reverse("tournament:badge_kind_delete", kwargs={**slug, "pk": k.pk})
        )

    assert "built in" in delete(mentor).context["delete_error"]
    assert "Give them another kind first" in delete(press).context["delete_error"]
    assert delete(spare).status_code == 302
    assert set(tournament.badge_kinds.values_list("key", flat=True)) == {
        "committee",
        "participant",
        "mentor",
        "volunteer",
        "press",
    }

    # Other badges are edited and deleted.
    badge = tournament.custom_badges.get()
    kwargs = {**slug, "pk": badge.pk}
    empty = host_client.post(
        reverse("tournament:custom_badge_edit", kwargs=kwargs),
        {"name": "", "line1": "", "line2": "", "kind": "press"},
    )
    edited = host_client.post(
        reverse("tournament:custom_badge_edit", kwargs=kwargs),
        {"name": "Robin R", "line1": "Mayor", "line2": "", "kind": "committee"},
    )
    badge.refresh_from_db()
    assert empty.status_code == 400
    assert edited.status_code == 302
    assert (badge.name, badge.line1, badge.kind) == ("Robin R", "Mayor", "committee")
    deleted = host_client.post(reverse("tournament:custom_badge_delete", kwargs=kwargs))
    assert deleted.status_code == 302
    assert not CustomBadge.objects.filter(pk=badge.pk).exists()

    # The saved size must fit.
    refused = host_client.post(setup, {**SIZE, "paper_width": "100"})
    zero = host_client.post(setup, {**SIZE, "badge_height": "0"})
    saved = host_client.post(setup, {**SIZE, "paper_width": "100", "one_per_page": "on"})
    assert refused.status_code == zero.status_code == 400
    assert saved.status_code == 302
    layout = BadgeLayout.objects.get(tournament=tournament)
    assert (layout.paper_width, layout.one_per_page) == (100, True)

    # A new kind cannot take a built-in name before the seed is stored.
    tournament.badge_kinds.all().delete()
    refused = host_client.post(
        reverse("tournament:badge_kind_create", kwargs=slug), {"name": "mentor", "colour": ""}
    )
    assert refused.status_code == 400
    assert b"Another kind already has this name." in refused.content
    assert not tournament.badge_kinds.exists()
