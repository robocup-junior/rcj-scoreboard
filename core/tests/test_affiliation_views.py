"""Who sees a team's or referee's school and region, and how the CSV imports carry them."""

import csv
import io
import re

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import Team
from core.referees.csv_import import COLUMNS as REFEREE_COLUMNS
from core.teams.csv_import import COLUMNS as TEAM_COLUMNS
from core.tests.factories import TeamFactory
from core.tests.person_page_helpers import post_person_page
from soccer.models import Referee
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


@pytest.mark.parametrize(
    "role, sees",
    [
        # The team lists are not public (core.mixins.PUBLIC_PAGES): a linked referee is the low role.
        ("referee", False),
        ("soccer.inspector", False),
        ("soccer.committee", True),
        ("host", True),
        ("superuser", True),
    ],
)
def test_team_lists_show_school_and_region_only_to_staff(
    client_for, public_tournament, league, team, role, sees
):
    for url in (
        _team_url("team_list", league),
        _tournament_url("team_list_all", public_tournament),
    ):
        body = client_for(role).get(url).content.decode()
        assert "Blue Comets" in body
        assert (SCHOOL in body) is sees, (role, url)
        assert (OTHER_SCHOOL in body) is sees, (role, url)
        assert ("Germany" in body) is sees, (role, url)
        assert ("School / region" in body) is sees, (role, url)


@pytest.mark.parametrize("role", ["anon", "viewer", "soccer.committee", "host"])
def test_team_schedule_page_never_shows_school_or_region(
    client_for, public_tournament, league, team, role
):
    url = _team_url("team_schedule", league, team_pk=team.pk)
    body = client_for(role).get(url).content.decode()
    assert "Blue Comets" in body
    assert SCHOOL not in body
    assert "Germany" not in body


def test_public_tournament_pages_do_not_show_the_affiliation(
    client, public_tournament, league, team
):
    for url in ("/", f"/t/{public_tournament.slug}/"):
        body = client.get(url, follow=True).content.decode()
        assert SCHOOL not in body
        assert OTHER_SCHOOL not in body


# --- visibility: referees -------------------------------------------------------------------


@pytest.mark.parametrize(
    "role, sees",
    [
        ("referee", False),
        ("soccer.committee", True),
        ("host", True),
    ],
)
def test_referee_pages_show_school_and_region_only_to_referee_managers(
    client_for, public_tournament, role, sees
):
    referee = RefereeFactory(
        tournament=public_tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        organizations=[SCHOOL, OTHER_SCHOOL],
        regions=["slovakia", "japan"],
    )
    for url in (
        _tournament_url("referee_list", public_tournament),
        _tournament_url("referee_detail", public_tournament, pk=referee.pk),
    ):
        body = client_for(role).get(url, follow=True).content.decode()
        assert "Schulz" in body
        assert (SCHOOL in body) is sees, (role, url)
        assert (OTHER_SCHOOL in body) is sees, (role, url)
        if url.endswith("/referees/"):  # the list names them; the person's page shows them picked
            assert ("Slovakia, Japan" in body) is sees, (role, url)


# --- forms through the views ----------------------------------------------------------------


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


def test_team_form_shows_the_stored_values(host_client, league, team):
    body = host_client.get(_team_url("team_edit", league, pk=team.pk)).content.decode()
    assert f"{SCHOOL}; {OTHER_SCHOOL}" in body
    assert re.search(r'type="radio" name="home_region" value="germany"[^>]*checked', body)
    assert re.search(
        r'name="other_regions" value="austria"[^>]*checked', body
    )  # in "Other regions"
    assert 'aria-label="Home region"' in body and "Other regions" in body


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
    return client.post(_team_url("team_import_confirm", league), follow=True)


def test_team_import_creates_with_several_organizations_and_regions(host_client, league):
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
    team = Team.objects.get(league=league, name="Robo Wölfe")
    assert team.organizations == [SCHOOL, OTHER_SCHOOL]
    assert team.regions == ["new-zealand", "germany"]  # first is home


