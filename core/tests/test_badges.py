"""Printed badges use exactly the private roster and role labels visible on the source list, plus
the host's other badges; the server draws the picked ones to a PDF."""

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from django.urls import reverse
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from core.badges import kinds as badge_kinds
from core.badges.pdf import MM, Sheet, render
from core.models import BadgeKind, BadgeLayout, CustomBadge
from core.people.service import permission_role, referee_role
from core.teams.contact_kinds import rename_kind
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
)
from core.views.badges import Badge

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


SCALE = 8  # pixels per point


def pixels(page):
    return page.render(scale=SCALE).to_pil().convert("RGB")


def at(image, x_mm, y_mm):
    """The pixel ``x_mm`` from the left and ``y_mm`` from the top."""
    return image.getpixel((round(x_mm * MM * SCALE), round(y_mm * MM * SCALE)))


def hex_rgb(colour):
    return tuple(int(colour[i : i + 2], 16) for i in (1, 3, 5))


def close(rgb, colour, tolerance=6):
    return all(abs(a - b) <= tolerance for a, b in zip(rgb, hex_rgb(colour), strict=True))


def png(colour, size=(40, 30)):
    out = BytesIO()
    Image.new("RGB", size, colour).save(out, format="PNG")
    return out.getvalue()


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


def test_old_team_without_contacts_gets_a_mentor_or_write_in_badge(host_client, tournament, league):
    rename_kind(tournament.contact_kinds.get(key="mentor"), "Coach")
    TeamFactory(league=league, name="A", mentor_name="Jo")
    TeamFactory(league=league, name="B")

    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    response = host_client.get(url, {"badges": 1})

    assert faces(response) == [
        ("Jo", "Coach", "A · IR", "mentor"),
        ("", "Team", "B · IR", "participant"),
    ]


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


def test_a_committee_member_gets_a_committee_badge_on_their_own_sports_list(
    host_client, tournament
):
    lee = PersonFactory(tournament=tournament, first_name="Lee", league_type="soccer")
    RoleAssignmentFactory(person=lee, role=permission_role(tournament, "soccer.committee"))
    kim = PersonFactory(tournament=tournament, first_name="Kim", league_type="rescue")
    RoleAssignmentFactory(person=kim, role=permission_role(tournament, "rescue.committee"))
    people = reverse("tournament:people", kwargs={"slug": tournament.slug})

    everyone = host_client.get(people, {"badges": 1})
    rescue = host_client.get(people, {"badges": 1, "sport": "rescue"})

    kinds = {b.name: b.kind for b in everyone.context["badges"]}
    assert kinds[lee.full_name] == kinds[kim.full_name] == "committee"
    assert {b.name: b.kind for b in rescue.context["badges"]}[kim.full_name] == "committee"


def test_other_badges_print_with_the_whole_people_list_only(host_client, tournament):
    PersonFactory(tournament=tournament, first_name="Lee", league_type="soccer")
    press = BadgeKind.objects.create(tournament=tournament, key="press", name="Press", order=9)
    CustomBadge.objects.create(
        tournament=tournament,
        name="Robin Reporter",
        line1="Daily News",
        line2="Photographer",
        kind=press.key,
    )
    CustomBadge.objects.create(tournament=tournament, name="Vera Guest", kind="volunteer")
    url = reverse("tournament:people", kwargs={"slug": tournament.slug})

    whole = host_client.get(url, {"badges": 1})
    searched = host_client.get(url, {"badges": 1, "q": "news"})
    by_sport = host_client.get(url, {"badges": 1, "sport": "soccer"})

    assert ("Robin Reporter", "Photographer", "Daily News", "press") in faces(whole)
    assert ("Vera Guest", "", "", "volunteer") in faces(whole)
    assert faces(searched) == [("Robin Reporter", "Photographer", "Daily News", "press")]
    assert [b.kind for b in by_sport.context["badges"]] == ["volunteer"]
    assert (
        "Robin Reporter · Daily News · Photographer"
        in dict(whole.context["badge_choices"]).values()
    )


