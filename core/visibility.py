"""The one visibility vocabulary (decided 2026-11-03): internal (staff) or published.

Two levels only. Whether *published* items reach anonymous visitors is the tournament's own
"public" switch (``Tournament.is_public``); there is no "teams only" level. A published item
is what teams see in the portal and on Home, what notifications and calendar feeds carry,
and (when the tournament is public) what the public schedule lists.

Standings and results are never gated by this: they are public (live updates come later).

``Stage.status`` (draft/open/complete) is no longer read for Soccer. Rescue still reads it
(V6, decided 2026-11-03: Rescue keeps it for now), so the column stays.
"""

from django.db import models
from django.utils.translation import gettext_lazy as _


class Visibility(models.TextChoices):
    INTERNAL = "internal", _("Internal (staff only)")
    PUBLISHED = (
        "published",
        _("Published (teams, notifications, calendars, public schedule)"),
    )


INTERNAL = Visibility.INTERNAL
PUBLISHED = Visibility.PUBLISHED
