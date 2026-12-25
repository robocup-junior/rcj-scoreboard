"""The one visibility vocabulary: internal (staff) or published.

Two levels only. Whether *published* items reach anonymous visitors is the tournament's own
"public" switch (``Tournament.is_public``); there is no "teams only" level. A published item
is what teams see in the portal and on Home, what notifications and calendar feeds carry,
and (when the tournament is public) what the public schedule lists.

Standings and results are never gated by this: they are public. Nor does it cover
``Stage.status`` (draft/open/complete), which only Rescue reads.
"""

from django.db import models


class Visibility(models.TextChoices):
    INTERNAL = "internal", "Internal (staff only)"
    PUBLISHED = "published", "Published (teams, notifications, calendars, public schedule)"