def test_the_preview_starts_from_the_saved_size(host_client, tournament):
    PersonFactory(tournament=tournament, first_name="Lee")
    BadgeLayout.objects.create(tournament=tournament, badge_width=100, one_per_page=True)

    response = host_client.get(
        reverse("tournament:people", kwargs={"slug": tournament.slug}), {"badges": 1}
    )

    form = response.context["sheet_form"]
    assert form["badge_width"].value() == 100
    assert form["one_per_page"].value() is True
    assert response.context["pdf_url"].startswith(
        reverse("tournament:people_badges_pdf", kwargs={"slug": tournament.slug})
    )


# -- the PDF ------------------------------------------------------------------------------


def test_the_pdf_has_only_the_picked_badges(host_client, tournament, league):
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


def test_the_pdf_needs_a_pick_and_a_size_that_fits(host_client, tournament):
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


def test_a_sport_committee_prints_only_its_own_sports_people(client_for, tournament):
    soccer = PersonFactory(tournament=tournament, first_name="Sam", league_type="soccer")
    rescue = PersonFactory(tournament=tournament, first_name="Rae", league_type="rescue")
    url = reverse("tournament:people_badges_pdf", kwargs={"slug": tournament.slug})

    response = client_for("soccer.committee").post(
        f"{url}?sport=soccer", {"picks": f"p{soccer.pk},p{rescue.pk}", **SIZE}
    )

    text = page_text(pdf_pages(response.content)[0])
    assert soccer.full_name in text
    assert rescue.full_name not in text


def test_the_teams_pdf_needs_contact_access(client_for, tournament, league):
    team = TeamFactory(league=league, name="Comets")
    eva = team.contacts.create(name="Eva", email="eva@example.test")
    url = reverse("tournament:team_badges_pdf", kwargs={"slug": tournament.slug})

    response = client_for("referee").post(url, {"picks": f"c{eva.pk}", **SIZE})

    assert response.status_code == 403


def test_an_archived_tournament_still_prints(host_client, tournament):
    person = PersonFactory(tournament=tournament, first_name="Lee")
    tournament.is_archived = True
    tournament.save()
    url = reverse("tournament:people_badges_pdf", kwargs={"slug": tournament.slug})

    response = host_client.post(url, {"picks": f"p{person.pk}", **SIZE})

    assert response.status_code == 200
    assert person.full_name in page_text(pdf_pages(response.content)[0])


# -- drawing ------------------------------------------------------------------------------


def kind(key, name, colour="", artwork=b""):
    return BadgeKind(key=key, name=name, colour=colour, artwork=artwork)


ONE = Sheet(90, 55, one_per_page=True)


def test_each_kind_prints_its_own_band(db):
    kinds = {seed.key: kind(seed.key, seed.name, seed.colour) for seed in badge_kinds.SEED}
    kinds["press"] = kind("press", "Press", "#ff00ff")
    kinds["plain"] = kind("plain", "Plain")
    badges = [Badge("Alex", "", "", key, key) for key in kinds]

    pages = pdf_pages(render(badges, kinds, ONE, "Open"))

    assert len(pages) == len(kinds)
    for page, (key, k) in zip(pages, kinds.items(), strict=True):
        # The band is the bottom quarter, its name centred: its left end is plain colour.
        assert close(at(pixels(page), 2, 53), k.colour or "#4a4a4a"), key
        assert close(at(pixels(page), 2, 25), "#ffffff"), key
        assert k.name in page_text(page)


def test_artwork_covers_the_badge_without_a_band(db):
    art = kind("vip", "VIP", artwork=png("#00c000"))
    banded = kind("crew", "Crew", "#1f6fb2", artwork=png("#00c000"))

    plain, band = pdf_pages(
        render(
            [Badge("", "", "", "vip", "1"), Badge("", "", "", "crew", "2")],
            {"vip": art, "crew": banded},
            ONE,
            "Open",
        )
    )

    for x, y in ((1, 1), (88, 2), (2, 53)):
        assert close(at(pixels(plain), x, y), "#00c000"), (x, y)
    assert close(at(pixels(band), 88, 2), "#00c000")
    assert close(at(pixels(band), 2, 53), "#1f6fb2")
    assert "VIP" in page_text(plain)


