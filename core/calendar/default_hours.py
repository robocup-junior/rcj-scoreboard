"""The one default daily playing time (LF-03): 09:00 to 17:00.

A new tournament's create form shows it pre-filled as a suggestion that applies when the host
leaves it alone; the setup template, the league form (while the tournament has no hours of its
own), the setup wizard's calendar items, the calendar's empty grid and the calendar-item
planner all read it from here, so no second default can drift in.
"""

import datetime

DEFAULT_DAY_START = datetime.time(9, 0)
DEFAULT_DAY_END = datetime.time(17, 0)
