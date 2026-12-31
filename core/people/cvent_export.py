"""The Cvent file (Shape 7): the accepted volunteers of an international event who register in
Cvent (not the local ones, those who come with a team or those with a problem to settle) and have not yet, in the 15 columns of the volunteer manager's
"Export CVENT CSV" (UTF-8 with a byte-order mark, CRLF, every cell quoted) and, last, whether they
asked for a visa letter that Cvent sends. Someone registered is listed again when they asked for
the letter after the last file. Downloading it changes nothing: the page's confirm button marks the
people sent (``core.people.registration.confirm_sent``)."""

import csv
import io
import re
from zoneinfo import ZoneInfo

from django.utils import timezone
from django_countries.fields import Country

from core.csv_safe import csv_safe
from core.mail.volunteer_texts import address
from core.people.registration import asks_cvent_for_letter, case_rows, leagues_and_sports
from core.people.registration_models import RegistrationCase
from core.regions import RCJ_REGIONS
from core.roles import Sport

HEADERS = (
    "Last Name",
    "First Name",
    "Email Address",
    "CC Email Address",
    "Registration Type",
    "RoboCup Organization Type",
    "RoboCup League",
    "Work Country",
    "Team Name",
    "Company",
    "Regional/League Representative",
    "Uploaded On",
    "File",
    "Last Modified",
    "CVENT_Status",
    "Visa Invitation Letter",
)
REGISTRATION_TYPE = "RoboCup Organization"
ORGANIZATION_TYPE = "Junior Volunteer"
#: The volunteer manager's fallback; a tournament has no contact address of its own.
REPRESENTATIVE = "junior_execs@lists.robocup.org"
NO_LEAGUE = "RoboCupJunior"
CVENT_STATUS = {
    RegistrationCase.State.REQUESTED: "Pending",
    RegistrationCase.State.SENT: "Processing",
    RegistrationCase.State.REGISTERED: "Registered",
}
#: Where Cvent's country name differs from the one the site shows (the volunteer manager's
#: ``rename_countries_to_cvent.sql``).
CVENT_COUNTRY = {
    "BN": "Brunei Darussalam",
    "CD": "Congo (Democratic Republic)",
    "CG": "Congo (Republic)",
    "CI": "Cote d'Ivoire",
    "CV": "Cabo Verde",
    "CZ": "Czechia",
    "KN": "Saint Kitts And Nevis",
    "KR": "Republic of Korea",
    "PS": "Palestine, State of",
    "RU": "Russian Federation",
    "TR": "Türkiye",
    "TW": "Taiwan (Province of China)",
    "US": "USA",
    "VA": "Vatican City State (Holy See)",
    "VC": "Saint Vincent",
}

_PREFIX = re.compile(r"^robocupjunior(?:\s*-\s*)?", re.IGNORECASE)
_SUBLEAGUES = {
    "Rescue League": re.compile(
        r"^rescue(?:\s+league)?(?:\s*-\s*|\s+)(line|maze|simulation)$", re.IGNORECASE
    ),
    "Soccer League": re.compile(
        r"^soccer(?:\s+league)?(?:\s*-\s*|\s+)(infrared|vision)$", re.IGNORECASE
    ),
}
_LEAGUES = {
    "Rescue League": re.compile(r"^rescue(?:\s+league)?$", re.IGNORECASE),
    "Soccer League": re.compile(r"^soccer(?:\s+league)?$", re.IGNORECASE),
    "OnStage League": re.compile(r"^on\s*stage(?:\s+league)?$", re.IGNORECASE),
}


def country_code(person) -> str:
    """The country the file names: the one on record, else that of their region (the application
    asks for the region); empty for a region of no or several countries."""
    if person.country:
        return person.country.code
    region = next((region for region in RCJ_REGIONS if region.slug == person.region), None)
    return region.country_codes[0] if region and len(region.country_codes) == 1 else ""


def cvent_league(name: str) -> str:
    """A league name as Cvent lists it ("Rescue Line" → "RoboCupJunior - Rescue League - Line"),
    the volunteer manager's ``formatRoboCupLeagueName``."""
    rest = _PREFIX.sub("", name.strip()).strip()
    if not rest:
        return NO_LEAGUE
    normalized = re.sub(r"\s+", " ", re.sub(r"\s*-\s*", " - ", rest)).strip()
    for league, pattern in _SUBLEAGUES.items():
        if match := pattern.match(normalized):
            return f"{NO_LEAGUE} - {league} - {match[1].capitalize()}"
    for league, pattern in _LEAGUES.items():
        if pattern.match(normalized):
            return f"{NO_LEAGUE} - {league}"
    return f"{NO_LEAGUE} - {normalized}"


def person_league(person) -> str:
    """The one league ``person`` works in when no role is in another sport, else the one sport,
    else just RoboCupJunior."""
    leagues, sports = leagues_and_sports(person)
    if len(leagues) == 1 and len(sports) <= 1:
        return cvent_league(leagues.pop())
    if len(sports) == 1:
        return cvent_league(Sport(sports.pop()).label)
    return NO_LEAGUE


def file_name(now) -> str:
    """``<yyyyMMdd_HHmmss>_<year>_volunteer_registration.csv`` at ``now``."""
    return f"{now:%Y%m%d_%H%M%S}_{now:%Y}_volunteer_registration.csv"


def cvent_file(tournament) -> tuple[str, bytes, list[int], list[int]]:
    """The file name, the bytes of ``tournament``'s Cvent file, dated in its time zone, the ids of
    the people it lists, and of those it says asked for a visa letter."""
    zone = ZoneInfo(tournament.timezone)
    now = timezone.localtime(timezone=zone)
    name = file_name(now)
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(HEADERS)
    rows = case_rows(tournament, open_only=True)
    letters = []
    for row in rows:
        person, case = row.person, row.case
        asks_for_letter = asks_cvent_for_letter(person)
        if asks_for_letter:
            letters.append(person.pk)
        applied = timezone.localtime(person.applied_at, zone) if person.applied_at else now
        modified = timezone.localtime(case.updated_at, zone) if case else now
        code = country_code(person)
        writer.writerow(
            [
                csv_safe(person.last_name),
                csv_safe(person.first_name),
                csv_safe(address(person)),
                "",
                REGISTRATION_TYPE,
                ORGANIZATION_TYPE,
                person_league(person),
                CVENT_COUNTRY.get(code, Country(code).name) if code else "",
                "",
                "",
                REPRESENTATIVE,
                f"{applied:%Y-%m-%d}",
                name,
                f"{modified:%Y-%m-%d %H:%M:%S}",
                CVENT_STATUS[row.state],
                "Yes" if asks_for_letter else "No",
            ]
        )
    content = ("\ufeff" + out.getvalue()).encode("utf-8")
    return name, content, [row.person.pk for row in rows], letters