def test_team_import_update_replaces_and_blank_cells_leave_alone(host_client, league, team):
    _team_import(
        host_client,
        league,
        {"name": "Blue Comets", "organizations": "Only School", "regions": ""},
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


@pytest.mark.parametrize("cell", ["Atlantis", "usa;;nowhere"])
def test_team_import_refuses_an_unknown_region(host_client, league, cell):
    response = host_client.post(
        _team_url("team_import", league),
        {"csv_file": _team_csv({"name": "X", "regions": cell})},
    )
    html = response.content.decode()
    assert "Not an RCJ region" in html
    assert not Team.objects.filter(name="X").exists()


def test_team_import_refuses_more_than_five_regions(host_client, league):
    cell = "; ".join(["germany", "austria", "japan", "usa", "india", "france"])
    response = host_client.post(
        _team_url("team_import", league),
        {"csv_file": _team_csv({"name": "X", "regions": cell})},
    )
    assert "At most 5 regions" in response.content.decode()
    assert not Team.objects.filter(name="X").exists()


def test_team_import_template_carries_the_new_columns_and_uploads_unchanged(host_client, league):
    template = host_client.get(_team_url("team_import_template", league))
    body = template.content
    assert b"organizations,regions" in body
    response = host_client.post(
        _team_url("team_import", league),
        {"csv_file": SimpleUploadedFile("t.csv", body, content_type="text/csv")},
    )
    assert response.status_code == 200
    assert response.context["has_errors"] is False
    assert SCHOOL.encode() not in response.content  # example values are not ours
    assert b"Gymnasium Nord" in response.content


def test_team_import_works_without_the_affiliation_columns(host_client, league):
    header = "name,seed,start_number,mentor_name,mentor_email,members"
    host_client.post(
        _team_url("team_import", league),
        {"csv_file": SimpleUploadedFile("t.csv", f"{header}\nPlain,,,,,\n".encode())},
    )
    host_client.post(_team_url("team_import_confirm", league))
    team = Team.objects.get(name="Plain")
    assert (team.organizations, team.regions) == ([], [])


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


def test_referee_import_update_shows_before_and_after(host_client, tournament):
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


def test_referee_import_absent_columns_leave_the_affiliation_alone(host_client, tournament):
    mia = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        organizations=[SCHOOL],
        regions=["germany", "austria"],
    )
    _ref_upload(host_client, tournament, "Mia,Schulz,no", header="first_name,last_name,active")
    _ref_confirm(host_client, tournament, confirm_overwrite="on")
    mia.refresh_from_db()
    assert (mia.active, mia.organizations, mia.regions) == (
        False,
        [SCHOOL],
        ["germany", "austria"],
    )


def test_referee_import_unknown_region_is_a_row_error(host_client, tournament):
    response = _ref_upload(
        host_client,
        tournament,
        "Mia,Schulz,Germany; Atlantis",
        header="first_name,last_name,regions",
    )
    html = response.content.decode()
    assert "Not an RCJ region" in html
    assert not Referee.objects.filter(tournament=tournament).exists()


def test_referee_import_template_has_the_columns(host_client, tournament):
    body = host_client.get(_tournament_url("referee_import_template", tournament)).content.decode()
    header = body.splitlines()[0].split(",")
    assert "organizations" in header and "regions" in header
    response = host_client.post(
        _tournament_url("referee_import", tournament),
        {"file": SimpleUploadedFile("t.csv", body.encode())},
    )
    assert response.status_code == 200
    assert response.context["has_errors"] is False


def test_team_import_preview_shows_the_region_name_not_its_code(host_client, league):
    response = host_client.post(
        _team_url("team_import", league),
        {"csv_file": _team_csv({"name": "X", "regions": "new-zealand; germany"})},
    )
    html = response.content.decode()
    assert "New Zealand, Germany" in html
    assert "new-zealand" not in html