def test_crop_marks_on_shared_pages_only():
    badges = [Badge(f"Name {i}", "", "", "x", str(i)) for i in range(3)]
    shared = Sheet(90, 55, 210, 297, 10)
    # Two columns from 15 mm to 195 mm, rows from 10 mm: marks 1.5 to 6.5 mm outside the grid.

    [page] = pdf_pages(render(badges, {}, shared, "Open"))
    image = pixels(page)
    alone = pdf_pages(render(badges, {}, ONE, "Open"))

    def dark(x, y):
        return (
            min(min(at(image, x + dx / 8, y + dy / 8)) for dx in (-1, 0, 1) for dy in (-1, 0, 1))
            < 128
        )

    for x in (15, 105, 195):
        assert dark(x, 6), x  # above the top row
        assert dark(x, 10 + 2 * 55 + 4), x  # below the second row
    for y in (10, 65, 120):
        assert dark(11, y), y
        assert dark(199, y), y
    assert not dark(15, 1)  # not past the mark
    assert not dark(15, 30)  # never inside the grid
    assert [p.get_size() for p in alone] == [pytest.approx((90 * MM, 55 * MM), abs=0.01)] * 3


def test_custom_paper_size():
    sheet = Sheet(101.6, 63.5, 300, 200, 5)

    pages = pdf_pages(render([Badge("A", "", "", "x", str(i)) for i in range(13)], {}, sheet, "E"))

    # 2 columns x 2 rows a page
    assert len(pages) == 4
    assert pages[0].get_size() == pytest.approx((300 * MM, 200 * MM), abs=0.01)


def test_a_blank_name_gets_a_line_to_write_on_and_the_role_shows_once():
    badges = [Badge("", "Mentor", "Comets · IR", "mentor", "1")]
    kinds = {"mentor": kind("mentor", "Mentor", "#2e7d32")}

    [page] = pdf_pages(render(badges, kinds, ONE, "Open"))

    assert page_text(page).count("Mentor") == 1
    # the write-in rule, under the event name
    assert min(at(pixels(page), 45, 20)) < 160 or min(at(pixels(page), 45, 21)) < 160


def test_a_two_line_name_keeps_both_detail_lines():
    badges = [Badge("山田太郎一 山田太郎二", "Head judge", "Field crew", "other", "1")]
    kinds = {"other": kind("other", "Volunteer", "#1f6fb2")}

    [page] = pdf_pages(render(badges, kinds, ONE, "Open"))

    text = page_text(page)
    assert "Field crew" in text
    assert "Head judge" in text


# -- setup ----------------------------------------------------------------------------------


def test_a_new_tournament_has_the_four_built_in_kinds(tournament):
    assert [(k.key, k.built_in) for k in tournament.badge_kinds.order_by("order")] == [
        ("committee", True),
        ("participant", True),
        ("mentor", True),
        ("volunteer", True),
    ]


def test_only_the_pdf_lookups_load_the_kind_artwork(tournament):
    # Artwork can be a 2000 px PNG per kind; the pages that list kinds leave it in the database.
    listed = badge_kinds.kinds_of(tournament)
    drawn = badge_kinds.kinds_of(tournament, artwork=True)

    assert all("artwork" in kind.get_deferred_fields() for kind in listed)
    assert not any(kind.get_deferred_fields() for kind in drawn)


def test_hosts_add_a_kind_with_artwork_and_an_other_badge(host_client, tournament):
    setup = reverse("tournament:badge_setup", kwargs={"slug": tournament.slug})
    upload = BytesIO(one_page_pdf())
    upload.name = "press.pdf"

    created = host_client.post(
        reverse("tournament:badge_kind_create", kwargs={"slug": tournament.slug}),
        {"name": "Press", "colour": "#FF00FF", "artwork_file": upload},
    )
    press = tournament.badge_kinds.get(name="Press")
    other = host_client.post(
        reverse("tournament:custom_badge_create", kwargs={"slug": tournament.slug}),
        {"name": "Robin", "line1": "Daily News", "line2": "", "kind": press.key},
    )

    assert created.status_code == other.status_code == 302
    assert (press.key, press.colour, press.artwork_name, press.built_in) == (
        "press",
        "#ff00ff",
        "press.pdf",
        False,
    )
    art = Image.open(BytesIO(bytes(press.artwork)))
    assert art.format == "PNG"
    assert art.getpixel((10, 10))[:3] == (0, 0, 255)
    assert tournament.custom_badges.get().kind == "press"
    page = host_client.get(setup)
    assert b"Robin" in page.content and b"press.pdf" in page.content


