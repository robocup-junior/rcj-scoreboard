"""The template library as a file, the Library table and the two "update" actions."""

import json
import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.tests.factories import LeagueFactory, UserFactory
from documents.library import (
    BUNDLED,
    LibraryFileError,
    export_library,
    import_bundled,
    import_library,
)
from documents.library.legacy import upgrade_blocks
from documents.models import Document, DocumentType
from documents.tests.factories import add_document, ensure_site_library, login_host, tournament_type
from documents.types import copy_to_tournament
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

SITE = reverse("documents:types")


def _bundled():
    """A small library file (one template per kind of the factories), not the shipped set."""
    ensure_site_library()
    return json.loads(json.dumps(export_library()))


def _upload(data):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return {"action": "import", "file": SimpleUploadedFile("t.json", raw)}


def _superuser(client):
    client.force_login(UserFactory(is_superuser=True, is_staff=True))


def _site_count():
    return DocumentType.objects.filter(tournament__isnull=True).count()


def test_the_shipped_file_imports_whole_and_a_second_import_adds_nothing():
    total = len(json.loads(BUNDLED.read_text(encoding="utf-8"))["templates"])
    assert import_bundled() == (total, 0)
    assert _site_count() == total
    assert import_bundled() == (0, total)
    assert _site_count() == total


def test_an_export_imports_back_as_the_same_library(client):
    ensure_site_library()
    _superuser(client)
    exported = client.get(reverse("documents:types_export"))
    assert exported.status_code == 200 and "attachment" in exported["Content-Disposition"]
    before = export_library()
    DocumentType.objects.filter(tournament__isnull=True).delete()
    response = client.post(SITE, _upload(exported.content), follow=True)
    assert f"{len(before['templates'])} added, 0 updated" in response.content.decode()
    assert export_library() == before


def test_import_updates_a_template_by_name_year_and_sport_and_adds_the_rest():
    ensure_site_library()
    data = _bundled()
    poster = next(t for t in data["templates"] if t["name"] == "Poster (PDF upload)")
    poster["late_penalty_percent"] = 3
    data["templates"].append({**poster, "uid": str(uuid.uuid4()), "name": "A brand new one"})
    added, updated = import_library(json.dumps(data))
    assert (added, updated) == (1, len(data["templates"]) - 1)
    assert (
        DocumentType.objects.get(
            tournament__isnull=True, name="Poster (PDF upload)"
        ).late_penalty_percent
        == 3
    )


def _q(block_id="b", **fields):
    return [{"block_id": block_id, "title": "B", "questions": [{"title": "Q", **fields}]}]


@pytest.mark.parametrize(
    "old, settings, new",
    [
        (
            {"type": "picture"},
            {},
            {"formats": ["png", "jpg", "jpeg", "gif", "webp", "bmp"], "max_file_mb": 5},
        ),
        ({"type": "movie"}, {}, {"formats": ["mp4"], "max_file_mb": 500}),
        ({"type": "pdf"}, {}, {"formats": ["pdf"], "max_file_mb": 20}),
        ({"type": "zip"}, {}, {"formats": ["zip"], "max_file_mb": 50}),
        (
            {"type": "file"},
            {"formats": [".PNG", "zip"], "max_file_mb": 7},
            {"formats": ["png", "zip"], "max_file_mb": 7},
        ),
        ({"type": "file"}, {}, {"formats": ["pdf"], "max_file_mb": 20}),
        ({"type": "select"}, {}, {"type": "choice", "max_choices": 1}),
    ],
)
def test_upgrade_blocks_turns_old_questions_into_todays(old, settings, new):
    (block,) = upgrade_blocks(_q(**old), **settings)
    question = block["questions"][0]
    assert {"type": "file", **new}.items() <= question.items()


def test_an_import_accepts_an_old_template_file_and_stores_upgraded_blocks(client):
    data = _bundled()
    DocumentType.objects.filter(tournament__isnull=True).delete()
    old = {
        **data["templates"][0],
        "name": "Old poster",
        "hand_in": "file",
        "formats": ["pdf", "png"],
        "max_file_mb": 7,
        "blocks": _q("b1", type="file", question_id="a")
        + _q("b2", type="picture", question_id="b"),
    }
    data["templates"] = [old]
    _superuser(client)
    client.post(SITE, _upload(data), follow=True)
    row = DocumentType.objects.get(tournament__isnull=True)
    first, second = (b["questions"][0] for b in row.blocks)
    assert (first["type"], first["formats"], first["max_file_mb"]) == ("file", ["pdf", "png"], 7)
    assert (second["type"], second["max_file_mb"]) == ("file", 5)
    assert not {"hand_in", "formats", "max_file_mb"} & set(export_library()["templates"][0])


