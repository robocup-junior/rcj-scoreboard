"""Team CSV import: upload + preview, and the transactional confirm."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from core.models import Team, TeamContact
from core.teams.csv_import import COLUMNS
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from core.tests.team_import_views_helpers import (
    HEADER,
    _confirm,
    _confirm_preview,
    _contacts_body,
    _messaging_row,
    _reupload,
    _seed_consented_pat,
    _stash_key,
    _upload,
    _url,
)

pytestmark = pytest.mark.django_db


def _import(client, league, *rows):
    """Upload rows, then confirm; returns the followed confirm response."""
    _upload(client, league, *rows)
    return _confirm_preview(client, league, follow=True)


def _flash(response):
    return [m.message for m in response.context["messages"]]


def _contacts(team):
    return set(team.contacts.values_list("kind", "name", "email"))


NARROW = tuple(
    c
    for c in COLUMNS
    if c not in {"contact_discord", "contact_phone", "contact_consent", "contact_keep"}
)


def test_upload_page_file_errors_and_previews_stash_nothing_until_valid(host_client, league):
    page = host_client.get(_url("team_import", league)).content.decode()
    assert _url("team_import_template", league) in page
    assert "What goes in each column" in page
    for column in ("contact_discord", "contact_phone", "contact_consent", "contact_keep"):
        assert column in page

    for kwargs, expected in (
        ({"body": b"country\nSK\n"}, b"Missing columns"),
        ({"body": b"x" * (1024 * 1024 + 1)}, b"File too large"),
    ):
        response = _upload(host_client, league, **kwargs)
        assert response.status_code == 400 and expected in response.content, expected
        assert _stash_key(league) not in host_client.session, expected
    response = _upload(host_client, league, "Alice,SK,,,,,", "Bob,,x,,,,")
    assert b"Alice" in response.content and b"Bob" in response.content
    assert b"Confirm import" not in response.content
    assert _stash_key(league) not in host_client.session
    # A contact line with an unknown kind blocks the whole import.
    body = _contacts_body(
        {"name": "Team", "contact_kind": "mentor", "contact_email": "pat@x.test"},
        {"contact_kind": "coach", "contact_name": "Sam", "contact_email": "sam@x.test"},
    )
    response = _upload(host_client, league, body=body)
    assert b"choose mentor or member." in response.content
    assert b"Confirm import" not in response.content
    assert _stash_key(league) not in host_client.session
    # Messaging cells (Discord, phone, consent) are checked row by row (#384).
    for cells, message in (
        ({"contact_phone": "+491512345678"}, "needs contact_consent = yes"),
        ({"contact_keep": "yes"}, "contact_keep = yes needs contact_consent"),
        ({"contact_consent": "maybe"}, "use yes or no"),
        ({"contact_phone": "12", "contact_consent": "yes"}, "country code"),
        ({"contact_discord": "a b", "contact_consent": "yes"}, "Discord username"),
    ):
        response = _upload(host_client, league, body=_contacts_body(_messaging_row(**cells)))
        assert message in response.content.decode(), message
        assert _stash_key(league) not in host_client.session, message

    # Valid rows stash per league, and the preview says what an existing team loses.
    TeamFactory(league=league, name="Existing", seed=3)
    response = _upload(host_client, league, "Existing,SK,2,,,,", "Brand New,US,,,,,")
    html = response.content.decode()
    assert "Confirm import" in html and "1 new" in html and "1 update" in html
    assert "<strong>Replaces:</strong>" in html
    assert "1 existing team: Existing (seed 3 to 2; region empty to slovakia)" in html
    assert "plus 1 new team added" in html
    assert "blank cells" not in html  # new teams: the 'by' line names the additions
    other = LeagueFactory(tournament=league.tournament, abbrev="BB")
    _upload(host_client, other, "Bob,US,,,,,")
    stash = host_client.session[_stash_key(league)]
    assert stash["summary"] == {"create": 1, "update": 1, "error": 0}
    assert len(stash["rows"]) == 2
    assert host_client.session[_stash_key(other)]["rows"][0]["data"]["name"] == "Bob"


def test_an_old_preview_never_imports_another_file(host_client, league):
    _upload(host_client, league, "Old,SK,,,,,")
    old_id = host_client.session[_stash_key(league)]["preview_id"]
    page = _upload(host_client, league, "New,SK,,,,,")
    new_id = host_client.session[_stash_key(league)]["preview_id"]
    assert f'name="preview_id" value="{new_id}"' in page.content.decode()

    # The older tab imports nothing and leaves the newer preview usable.
    stale = _confirm_preview(host_client, league, {"preview_id": old_id}, follow=True)
    assert stale.redirect_chain == [(_url("team_import", league), 302)]
    assert not league.teams.exists()
    _confirm_preview(host_client, league)
    assert [t.name for t in league.teams.all()] == ["New"]

    # A failing upload drops the preview before it.
    for failing in ({"body": b"country\nSK\n"}, {"body": f"{HEADER}\nBad,,x,,,,\n".encode()}):
        _upload(host_client, league, "Late,SK,,,,,")
        _upload(host_client, league, **failing)
        assert _stash_key(league) not in host_client.session


@pytest.mark.sweep
def test_confirm_creates_updates_and_rolls_back(host_client, league):
    response = _confirm_preview(host_client, league)
    assert response.status_code == 302 and response.url == _url("team_import", league)

    response = _import(
        host_client, league, "Alice,SK,,,,,", "Bob,US,1,7,Mentor,bob@example.test,Jr"
    )
    assert response.redirect_chain == [(_url("team_list", league), 302)]
    bob = Team.objects.get(league=league, name="Bob")
    assert (bob.seed, bob.start_number, bob.mentor_email) == (1, 7, "bob@example.test")
    alice = Team.objects.get(league=league, name="Alice")
    assert LogEntry.Action.CREATE in {e.action for e in LogEntry.objects.get_for_object(alice)}
    assert _stash_key(league) not in host_client.session

    # A sparse update keeps blank cells.
    existing = TeamFactory(
        league=league, name="Carol", regions=["japan"], mentor_name="Keep Me", start_number=42
    )
    _import(host_client, league, "Carol,,,,New Mentor,,")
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

    # "ö" written as two code points (macOS exports) is the same team, not a second one.
    woelfe = TeamFactory(league=league, name="Robo Wölfe")
    _import(host_client, league, "Robo Wo\u0308lfe,,,,Ada,,")
    woelfe.refresh_from_db()
    assert (woelfe.name, woelfe.mentor_name) == ("Robo Wölfe", "Ada")
    assert league.teams.filter(name__startswith="Robo").count() == 1
    woelfe.delete()

    # Rolls back on an integrity error (a start number taken after the preview) ...
    _upload(host_client, league, "Dan,SK,,,,,", "Eve,US,,9,,,")
    TeamFactory(league=league, name="Intruder", start_number=9)  # races Eve's start number
    response = _confirm_preview(host_client, league, follow=True)
    assert response.redirect_chain == [(_url("team_import", league), 302)]
    assert not Team.objects.filter(name__in=["Dan", "Eve"]).exists()
    assert _stash_key(league) not in host_client.session
    messages = _flash(response)
    assert any("row 3" in m and "Eve" in m for m in messages), messages
    assert any("another constraint collision" in m for m in messages), messages
    assert not any("UNIQUE constraint failed" in m for m in messages), messages

    # Two teams can swap their start numbers, and a new team can take one that is given up.
    alice.start_number = 8
    alice.save()
    _import(host_client, league, "Alice,,,7,,,", "Bob,,,8,,,", "Carol,,,43,,,", "Hal,US,,42,,,")
    assert dict(league.teams.values_list("name", "start_number")) == {
        "Alice": 7,
        "Bob": 8,
        "Carol": 43,
        "Hal": 42,
        "Intruder": 9,
    }

    # ... and when an update target was deleted after the preview.
    gone = TeamFactory(league=league, name="Frank")
    _upload(host_client, league, "Frank,SK,,,,,", "Grace,US,,,,,")
    gone.delete()
    response = _confirm_preview(host_client, league, follow=True)
    assert response.redirect_chain == [(_url("team_import", league), 302)]
    assert any("deleted after preview" in m for m in _flash(response))
    assert not Team.objects.filter(name__in=["Frank", "Grace"]).exists()
    assert _stash_key(league) not in host_client.session


@pytest.mark.sweep
def test_contact_lines_replace_keep_and_import_the_example(host_client, host, league):
    # Contact lines replace the team's contacts, and each change is audited.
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
    response = _upload(host_client, league, body=body)
    assert "contacts: 1 replaced by 2" in response.content.decode()
    _confirm_preview(host_client, league)
    pat_and_alex = {
        ("mentor", "Pat", "pat@example.org"),
        ("member", "Alex", "alex@example.org"),
    }
    assert _contacts(team) == pat_and_alex
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(TeamContact), actor=host
    )
    assert sorted((e.action, e.object_repr) for e in entries) == [
        (LogEntry.Action.CREATE, "Alex"),
        (LogEntry.Action.CREATE, "Pat"),
        (LogEntry.Action.DELETE, "Old"),
    ]
    # A team without contact lines keeps its contacts.
    _upload(host_client, league, body=_contacts_body({"name": "Team", "seed": "3"}))
    _confirm_preview(host_client, league)
    team.refresh_from_db()
    assert team.seed == 3 and _contacts(team) == pat_and_alex

    # The preview groups contact lines under their team.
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

    # A contacts cell with Windows line endings still imports.
    contacts = "mentor|Pat|PAT@example.org\r\n  member  |   |  alex@example.org  \r\n"
    body = _contacts_body({"name": "Winteam", "contacts": contacts}, columns=(*COLUMNS, "contacts"))
    assert b"\r\n  member" in body  # inside the quoted cell, next to CRLF row ends
    _upload(host_client, league, body=body)
    _confirm_preview(host_client, league)
    assert _contacts(Team.objects.get(league=league, name="Winteam")) == {
        ("mentor", "Pat", "pat@example.org"),
        ("member", "", "alex@example.org"),
    }

    # One address may be a contact of several teams.
    TeamFactory(league=league, name="Elsewhere").contacts.create(email="shared@example.org")
    contact = {"contact_kind": "mentor", "contact_email": "shared@example.org"}
    body = _contacts_body({"name": "One", **contact}, {"name": "Two", **contact})
    _upload(host_client, league, body=body)
    assert host_client.session[_stash_key(league)]["summary"]["error"] == 0
    _confirm_preview(host_client, league)
    teams = TeamContact.objects.filter(email="shared@example.org")
    assert sorted(teams.values_list("team__name", flat=True)) == ["Elsewhere", "One", "Two"]

    # The example download is a BOM'd CSV with the import header, and importing it unchanged
    # creates its teams and contacts.
    response = host_client.get(_url("team_import_template", league))
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"] == 'attachment; filename="teams-IR-example.csv"'
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert tuple(rows[0]) == COLUMNS
    assert len(rows) == 6 and all(len(row) == len(COLUMNS) for row in rows)
    response = _upload(host_client, league, body=response.content)
    assert response.status_code == 200
    assert response.content.count(b'<span class="badge bg-secondary">Contact</span>') == 2
    summary = host_client.session[_stash_key(league)]["summary"]
    assert summary == {"create": 3, "update": 0, "error": 0}
    assert "Discord juergen.m" in response.content.decode()
    response = _confirm_preview(host_client, league, follow=True)
    assert "Import complete: 3 created" in _flash(response)[0]
    teams = {
        t.name: t
        for t in Team.objects.filter(
            league=league, name__in=["Robo Wölfe", "Žilina Bots", "Sakura Robotics"]
        )
    }
    assert len(teams) == 3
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


@pytest.mark.sweep
def test_messaging_cells_consent_and_reimports(host_client, host, league):
    """One contact through its import history: consent is recorded, kept when the new cells are
    absent, and cleared (or renewed) when the same address comes back under another name."""
    # Values are normalised (@Pat.M, 0049 ...), and the preview shows them to staff.
    raw = _messaging_row(
        name="Raw",
        contact_email="raw@example.org",
        contact_discord="@Pat.M",
        contact_phone="0049 151 234 5678",
        contact_consent="yes",
        contact_keep="yes",
    )
    _upload(host_client, league, body=_contacts_body(raw))
    _confirm_preview(host_client, league)
    contact = TeamContact.objects.get(email="raw@example.org")
    assert (contact.discord_handle, contact.phone) == ("pat.m", "+491512345678")
    assert contact.keep_after_archive is True
    assert contact.consent_source == "csv_import" and contact.consent_by == host
    assert contact.consent_at is not None
    row = _messaging_row(
        contact_name="Pat Old",
        contact_discord="pat.m",
        contact_phone="+491512345678",
        contact_consent="yes",
    )
    html = _upload(host_client, league, body=_contacts_body(row)).content.decode()
    assert "Discord pat.m" in html and "+491512345678" in html and "deleted on archive" in html
    row["contact_keep"] = "yes"
    _upload(host_client, league, body=_contacts_body(row))
    _confirm_preview(host_client, league)
    contact = TeamContact.objects.get(email="pat@example.org")
    first = contact

    def reimport(narrow=True, **cells):
        columns = NARROW if narrow else COLUMNS
        _upload(host_client, league, body=_contacts_body(_messaging_row(**cells), columns=columns))
        _confirm_preview(host_client, league)
        return TeamContact.objects.get(email="pat@example.org")

    # A file without the new cells keeps what is stored.
    other = UserFactory()
    first.consent_by = other
    first.save()
    contact = reimport(contact_name="Pat Old")
    assert (contact.discord_handle, contact.phone) == ("pat.m", "+491512345678")
    assert contact.keep_after_archive is True
    assert contact.consent_by == other and contact.consent_at == first.consent_at
    # Another name with consent in the file is a fresh consent.
    contact = reimport(
        narrow=False, contact_name="Pat New", contact_discord="new.pat", contact_consent="yes"
    )
    assert (contact.name, contact.discord_handle) == ("Pat New", "new.pat")
    assert contact.consent_at > first.consent_at and contact.consent_source == "csv_import"
    # Another name without it is another person: consent and values are cleared.
    contact = reimport(contact_name="Pat Newest")
    assert contact.name == "Pat Newest"
    assert contact.consent_at is None and contact.consent_by is None
    assert contact.consent_source == ""
    assert (contact.discord_handle, contact.phone, contact.keep_after_archive) == ("", "", False)
    # consent = no clears the stored values.
    reimport(
        narrow=False,
        contact_name="Pat Newest",
        contact_discord="secretpat",
        contact_phone="+491512345678",
        contact_consent="yes",
    )
    assert TeamContact.objects.get(email="pat@example.org").discord_handle == "secretpat"
    contact = reimport(narrow=False, contact_name="Pat Newest", contact_consent="no")
    assert (contact.discord_handle, contact.consent_at) == ("", None)
    # The audit log never holds the values.
    dump = " ".join(
        f"{e.changes} {e.additional_data}"
        for e in LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(TeamContact)
        )
    )
    assert dump and "secretpat" not in dump and "1512345678" not in dump


def test_consent_loss_is_previewed_and_each_choice_is_applied(host_client, league):
    first = _seed_consented_pat(host_client, league)
    body = _reupload(host_client, league, contact_name="pat old ").content.decode()
    assert "1 contact loses consent" in body
    assert 'name="decision-' in body
    assert "Skip" in body and "Change" in body and "Replace" in body
    response = _reupload(host_client, league, contact_name="Pat Old")
    assert "lose consent" not in response.content.decode()  # an exact match loses nothing

    _reupload(host_client, league, contact_name="pat old ")
    _confirm(host_client, league, "change")
    changed = TeamContact.objects.get()
    assert changed.name == "pat old"
    assert changed.consent_at == first.consent_at and changed.discord_handle == "pat.m"

    _reupload(host_client, league, contact_name="Pat New")
    _confirm(host_client, league, "skip")
    contact = TeamContact.objects.get()
    assert (contact.pk, contact.name) == (changed.pk, "pat old")
    assert contact.consent_at == first.consent_at

    _reupload(host_client, league, contact_name="pat old", contact_email="pat.new@example.org")
    _confirm(host_client, league, "add")
    old, new = TeamContact.objects.order_by("pk")
    assert old.pk == changed.pk and old.consent_at == first.consent_at
    assert new.email == "pat.new@example.org" and new.consent_at is None

    _reupload(host_client, league, contact_name="Pat New")
    _confirm(host_client, league, "bogus")  # an unknown choice falls back to replace
    assert TeamContact.objects.get().consent_at is None
