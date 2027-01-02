"""Badge and standings artwork as files under MEDIA_ROOT (#748).

Each file sits in its tournament's folder, ``badges/<tournament pk>/`` or
``standings/<tournament pk>/``, under a name with a fresh UUID. Nothing overwrites or deletes a
file there: replacing or removing artwork stores a new name on the row, and the old name stays
in the Activity entry that recorded the change. The folders go only with their tournament
(``_delete_tournament_files``). So every file in a tournament's folders is that tournament's
artwork, current or replaced, and a name that matches ``owned`` for the tournament is all the
download view (``core.views.artwork_files``) has to check.

The originals (``-original`` names) are what the host uploaded: a PDF, PNG or JPEG nobody
renders. They are only ever sent as a download.
"""

import logging
import re
import uuid
from pathlib import PurePosixPath

from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _

from core.storage import delete_storage_folder_on_commit

logger = logging.getLogger(__name__)

FOLDERS = ("badges", "standings")
#: The file types the download view sends, by extension.
CONTENT_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".pdf": "application/pdf"}
_NAME = re.compile(r"(badges|standings)/(\d+)/[\w-]+\.(png|jpg|pdf)", re.ASCII)
MISSING = _("The artwork file is missing on the server. Upload the artwork again.")


def _name(folder: str, tournament_id: int, prefix: str, filename: str) -> str:
    """``filename`` is ``artwork.png`` or ``original.<ext>``: only its stem and extension count."""
    path = PurePosixPath(filename)
    original = "-original" if path.stem == "original" else ""
    return f"{folder}/{tournament_id}/{prefix}{uuid.uuid4().hex}{original}{path.suffix.lower()}"


def badge_path(kind, filename: str) -> str:
    """``badges/<tournament>/<key>-<uuid>[-original].<ext>``: the key names the kind in a
    listing and exists before the row has a primary key."""
    return _name("badges", kind.tournament_id, f"{kind.key}-", filename)


def standings_path(template, filename: str) -> str:
    """``standings/<tournament>/<uuid>[-original].<ext>``."""
    return _name("standings", template.tournament_id, "", filename)


def original_ext(data: bytes) -> str:
    """The extension of an upload the artwork renderer accepted (a PDF, PNG or JPEG)."""
    if data[:5] == b"%PDF-":
        return ".pdf"
    return ".jpg" if data[:3] == b"\xff\xd8\xff" else ".png"


def owned(name, tournament_id: int) -> bool:
    """Whether ``name`` is a file this module stored for the tournament: its artwork or an
    original, current or replaced. The pattern admits no ``..`` and no other folder."""
    match = _NAME.fullmatch(name) if isinstance(name, str) else None
    return bool(match) and match[2] == str(tournament_id)


def read(field_file) -> bytes:
    """The stored file's bytes, empty when the field has no file.

    Raises ``ValueError`` (with ``MISSING`` for the page) when the name points at no file, such
    as after a restore without the media snapshot; ``check_media`` lists those names."""
    if not field_file:
        return b""
    try:
        with field_file.open("rb") as handle:
            return handle.read()
    except FileNotFoundError:
        logger.warning("Missing artwork file %s", field_file.name)
        raise ValueError(MISSING) from None


@receiver(post_delete, sender="core.Tournament", dispatch_uid="core.artwork_files.cleanup")
def _delete_tournament_files(sender, instance, **kwargs):
    for folder in FOLDERS:
        delete_storage_folder_on_commit(f"{folder}/{instance.pk}", "tournament artwork")