def test_every_shipped_template_has_its_own_fixed_uid():
    entries = json.loads(BUNDLED.read_text(encoding="utf-8"))["templates"]
    assert len({e["uid"] for e in entries}) == len(entries)
    import_bundled()
    assert {str(u) for u in DocumentType.objects.values_list("uid", flat=True)} == {
        e["uid"] for e in entries
    }


def test_import_finds_a_template_by_uid_before_name_and_keeps_the_uid_it_has():
    ensure_site_library()
    data = _bundled()
    poster, other = data["templates"][:2]
    uid = poster["uid"]
    poster["name"] = "Poster, renamed in the file"  # same uid: the same template
    other.pop("uid")  # an older file: matched by name, keeps its own uid
    other["late_penalty_percent"] = 3
    added, updated = import_library(json.dumps(data))
    assert (added, updated) == (0, len(data["templates"]))
    assert DocumentType.objects.get(uid=uid).name == "Poster, renamed in the file"
    assert DocumentType.objects.get(name=other["name"]).late_penalty_percent == 3


def test_one_site_template_takes_one_file_row_even_when_a_second_matches_its_old_name():
    ensure_site_library()
    data = _bundled()
    first = data["templates"][0]
    old_name = first["name"]
    second = {**first, "uid": str(uuid.uuid4())}  # a new template that has the old name
    first["name"] = "Renamed"
    data["templates"] = [second, first]  # the name match comes first in the file
    assert import_library(json.dumps(data)) == (1, 1)
    assert DocumentType.objects.filter(tournament__isnull=True, name=old_name).count() == 1
    assert DocumentType.objects.get(uid=first["uid"]).name == "Renamed"


def test_a_file_with_a_bad_or_repeated_uid_is_refused_whole():
    data = _bundled()
    entries = data["templates"]
    for bad in ("not-a-uuid", 5, entries[0]["uid"]):
        entries[1]["uid"] = bad
        with pytest.raises(LibraryFileError):
            import_library(json.dumps(data))


def test_a_tournament_copy_keeps_the_uid_and_a_library_copy_gets_its_own(tournament, league):
    from documents.types import copy_in_library

    site = DocumentType.objects.get(pk=tournament_type(tournament, "poster").source_id)
    copy = DocumentType.objects.get(tournament=tournament, source=site)
    document = add_document(league, copy)
    assert copy.uid == site.uid == document.type.uid
    assert copy_in_library(site).uid != site.uid


def test_an_import_never_touches_tournament_copies_or_documents(tournament, league):
    copy = tournament_type(tournament, "poster")
    document = add_document(league, copy)
    data = _bundled()
    for template in data["templates"]:
        template["description"] = "<p>Changed in the file</p>"
        template["late_penalty_percent"] = 1
    import_library(json.dumps(data))
    copy.refresh_from_db()
    document.refresh_from_db()
    assert copy.late_penalty_percent == 0 and document.late_penalty_percent == 0
    assert copy.description != "<p>Changed in the file</p>"


def test_every_shipped_template_adds_to_a_league_of_its_sport(tournament):
    from core.tests.factories import LeagueFactory

    import_bundled()
    leagues = {}
    for site in DocumentType.objects.filter(tournament__isnull=True):
        sport = site.audience or "soccer"
        if sport not in leagues:
            leagues[sport] = LeagueFactory(
                tournament=tournament, abbrev=sport[:3].upper(), league_type=sport
            )
        (copy,) = copy_to_tournament([site], tournament)
        document = add_document(leagues[sport], copy)
        assert document.review_blocks.count() == len(site.rubric), site.name


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d.update(version=2), "version"),
        (lambda d: d["templates"][0].update(year=True), "year"),
        (lambda d: d["templates"][0].update(surprise=1), "surprise"),
        (lambda d: d["templates"][0].update(blocks=[{"nope": 1}]), "blocks"),
        (lambda d: d["templates"][0].update(rubric=[{"nope": 1}]), "rubric"),
        (
            lambda d: next(t for t in d["templates"] if t["rubric"])["rubric"][0].update(
                client_key="k" * 65
            ),
            "at most 64",
        ),
        (lambda d: d["templates"].append(dict(d["templates"][0])), "twice"),
        (lambda d: d["templates"][0].update(name=""), "name"),
    ],
)
def test_a_bad_file_is_refused_whole_with_a_reason(client, change, message):
    data = _bundled()
    DocumentType.objects.filter(tournament__isnull=True).delete()
    change(data)
    _superuser(client)
    response = client.post(SITE, _upload(data), follow=True)
    html = response.content.decode()
    assert "Nothing was imported" in html and message in html
    assert _site_count() == 0


