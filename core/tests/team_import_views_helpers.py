"""Helpers shared between tests, moved out of ``test_team_import_views``."""

import csv
import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import TeamContact
from core.teams.csv_import import COLUMNS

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


def _contacts_body(*rows: dict, columns=COLUMNS) -> bytes:
    """A file with every column; ``rows`` give the nonblank cells."""
    out = io.StringIO()
    writer = csv.DictWriter(out, columns, restval="")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


# Discord / phone / consent columns (#384).
def _messaging_row(**cells):
    return {
        "name": "Team",
        "contact_kind": "mentor",
        "contact_email": "pat@example.org",
        **cells,
    }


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


def _confirm(host_client, league, choice):
    stash = host_client.session[_stash_key(league)]
    [row] = [r for r in stash["rows"] if r["decisions"]]
    return host_client.post(
        _url("team_import_confirm", league), {f"decision-{row['row_number']}-0": choice}
    )
