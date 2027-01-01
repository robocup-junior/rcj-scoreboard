"""The invented regions of ``seed_regional_demo``, built area by area.

``Lantern Coast`` is checked: institutions, teams, a counted election, one whose result does not
stand because a key was replaced while ballots came in, and one that is being voted on.
``Marble Valley`` and ``Amber Hills`` are still being founded, and ``Slovakia`` was added with
its committee. Rows are written through the functions the pages use, each by the person who
would do it (``regional.log.acting``), so the logs name them.

Each module builds its own area into the ``Demo`` it is handed: ``founding`` the regions and
their people, ``institutions`` the institutions and teams, ``elections`` the board and the
votes, ``bylaws`` the bylaws.
"""

from dataclasses import dataclass, field

from core.models import User
from regional.models import Election, Institution, Member, Region

COAST = "lantern-coast"
VALLEY = "marble-valley"
HILLS = "amber-hills"
#: The region a site admin added with the committee it already had.
SLOVAKIA = "slovakia"
ADMIN = "admin@example.org"
#: The account to sign in with: a founder of Lantern Coast and the mentor of a Rescue team.
YOU = "ada@example.org"


def user(email: str) -> User:
    found, _ = User.objects.get_or_create(email=email)
    return found


@dataclass
class Demo:
    """What the areas hand each other while the regions are built."""

    admin: User
    coast: Region | None = None
    valley: Region | None = None
    hills: Region | None = None
    #: The people of Lantern Coast by e-mail.
    members: dict[str, Member] = field(default_factory=dict)
    #: The confirmed institutions of Lantern Coast by name.
    institutions: dict[str, Institution] = field(default_factory=dict)
    #: The election that is left open for a vote in the browser.
    open_election: Election | None = None