def test_a_file_that_is_not_json_or_missing_is_refused(client):
    _superuser(client)
    assert "not valid JSON" in client.post(SITE, _upload(b"{nope"), follow=True).content.decode()
    assert (
        "Choose a template file"
        in client.post(SITE, {"action": "import"}, follow=True).content.decode()
    )
    assert _site_count() == 0


def _types_url(tournament):
    return reverse("documents:tournament_types", kwargs={"slug": tournament.slug})


def test_the_library_table_copies_one_template_and_then_links_to_the_copy(client, tournament):
    ensure_site_library()
    poster = DocumentType.objects.get(tournament__isnull=True, name="Poster (PDF upload)")
    login_host(client, tournament)
    html = client.get(_types_url(tournament)).content.decode()
    assert "Copy to tournament" in html and "Edit original" not in html
    client.post(_types_url(tournament), {"action": "copy", "type": poster.pk})
    client.post(_types_url(tournament), {"action": "copy", "type": poster.pk})
    (copy,) = DocumentType.objects.filter(tournament=tournament)
    assert copy.source_id == poster.pk
    html = client.get(_types_url(tournament)).content.decode()
    assert "Copied" in html and "Open the copy" in html


def test_a_superuser_gets_edit_original_on_the_library_table(client, tournament):
    import_bundled()
    _superuser(client)
    html = client.get(_types_url(tournament)).content.decode()
    assert "Edit original" in html


def test_editing_the_original_changes_no_copy_and_no_document(client, tournament, league):
    ensure_site_library()
    copy = tournament_type(tournament, "poster")
    document = add_document(league, copy)
    site = copy.source
    _superuser(client)
    edit = reverse("documents:type_edit", kwargs={"pk": site.pk})
    form = client.get(edit).context["form"]
    data = {name: form[name].value() for name in form.fields}
    data.update(name="Poster v2", late_penalty_percent=1, blocks_json=json.dumps(site.blocks))
    data = {k: ("" if v is None else v) for k, v in data.items()}
    assert client.post(edit, data).status_code == 302
    site.refresh_from_db()
    copy.refresh_from_db()
    document.refresh_from_db()
    assert site.late_penalty_percent == 1
    assert copy.name == "Poster (PDF upload)" and copy.late_penalty_percent == 0
    assert document.late_penalty_percent == 0


def test_editing_a_copy_changes_no_document(tournament, league):
    copy = tournament_type(tournament, "poster")
    document = add_document(league, copy)
    copy.late_penalty_percent = 1
    copy.save()
    document.refresh_from_db()
    assert document.late_penalty_percent == 0


def test_update_from_library_confirms_then_replaces_the_copy_but_not_documents(
    client, tournament, league
):
    copy = tournament_type(tournament, "poster")
    document = add_document(league, copy)
    site = copy.source
    site.late_penalty_percent = 9
    site.save()
    copy.name, copy.late_penalty_percent = "Our poster", 3
    copy.save()
    login_host(client, tournament)
    url = reverse(
        "documents:tournament_type_update", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )
    assert "Update from library" in client.get(edit).content.decode()
    assert "your edits to them are lost" in client.get(url).content.decode()
    copy.refresh_from_db()
    assert copy.late_penalty_percent == 3  # the confirm page changes nothing
    assert client.post(url).status_code == 302
    copy.refresh_from_db()
    document.refresh_from_db()
    assert (copy.name, copy.late_penalty_percent) == ("Poster (PDF upload)", 9)
    assert document.late_penalty_percent == 0