def test_artwork_must_be_one_page_or_an_image(host_client, tournament):
    url = reverse("tournament:badge_kind_create", kwargs={"slug": tournament.slug})
    two = BytesIO(one_page_pdf(pages=2))
    two.name = "two.pdf"
    text = BytesIO(b"hello")
    text.name = "notes.txt"

    first = host_client.post(url, {"name": "A", "artwork_file": two})
    second = host_client.post(url, {"name": "B", "artwork_file": text})

    assert "Choose a PDF with just one page." in first.context["form"].errors["artwork_file"]
    assert "Choose a PNG, JPEG or PDF file." in second.context["form"].errors["artwork_file"]
    assert not tournament.badge_kinds.filter(name__in=["A", "B"]).exists()


def test_built_in_kinds_and_kinds_in_use_stay(host_client, tournament):
    mentor = tournament.badge_kinds.get(key="mentor")
    press = BadgeKind.objects.create(tournament=tournament, key="press", name="Press", order=9)
    CustomBadge.objects.create(tournament=tournament, name="Robin", kind="press")
    spare = BadgeKind.objects.create(tournament=tournament, key="spare", name="Spare", order=10)

    def delete(k):
        return host_client.post(
            reverse("tournament:badge_kind_delete", kwargs={"slug": tournament.slug, "pk": k.pk})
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


def test_a_built_in_kind_can_be_renamed_and_recoloured(host_client, tournament):
    mentor = tournament.badge_kinds.get(key="mentor")
    url = reverse("tournament:badge_kind_edit", kwargs={"slug": tournament.slug, "pk": mentor.pk})

    bad = host_client.post(url, {"name": "Volunteer", "colour": "green"})
    good = host_client.post(url, {"name": "Coach", "colour": "#123456"})

    assert set(bad.context["form"].errors) == {"name", "colour"}
    assert good.status_code == 302
    mentor.refresh_from_db()
    assert (mentor.key, mentor.name, mentor.colour) == ("mentor", "Coach", "#123456")


def test_other_badges_are_edited_and_deleted(host_client, tournament):
    badge = CustomBadge.objects.create(tournament=tournament, name="Robin", kind="volunteer")
    kwargs = {"slug": tournament.slug, "pk": badge.pk}

    empty = host_client.post(
        reverse("tournament:custom_badge_edit", kwargs=kwargs),
        {"name": "", "line1": "", "line2": "", "kind": "volunteer"},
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


def test_the_saved_size_must_fit(host_client, tournament):
    url = reverse("tournament:badge_setup", kwargs={"slug": tournament.slug})

    refused = host_client.post(url, {**SIZE, "paper_width": "100"})
    zero = host_client.post(url, {**SIZE, "badge_height": "0"})
    saved = host_client.post(url, {**SIZE, "paper_width": "100", "one_per_page": "on"})

    assert refused.status_code == zero.status_code == 400
    assert saved.status_code == 302
    layout = BadgeLayout.objects.get(tournament=tournament)
    assert (layout.paper_width, layout.one_per_page) == (100, True)


def test_a_new_kind_cannot_take_a_built_in_name_before_the_seed_is_stored(host_client, tournament):
    tournament.badge_kinds.all().delete()

    refused = host_client.post(
        reverse("tournament:badge_kind_create", kwargs={"slug": tournament.slug}),
        {"name": "mentor", "colour": ""},
    )

    assert refused.status_code == 400
    assert b"Another kind already has this name." in refused.content
    assert not tournament.badge_kinds.exists()


def test_the_sample_shows_one_badge_per_kind(host_client, tournament):
    BadgeKind.objects.create(tournament=tournament, key="press", name="Press", order=9)

    response = host_client.get(reverse("tournament:badge_sample", kwargs={"slug": tournament.slug}))

    pages = pdf_pages(response.content)
    text = "".join(page_text(p) for p in pages)
    for name in ("Committee member", "Participant", "Mentor", "Volunteer", "Press"):
        assert name in text
