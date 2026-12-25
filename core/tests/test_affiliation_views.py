"""Who sees a team's or referee's school and region, and how the CSV imports carry them."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import Team
from core.teams.csv_import import COLUMNS as TEAM_COLUMNS
from core.tests.factories import TeamFactory
from core.tests.person_page_helpers import post_person_page
from core.tests.team_import_views_helpers import _confirm_preview
from soccer.models import Referee
from soccer.referees.csv_import import COLUMNS as REFEREE_COLUMNS
from soccer.tests.factories import RefereeFactory
from tests.helpers import team_edit_token

pytestmark = pytest.mark.django_db

SCHOOL = "Gymnasium Nordlicht"
OTHER_SCHOOL = "Robo Club Zilina"
BLANK = {
    "contacts-TOTAL_FORMS": "0",
    "contacts-INITIAL_FORMS": "0",
    "start_number": "",
    "seed": "",
}


def _team_url(name, league, **kwargs):
    return reverse(
        f"tournament:{name}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, **kwargs},
    )


def _tournament_url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def team(league):
    return TeamFactory(
        league=league,
        name="Blue Comets",
        organizations=[SCHOOL, OTHER_SCHOOL],
        regions=["germany", "austria"],
    )


# --- visibility: teams ----------------------------------------------------------------------


@pytest.mark.sweep
def test_affiliation_is_shown_only_to_staff(client_for, public_tournament, league, client, team):
    # The team lists are not public (core.mixins.PUBLIC_PAGES): a linked referee is the low role.
    both = _team_url("team_list", league), _tournament_url("team_list_all", public_tournament)
    for role, sees in (("referee", False), ("soccer.committee", True), ("host", True)):
        # Both lists for the low role and the host, the all-teams list alone for the committee.
        for url in both[1:] if role == "soccer.committee" else both:
            body = client_for(role).get(url).content.decode()
            assert "Blue Comets" in body
            assert (SCHOOL in body) is sees, (role, url)
            assert (OTHER_SCHOOL in body) is sees, (role, url)
            assert ("Germany" in body) is sees, (role, url)
            assert ("School / region" in body) is sees, (role, url)

    # The team's schedule page and the public pages never show it.
    url = _team_url("team_schedule", league, team_pk=team.pk)
    body = client_for("host").get(url).content.decode()
    assert "Blue Comets" in body
    assert SCHOOL not in body and "Germany" not in body
    for url in ("/", f"/t/{public_tournament.slug}/"):
        body = client.get(url, follow=True).content.decode()
        assert SCHOOL not in body and OTHER_SCHOOL not in body

    # Referee pages show them to referee managers only.
    referee = RefereeFactory(
        tournament=public_tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        organizations=[SCHOOL, OTHER_SCHOOL],
        regions=["slovakia", "japan"],
    )
    detail = _tournament_url("referee_detail", public_tournament, pk=referee.pk)
    for role, sees in (("referee", False), ("soccer.committee", True), ("host", True)):
        for url in (
            (_tournament_url("referee_list", public_tournament),)
            if role == "soccer.committee"
            else (_tournament_url("referee_list", public_tournament), detail)
        ):
            body = client_for(role).get(url, follow=True).content.decode()
            assert "Schulz" in body
            assert (SCHOOL in body) is sees, (role, url)
            assert (OTHER_SCHOOL in body) is sees, (role, url)
            if url.endswith("/referees/"):  # the list names them; the person's page picks them
                assert ("Slovakia, Japan" in body) is sees, (role, url)


# --- forms through the views ----------------------------------------------------------------


@pytest.mark.sweep
def test_host_edits_a_team_affiliation_through_the_form(host_client, league, team):
    response = host_client.post(
        _team_url("team_edit", league, pk=team.pk),
        {
            "token": team_edit_token(team),
            "name": "Blue Comets",
            "organizations": f" {SCHOOL} ; New School ;{SCHOOL.lower()}",
            "home_region": "usa",
            "other_regions": ["canada", "usa"],
            **BLANK,
        },
    )
    assert response.status_code == 302
    team.refresh_from_db()
    assert team.organizations == [SCHOOL, "New School"]
    assert team.regions == ["usa", "canada"]
    entry = LogEntry.objects.get_for_object(team).filter(action=LogEntry.Action.UPDATE).first()
    assert entry is not None and "organizations" in entry.changes


def test_host_edits_a_referee_affiliation_through_the_person_page(host_client, tournament):
    referee = RefereeFactory(tournament=tournament)
    response = post_person_page(
        host_client,
        tournament,
        referee.person,
        {
            "organizations": f"{SCHOOL}; {OTHER_SCHOOL}",
            "home_region": "slovakia",
            "other_regions": ["japan"],
        },
    )
    assert response.status_code == 302, response.content[:300]
    referee.refresh_from_db()
    assert referee.organizations == [SCHOOL, OTHER_SCHOOL]
    assert referee.regions == ["slovakia", "japan"]


# --- team CSV import ------------------------------------------------------------------------


def _team_csv(*rows: dict) -> SimpleUploadedFile:
    out = io.StringIO()
    writer = csv.DictWriter(out, TEAM_COLUMNS, restval="")
    writer.writeheader()
    writer.writerows(rows)
    return SimpleUploadedFile("teams.csv", out.getvalue().encode(), content_type="text/csv")


def _team_import(client, league, *rows):
    client.post(_team_url("team_import", league), {"csv_file": _team_csv(*rows)})
    return _confirm_preview(client, league, follow=True)


def test_team_import_reads_several_organizations_and_regions_and_refuses_bad_ones(
    host_client, league, team
):
    response = _team_import(
        host_client,
        league,
        {
            "name": "Robo Wölfe",
            "organizations": f" {SCHOOL} ;{OTHER_SCHOOL}; {SCHOOL.upper()}",
            "regions": "New Zealand; germany; new-zealand",
        },
    )
    assert "Import complete: 1 created, 0 updated." in [
        m.message for m in response.context["messages"]
    ]
    created = Team.objects.get(league=league, name="Robo Wölfe")
    assert created.organizations == [SCHOOL, OTHER_SCHOOL]
    assert created.regions == ["new-zealand", "germany"]  # first is home

    # An update replaces, and a blank cell leaves the value alone.
    _team_import(
        host_client, league, {"name": "Blue Comets", "organizations": "Only School", "regions": ""}
    )
    team.refresh_from_db()
    assert team.organizations == ["Only School"]
    assert team.regions == ["germany", "austria"]  # blank regions cell: left alone
    _team_import(host_client, league, {"name": "Blue Comets", "regions": "japan; usa"})
    team.refresh_from_db()
    assert team.organizations == ["Only School"]  # blank organizations cell: left alone
    assert team.regions == ["japan", "usa"]
    entries = LogEntry.objects.get_for_object(team).filter(action=LogEntry.Action.UPDATE)
    assert entries.count() == 2

    for cell, said in (
        ("Atlantis", "Not an RCJ region"),
        ("; ".join(["germany", "austria", "japan", "usa", "india", "france"]), "At most 5 regions"),
    ):
        response = host_client.post(
            _team_url("team_import", league),
            {"csv_file": _team_csv({"name": "X", "regions": cell})},
        )
        assert said in response.content.decode(), cell
        assert not Team.objects.filter(name="X").exists(), cell

    # The preview shows the region name, not its code.
    response = host_client.post(
        _team_url("team_import", league),
        {"csv_file": _team_csv({"name": "X", "regions": "new-zealand; germany"})},
    )
    html = response.content.decode()
    assert "New Zealand, Germany" in html and "new-zealand" not in html


def test_team_import_template_carries_the_new_columns_and_files_without_them_still_import(
    host_client, league
):
    # The template carries the new columns and uploads unchanged.
    body = host_client.get(_team_url("team_import_template", league)).content
    assert b"organizations,regions" in body
    response = host_client.post(
        _team_url("team_import", league),
        {"csv_file": SimpleUploadedFile("t.csv", body, content_type="text/csv")},
    )
    assert response.status_code == 200
    assert response.context["has_errors"] is False
    assert SCHOOL.encode() not in response.content  # example values are not ours
    assert b"Gymnasium Nord" in response.content

    # A file without the affiliation columns still imports.
    header = "name,seed,start_number,mentor_name,mentor_email,members"
    host_client.post(
        _team_url("team_import", league),
        {"csv_file": SimpleUploadedFile("t.csv", f"{header}\nPlain,,,,,\n".encode())},
    )
    _confirm_preview(host_client, league)
    plain = Team.objects.get(name="Plain")
    assert (plain.organizations, plain.regions) == ([], [])


# --- referee CSV import ---------------------------------------------------------------------


def _ref_upload(client, tournament, *rows, header=None):
    header = header or ",".join(REFEREE_COLUMNS)
    body = (header + "\n" + "".join(f"{row}\n" for row in rows)).encode()
    return client.post(
        _tournament_url("referee_import", tournament),
        {"file": SimpleUploadedFile("refs.csv", body)},
    )


def _ref_confirm(client, tournament, **data):
    stash = client.session.get(f"referee_import:{tournament.pk}") or {}
    data.setdefault("preview_id", stash.get("preview_id", ""))
    return client.post(_tournament_url("referee_import_confirm", tournament), data, follow=True)


def test_referee_import_round_trips_several_organizations_and_regions(host_client, tournament):
    header = "first_name,last_name,organizations,regions"
    row = f'Mia,Schulz,"{SCHOOL}; {OTHER_SCHOOL}; {SCHOOL.lower()}","Slovakia; germany"'
    _ref_upload(host_client, tournament, row, "Tim,Roth,,", header=header)
    _ref_confirm(host_client, tournament)
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    tim = Referee.objects.get(tournament=tournament, person__first_name="Tim")
    assert (mia.organizations, mia.regions) == ([SCHOOL, OTHER_SCHOOL], ["slovakia", "germany"])
    assert (tim.organizations, tim.regions) == ([], [])

    # Same file again: nothing to import.
    response = _ref_upload(host_client, tournament, row, "Tim,Roth,,", header=header)
    assert b"Nothing to import" in response.content


def test_referee_import_updates_keep_absent_columns_and_refuse_unknown_regions(
    host_client, tournament
):
    RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        organizations=[SCHOOL],
        regions=["germany"],
    )
    response = _ref_upload(
        host_client,
        tournament,
        f'Mia,Schulz,"{SCHOOL}; {OTHER_SCHOOL}","Japan; Germany"',
        header="first_name,last_name,organizations,regions",
    )
    html = response.content.decode()
    assert f"organizations {SCHOOL} → {SCHOOL}; {OTHER_SCHOOL}" in html
    assert "regions Germany → Japan; Germany" in html
    _ref_confirm(host_client, tournament, confirm_overwrite="on")
    mia = Referee.objects.get(tournament=tournament, person__first_name="Mia")
    assert (mia.organizations, mia.regions) == ([SCHOOL, OTHER_SCHOOL], ["japan", "germany"])
    entry = LogEntry.objects.get_for_object(mia).filter(action=LogEntry.Action.UPDATE).first()
    assert set(entry.changes) >= {"organizations", "regions"}

    # A file without the affiliation columns leaves them alone.
    _ref_upload(host_client, tournament, "Mia,Schulz,no", header="first_name,last_name,active")
    _ref_confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert (mia.active, mia.organizations, mia.regions) == (
        False,
        [SCHOOL, OTHER_SCHOOL],
        ["japan", "germany"],
    )

    # An unknown region is a row error.
    response = _ref_upload(
        host_client,
        tournament,
        "Nina,Roth,Germany; Atlantis",
        header="first_name,last_name,regions",
    )
    assert "Not an RCJ region" in response.content.decode()
    assert not Referee.objects.filter(person__first_name="Nina").exists()

    # The template has the columns and uploads unchanged.
    body = host_client.get(_tournament_url("referee_import_template", tournament)).content.decode()
    header = body.splitlines()[0].split(",")
    assert "organizations" in header and "regions" in header
    response = host_client.post(
        _tournament_url("referee_import", tournament),
        {"file": SimpleUploadedFile("t.csv", body.encode())},
    )
    assert response.status_code == 200
    assert response.context["has_errors"] is False