def test_a_template_of_the_tournaments_own_has_no_update_from_library(client, tournament):
    own = DocumentType.objects.create(tournament=tournament, name="Mine", blocks=[])
    login_host(client, tournament)
    url = reverse(
        "documents:tournament_type_update", kwargs={"slug": tournament.slug, "pk": own.pk}
    )
    assert client.get(url).status_code == 404
    assert client.post(url).status_code == 404


def test_update_from_template_pulls_the_copys_current_state_into_a_document(
    client, tournament, league
):
    copy = tournament_type(tournament, "poster")
    document = add_document(league, copy)
    copy.late_penalty_percent = 7
    copy.save()
    login_host(client, tournament)
    hub = reverse("documents:hub", kwargs={"slug": tournament.slug})
    assert "Update from template" in client.get(hub).content.decode()
    url = reverse(
        "documents:reset",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": document.pk},
    )
    assert "Replaced:" in client.get(url).content.decode()
    client.post(url)
    document.refresh_from_db()
    assert document.late_penalty_percent == 7
    assert Document.objects.filter(pk=document.pk, type=copy).exists()


def test_copy_to_tournament_is_idempotent_per_source(tournament):
    ensure_site_library()
    site = DocumentType.objects.get(tournament__isnull=True, name="Poster (PDF upload)")
    assert len(copy_to_tournament([site], tournament)) == 1
    assert copy_to_tournament([site], tournament) == []


def test_max_length_travels_in_the_library_file_and_older_files_without_it_stay_valid():
    entry = _bundled()["templates"][0]
    entry.pop("max_length")  # an older file does not carry it
    DocumentType.objects.filter(tournament__isnull=True).delete()
    import_library(json.dumps({"version": 1, "templates": [entry]}))
    row = DocumentType.objects.get(tournament__isnull=True, name=entry["name"])
    assert row.max_length is None
    row.max_length = 600
    row.save()
    exported = export_library()["templates"]
    assert next(t for t in exported if t["name"] == entry["name"])["max_length"] == 600
    import_library(json.dumps({"version": 1, "templates": [{**entry, "max_length": 250}]}))
    row.refresh_from_db()
    assert row.max_length == 250
    with pytest.raises(LibraryFileError):
        import_library(json.dumps({"version": 1, "templates": [{**entry, "max_length": "x"}]}))


def test_an_import_sanitizes_descriptions_and_the_button_loads_the_bundled_set(client):
    data = _bundled()
    data["templates"] = data["templates"][:1]
    data["templates"][0]["description"] = "<p>ok</p><script>alert(1)</script>"
    import_library(json.dumps(data))
    row = DocumentType.objects.get(tournament__isnull=True, name=data["templates"][0]["name"])
    assert "<script" not in row.description and "ok" in row.description

    DocumentType.objects.filter(tournament__isnull=True).delete()
    _superuser(client)
    page = client.get(SITE).content.decode()
    assert "Load the RCJ templates" in page
    client.post(SITE, {"action": "load_bundled"})
    assert _site_count() == len(json.loads(BUNDLED.read_text(encoding="utf-8"))["templates"])
    assert not DocumentType.objects.filter(
        tournament__isnull=True, description__icontains="<script"
    ).exists()


@pytest.mark.parametrize("entry", ["list", "editor"])
def test_update_from_library_keeps_a_committees_sport_and_returns_where_it_came_from(
    client, tournament, entry
):
    LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    client.force_login(user)
    copy = tournament_type(tournament, "poster")
    copy.audience = "soccer"
    copy.save()
    kwargs = {"slug": tournament.slug}
    listing = reverse("documents:tournament_types", kwargs=kwargs) + "?sport=soccer"
    page = client.get(listing)
    if entry == "list":
        update = next(r["update_url"] for r in page.context["types"] if r["type"] == copy)
    else:
        edit = next(r["url"] for r in page.context["types"] if r["type"] == copy)
        update = client.get(edit).context["update_url"]
    confirm = client.get(update)
    assert confirm.status_code == 200 and confirm.context["sport"] == "soccer"
    landed = client.post(update, follow=True)
    assert landed.status_code == 200
    assert landed.context["sport"] == "soccer"
    assert landed.context["doc_type"] == copy
    assert landed.context["cancel_url"] == listing
