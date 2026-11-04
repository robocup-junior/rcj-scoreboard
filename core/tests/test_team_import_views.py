"""Team CSV import: upload + preview, and the transactional confirm."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.csv_import import COLUMNS
from core.models import Team, TeamContact
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

HEADER = "name,country,seed,start_number,mentor_name,mentor_email,members"


def _url(name, league):
    return reverse(
        f"tournament:{name}", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def _csv(*rows: str, body: bytes | None = None) -> SimpleUploadedFile:
    if body is None:
        body = (HEADER + "\n" + "\n".join(rows) + "\n").encode()
    return SimpleUploadedFile("teams.csv", body, content_type="text/csv")


def _stash_key(league):
    return f"team_import:{league.pk}"


def _upload(client, league, *rows, **kwargs):
    return client.post(_url("team_import", league), {"csv_file": _csv(*rows, **kwargs)})


def _import(client, league, *rows):
    """Upload rows, then confirm; returns the followed confirm response."""
    _upload(client, league, *rows)
    return client.post(_url("team_import_confirm", league), follow=True)


def _flash(response):
    return [m.message for m in response.context["messages"]]


def _contacts_body(*rows: dict, columns=COLUMNS) -> bytes:
    """A file with every column; ``rows`` give the nonblank cells."""
    out = io.StringIO()
    writer = csv.DictWriter(out, columns, restval="")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


def _contacts(team):
    return set(team.contacts.values_list("kind", "name", "email"))


def test_upload_access(client_for, league):
    assert_access(client_for, _url("team_import", league), anon=404, scorer=403)
    assert b"CSV file" in client_for("host").get(_url("team_import", league)).content


def test_example_page_shows_text_and_copy_button(client_for, league):
    assert_access(client_for, _url("team_import_example", league), anon=404, scorer=403)
    html = client_for("host").get(_url("team_import_example", league)).content
    assert b"data-copy-target" in html
    assert b"name,organizations,contact_kind" in html


def test_confirm_is_host_only(client_for, public_tournament, league):
    assert_access(client_for, _url("team_import_confirm", league), method="post", scorer=403)


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"body": b"country\nSK\n"}, b"Missing columns"),
        ({"body": b"x" * (1024 * 1024 + 1)}, b"File too large"),
    ],
)
def test_upload_file_errors_rerender_form_without_stash(host_client, league, kwargs, expected):
    response = _upload(host_client, league, **kwargs)
    assert response.status_code == 400
    assert expected in response.content
    assert _stash_key(league) not in host_client.session


def test_upload_row_errors_preview_without_confirm_or_stash(host_client, league):
    response = _upload(host_client, league, "Alice,SK,,,,,", "Bob,,x,,,,")
    assert b"Alice" in response.content
    assert b"Bob" in response.content
    assert b"Confirm import" not in response.content
    assert _stash_key(league) not in host_client.session


def test_upload_valid_rows_stash_per_league(host_client, league):
    TeamFactory(league=league, name="Existing")
    response = _upload(host_client, league, "Existing,SK,,,,,", "Brand New,US,,,,,")
    assert b"Confirm import" in response.content
    assert b"1 new" in response.content
    assert b"1 update" in response.content
    other = LeagueFactory(tournament=league.tournament, abbrev="BB")
    _upload(host_client, other, "Bob,US,,,,,")

    stash = host_client.session[_stash_key(league)]
    assert stash["summary"] == {"create": 1, "update": 1, "error": 0}
    assert len(stash["rows"]) == 2
    assert host_client.session[_stash_key(other)]["rows"][0]["data"]["name"] == "Bob"


def test_confirm_without_stash_redirects_to_upload(host_client, league):
    response = host_client.post(_url("team_import_confirm", league))
    assert response.status_code == 302
    assert response.url == _url("team_import", league)


def test_confirm_creates_rows_with_audit_log(host_client, league):
    response = _import(
        host_client, league, "Alice,SK,,,,,", "Bob,US,1,7,Mentor,bob@example.test,Jr"
    )
    assert response.redirect_chain == [(_url("team_list", league), 302)]
    bob = Team.objects.get(league=league, name="Bob")
    assert (bob.seed, bob.start_number, bob.mentor_email) == (1, 7, "bob@example.test")
    alice = Team.objects.get(league=league, name="Alice")
    actions = {e.action for e in LogEntry.objects.get_for_object(alice)}
    assert LogEntry.Action.CREATE in actions
    assert _stash_key(league) not in host_client.session


def test_confirm_sparse_update_keeps_blank_cells(host_client, league):
    existing = TeamFactory(
        league=league, name="Alice", regions=["japan"], mentor_name="Keep Me", start_number=42
    )
    _import(host_client, league, "Alice,,,,New Mentor,,")
    existing.refresh_from_db()
    assert (existing.regions, existing.mentor_name, existing.start_number) == (
        ["japan"],
        "New Mentor",
        42,
    )
    changes = set()
    for entry in LogEntry.objects.get_for_object(existing):
        if entry.action == LogEntry.Action.UPDATE:
            changes.update(entry.changes_dict)
    assert "mentor_name" in changes and "regions" not in changes


def test_confirm_rolls_back_on_integrity_error(host_client, league):
    _upload(host_client, league, "Alice,SK,,,,,", "Bob,US,,7,,,")
    TeamFactory(league=league, name="Intruder", start_number=7)  # races Bob's start number
    response = host_client.post(_url("team_import_confirm", league), follow=True)
    assert response.redirect_chain == [(_url("team_import", league), 302)]
    assert not Team.objects.filter(name__in=["Alice", "Bob"]).exists()
    assert _stash_key(league) not in host_client.session
    messages = _flash(response)
    assert any("row 3" in m and "Bob" in m for m in messages), messages
    assert any("another constraint collision" in m for m in messages), messages
    assert not any("UNIQUE constraint failed" in m for m in messages), messages


def test_confirm_rolls_back_when_update_target_was_deleted(host_client, league):
    existing = TeamFactory(league=league, name="Alice")
    _upload(host_client, league, "Alice,SK,,,,,")
    existing.delete()
    response = host_client.post(_url("team_import_confirm", league), follow=True)
    assert response.redirect_chain == [(_url("team_import", league), 302)]
    assert any("deleted after preview" in m for m in _flash(response))
    assert not Team.objects.filter(league=league).exists()
    assert _stash_key(league) not in host_client.session


def test_preview_groups_contact_lines_under_their_team(host_client, league):
    body = _contacts_body(
        {"name": "Alice", "contact_kind": "mentor", "contact_email": "pat@x.test"},
        {"contact_kind": "member", "contact_name": "Alex", "contact_email": "alex@x.test"},
        {"name": "Bob", "regions": "usa"},
    )
    html = _upload(host_client, league, body=body).content.decode()
    assert html.count('<span class="badge bg-secondary">Contact</span>') == 1
    assert "&#8627; Alice" in html
    assert html.index("pat@x.test") < html.index("alex@x.test") < html.index("Bob")
    assert host_client.session[_stash_key(league)]["summary"] == {
        "create": 2,
        "update": 0,
        "error": 0,
    }


def test_contact_lines_replace_the_teams_contacts(host_client, league):
    team = TeamFactory(league=league, name="Team")
    team.contacts.create(kind="mentor", name="Old", email="old@example.org")
    body = _contacts_body(
        {
            "name": "Team",
            "contact_kind": "mentor",
            "contact_name": "Pat",
            "contact_email": "pat@example.org",
        },
        {"contact_kind": "member", "contact_name": "Alex", "contact_email": "alex@example.org"},
    )
    _upload(host_client, league, body=body)
    host_client.post(_url("team_import_confirm", league))
    assert _contacts(team) == {
        ("mentor", "Pat", "pat@example.org"),
        ("member", "Alex", "alex@example.org"),
    }


def test_example_download_has_the_import_header_and_a_bom(host_client, league):
    response = host_client.get(_url("team_import_template", league))
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"] == 'attachment; filename="teams-IR-example.csv"'
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert tuple(rows[0]) == COLUMNS
    assert len(rows) == 6
    assert all(len(row) == len(COLUMNS) for row in rows)


def test_example_uploaded_unchanged_imports_teams_and_contacts(host_client, league):
    body = host_client.get(_url("team_import_template", league)).content
    response = _upload(host_client, league, body=body)
    assert response.status_code == 200
    assert response.content.count(b'<span class="badge bg-secondary">Contact</span>') == 2
    summary = host_client.session[_stash_key(league)]["summary"]
    assert summary == {"create": 3, "update": 0, "error": 0}
    response = host_client.post(_url("team_import_confirm", league), follow=True)
    assert "Import complete: 3 created" in _flash(response)[0]

    teams = {team.name: team for team in Team.objects.filter(league=league)}
    assert set(teams) == {"Robo Wölfe", "Žilina Bots", "Sakura Robotics"}
    wolves = teams["Robo Wölfe"]
    assert (wolves.regions, wolves.seed, wolves.start_number) == (["germany", "austria"], 1, 1)
    assert _contacts(wolves) == {
        ("mentor", "Jürgen Müller", "juergen.mueller@example.org"),
        ("member", "Lena Schäfer", "lena.schaefer@example.org"),
        ("member", "Jonas Weiß", "jonas.weiss@example.org"),
    }
    assert not teams["Žilina Bots"].contacts.exists()
    assert _contacts(teams["Sakura Robotics"]) == {
        ("mentor", "Yuki Tanaka", "yuki.tanaka@example.org")
    }


def test_example_download_access_matches_the_import(client_for, league):
    assert_access(client_for, _url("team_import_template", league), anon=404, scorer=403, host=200)


def test_upload_page_links_to_the_example_and_column_guide(host_client, league):
    html = host_client.get(_url("team_import", league)).content.decode()
    assert _url("team_import_template", league) in html
    assert "What goes in each column" in html


def test_team_without_contact_lines_keeps_its_contacts(host_client, league):
    team = TeamFactory(league=league, name="Team")
    team.contacts.create(kind="mentor", name="Pat", email="pat@example.org")
    team.contacts.create(kind="member", name="", email="alex@example.org")
    _upload(host_client, league, body=_contacts_body({"name": "Team", "seed": "3"}))
    host_client.post(_url("team_import_confirm", league))
    team.refresh_from_db()
    assert team.seed == 3
    assert _contacts(team) == {
        ("mentor", "Pat", "pat@example.org"),
        ("member", "", "alex@example.org"),
    }


def test_contact_import_is_audit_logged_per_contact(host_client, host, league):
    team = TeamFactory(league=league, name="Team")
    team.contacts.create(kind="mentor", name="Old", email="old@example.org")
    body = _contacts_body(
        {
            "name": "Team",
            "contact_kind": "mentor",
            "contact_name": "Pat",
            "contact_email": "pat@example.org",
        },
        {"contact_kind": "member", "contact_name": "Alex", "contact_email": "alex@example.org"},
    )
    _upload(host_client, league, body=body)
    host_client.post(_url("team_import_confirm", league))
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(TeamContact), actor=host
    )
    assert sorted((e.action, e.object_repr) for e in entries) == [
        (LogEntry.Action.CREATE, "Alex"),
        (LogEntry.Action.CREATE, "Pat"),
        (LogEntry.Action.DELETE, "Old"),
    ]


def test_unknown_contact_kind_blocks_the_import(host_client, league):
    body = _contacts_body(
        {"name": "Team", "contact_kind": "mentor", "contact_email": "pat@x.test"},
        {"contact_kind": "coach", "contact_name": "Sam", "contact_email": "sam@x.test"},
    )
    response = _upload(host_client, league, body=body)
    assert b"choose mentor or member." in response.content
    assert b"Confirm import" not in response.content
    assert _stash_key(league) not in host_client.session


def test_contacts_cell_with_windows_line_endings_still_imports(host_client, league):
    contacts = "mentor|Pat|PAT@example.org\r\n  member  |   |  alex@example.org  \r\n"
    body = _contacts_body({"name": "Team", "contacts": contacts}, columns=(*COLUMNS, "contacts"))
    assert b"\r\n  member" in body  # inside the quoted cell, next to CRLF row ends
    _upload(host_client, league, body=body)
    host_client.post(_url("team_import_confirm", league))
    assert _contacts(Team.objects.get(league=league, name="Team")) == {
        ("mentor", "Pat", "pat@example.org"),
        ("member", "", "alex@example.org"),
    }


def test_one_address_may_be_a_contact_of_several_teams(host_client, league):
    TeamFactory(league=league, name="Elsewhere").contacts.create(email="pat@example.org")
    contact = {"contact_kind": "mentor", "contact_email": "pat@example.org"}
    body = _contacts_body({"name": "One", **contact}, {"name": "Two", **contact})
    _upload(host_client, league, body=body)
    assert host_client.session[_stash_key(league)]["summary"]["error"] == 0
    host_client.post(_url("team_import_confirm", league))
    teams = TeamContact.objects.filter(email="pat@example.org").values_list("team__name", flat=True)
    assert sorted(teams) == ["Elsewhere", "One", "Two"]


# Discord / phone / consent columns (#384).
def _messaging_row(**cells):
    return {
        "name": "Team",
        "contact_kind": "mentor",
        "contact_email": "pat@example.org",
        **cells,
    }


def test_messaging_columns_are_accepted_and_consent_recorded(host_client, host, league):
    body = _contacts_body(
        _messaging_row(
            contact_discord="@Pat.M",
            contact_phone="0049 151 234 5678",
            contact_consent="yes",
            contact_keep="yes",
        )
    )
    _upload(host_client, league, body=body)
    host_client.post(_url("team_import_confirm", league))
    contact = TeamContact.objects.get(email="pat@example.org")
    assert (contact.discord_handle, contact.phone) == ("pat.m", "+491512345678")
    assert contact.keep_after_archive is True
    assert contact.consent_source == "csv_import"
    assert contact.consent_by == host
    assert contact.consent_at is not None


@pytest.mark.parametrize(
    ("cells", "message"),
    [
        ({"contact_phone": "+491512345678"}, "needs contact_consent = yes"),
        ({"contact_discord": "pat", "contact_consent": "no"}, "needs contact_consent = yes"),
        ({"contact_keep": "yes"}, "contact_keep = yes needs contact_consent"),
        ({"contact_consent": "maybe"}, "use yes or no"),
        ({"contact_phone": "12", "contact_consent": "yes"}, "country code"),
        ({"contact_discord": "a b", "contact_consent": "yes"}, "Discord username"),
    ],
)
def test_messaging_row_errors_show_in_the_preview(host_client, league, cells, message):
    response = _upload(host_client, league, body=_contacts_body(_messaging_row(**cells)))
    assert message in response.content.decode()
    assert _stash_key(league) not in host_client.session


def test_preview_shows_handle_and_phone_for_staff(host_client, league):
    row = _messaging_row(
        contact_discord="pat.m", contact_phone="+491512345678", contact_consent="yes"
    )
    html = _upload(host_client, league, body=_contacts_body(row)).content.decode()
    assert "Discord pat.m" in html and "+491512345678" in html
    assert "deleted on archive" in html


def test_reimport_without_the_new_cells_keeps_existing_values(host_client, host, league):
    _upload(
        host_client,
        league,
        body=_contacts_body(
            _messaging_row(
                contact_discord="pat.m",
                contact_phone="+491512345678",
                contact_consent="yes",
                contact_keep="yes",
            )
        ),
    )
    host_client.post(_url("team_import_confirm", league))
    first = TeamContact.objects.get()
    other = UserFactory()
    first.consent_by = other
    first.save()

    narrow = tuple(
        c
        for c in COLUMNS
        if c not in {"contact_discord", "contact_phone", "contact_consent", "contact_keep"}
    )
    _upload(
        host_client,
        league,
        body=_contacts_body(_messaging_row(), columns=narrow),
    )
    host_client.post(_url("team_import_confirm", league))
    contact = TeamContact.objects.get()
    assert (contact.discord_handle, contact.phone) == ("pat.m", "+491512345678")
    assert contact.keep_after_archive is True
    assert contact.consent_by == other
    assert contact.consent_at == first.consent_at


def test_reimport_under_another_name_is_another_person_and_clears_consent(host_client, league):
    _upload(
        host_client,
        league,
        body=_contacts_body(
            _messaging_row(
                contact_name="Pat Old",
                contact_discord="pat.m",
                contact_phone="+491512345678",
                contact_consent="yes",
                contact_keep="yes",
            )
        ),
    )
    host_client.post(_url("team_import_confirm", league))
    narrow = tuple(
        c
        for c in COLUMNS
        if c not in {"contact_discord", "contact_phone", "contact_consent", "contact_keep"}
    )
    _upload(
        host_client,
        league,
        body=_contacts_body(_messaging_row(contact_name="Pat New"), columns=narrow),
    )
    host_client.post(_url("team_import_confirm", league))
    contact = TeamContact.objects.get()
    assert contact.name == "Pat New"
    assert contact.consent_at is None and contact.consent_by is None
    assert contact.consent_source == ""
    assert (contact.discord_handle, contact.phone, contact.keep_after_archive) == ("", "", False)


def test_reimport_under_another_name_with_consent_in_the_file_is_fresh_consent(
    host_client, host, league
):
    _upload(
        host_client,
        league,
        body=_contacts_body(
            _messaging_row(contact_name="Pat Old", contact_discord="pat.m", contact_consent="yes")
        ),
    )
    host_client.post(_url("team_import_confirm", league))
    first = TeamContact.objects.get()
    _upload(
        host_client,
        league,
        body=_contacts_body(
            _messaging_row(contact_name="Pat New", contact_discord="new.pat", contact_consent="yes")
        ),
    )
    host_client.post(_url("team_import_confirm", league))
    contact = TeamContact.objects.get()
    assert (contact.name, contact.discord_handle) == ("Pat New", "new.pat")
    assert contact.consent_at > first.consent_at and contact.consent_source == "csv_import"


def test_reimport_consent_no_clears_the_stored_values(host_client, league):
    _upload(
        host_client,
        league,
        body=_contacts_body(_messaging_row(contact_discord="pat.m", contact_consent="yes")),
    )
    host_client.post(_url("team_import_confirm", league))
    _upload(host_client, league, body=_contacts_body(_messaging_row(contact_consent="no")))
    host_client.post(_url("team_import_confirm", league))
    contact = TeamContact.objects.get()
    assert (contact.discord_handle, contact.consent_at) == ("", None)


def test_import_audit_log_never_holds_the_values(host_client, league):
    _upload(
        host_client,
        league,
        body=_contacts_body(
            _messaging_row(
                contact_discord="secretpat", contact_phone="+491512345678", contact_consent="yes"
            )
        ),
    )
    host_client.post(_url("team_import_confirm", league))
    dump = " ".join(
        f"{e.changes} {e.additional_data}"
        for e in LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(TeamContact)
        )
    )
    assert dump and "secretpat" not in dump and "1512345678" not in dump


def test_confirm_consumes_the_stash_that_holds_the_numbers(host_client, league):
    _upload(
        host_client,
        league,
        body=_contacts_body(_messaging_row(contact_phone="+491512345678", contact_consent="yes")),
    )
    assert _stash_key(league) in host_client.session
    host_client.post(_url("team_import_confirm", league))
    assert _stash_key(league) not in host_client.session


def test_upload_page_documents_the_messaging_columns(host_client, league):
    html = host_client.get(_url("team_import", league)).content.decode()
    for column in ("contact_discord", "contact_phone", "contact_consent", "contact_keep"):
        assert column in html


def test_example_download_has_messaging_cells_that_preview_cleanly(host_client, league):
    body = host_client.get(_url("team_import_template", league)).content
    html = _upload(host_client, league, body=body).content.decode()
    assert "Discord juergen.m" in html


def _seed_consented_pat(host_client, league):
    _upload(
        host_client,
        league,
        body=_contacts_body(
            _messaging_row(contact_name="Pat Old", contact_discord="pat.m", contact_consent="yes")
        ),
    )
    host_client.post(_url("team_import_confirm", league))
    return TeamContact.objects.get()


def _reupload(host_client, league, **cells):
    narrow = tuple(
        c
        for c in COLUMNS
        if c not in {"contact_discord", "contact_phone", "contact_consent", "contact_keep"}
    )
    return _upload(
        host_client, league, body=_contacts_body(_messaging_row(**cells), columns=narrow)
    )


def test_preview_counts_contacts_that_lose_consent_and_offers_choices(host_client, league):
    _seed_consented_pat(host_client, league)
    response = _reupload(host_client, league, contact_name="pat old ")
    body = response.content.decode()
    assert "1 contact loses consent" in body
    assert 'name="decision-' in body
    assert "Skip" in body and "Change" in body and "Replace" in body


def test_preview_without_a_loss_shows_no_warning(host_client, league):
    _seed_consented_pat(host_client, league)
    response = _reupload(host_client, league, contact_name="Pat Old")
    assert "lose consent" not in response.content.decode()


def _confirm(host_client, league, choice):
    stash = host_client.session[_stash_key(league)]
    [row] = [r for r in stash["rows"] if r["decisions"]]
    return host_client.post(
        _url("team_import_confirm", league), {f"decision-{row['row_number']}-0": choice}
    )


def test_default_choice_is_the_exact_replace(host_client, league):
    _seed_consented_pat(host_client, league)
    _reupload(host_client, league, contact_name="Pat New")
    host_client.post(_url("team_import_confirm", league))
    contact = TeamContact.objects.get()
    assert contact.name == "Pat New" and contact.consent_at is None


def test_choice_change_keeps_consent_and_takes_the_new_name(host_client, league):
    first = _seed_consented_pat(host_client, league)
    _reupload(host_client, league, contact_name="pat old ")
    _confirm(host_client, league, "change")
    contact = TeamContact.objects.get()
    assert contact.name == "pat old"
    assert contact.consent_at == first.consent_at and contact.discord_handle == "pat.m"


def test_choice_skip_leaves_the_stored_contact_untouched(host_client, league):
    first = _seed_consented_pat(host_client, league)
    _reupload(host_client, league, contact_name="Pat New")
    _confirm(host_client, league, "skip")
    contact = TeamContact.objects.get()
    assert (contact.pk, contact.name) == (first.pk, "Pat Old")
    assert contact.consent_at == first.consent_at


def test_choice_add_keeps_the_old_record_and_adds_the_line_as_new(host_client, league):
    first = _seed_consented_pat(host_client, league)
    _reupload(host_client, league, contact_name="Pat Old", contact_email="pat.new@example.org")
    _confirm(host_client, league, "add")
    old, new = TeamContact.objects.order_by("pk")
    assert old.pk == first.pk and old.consent_at == first.consent_at
    assert new.email == "pat.new@example.org" and new.consent_at is None


def test_an_unknown_choice_falls_back_to_replace(host_client, league):
    _seed_consented_pat(host_client, league)
    _reupload(host_client, league, contact_name="Pat New")
    _confirm(host_client, league, "bogus")
    assert TeamContact.objects.get().consent_at is None


def test_preview_confirm_names_what_existing_teams_lose(host_client, league):
    TeamFactory(league=league, name="Existing", country="DE", seed=3)
    response = _upload(host_client, league, "Existing,SK,2,,,,", "Brand New,US,,,,,")
    html = response.content.decode()
    assert "<strong>Replaces:</strong>" in html
    assert "1 existing team: Existing (country DE to SK; seed 3 to 2)" in html
    assert "plus 1 new team added" in html
    assert "blank cells" not in html  # new teams: the 'by' line names the additions


def test_preview_confirm_says_contacts_are_replaced(host_client, league):
    team = TeamFactory(league=league, name="Existing", country="DE")
    team.contacts.create(kind="mentor", name="Old", email="old@example.test")
    body = _contacts_body(
        {
            "name": "Existing",
            "country": "DE",
            "contact_kind": "mentor",
            "contact_name": "New",
            "contact_email": "new@example.test",
        }
    )
    response = host_client.post(_url("team_import", league), {"csv_file": _csv(body=body)})
    assert "contacts: 1 replaced by 1" in response.content.decode()
