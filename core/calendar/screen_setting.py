"""What a venue screen shows (``Setting``) and the shape it shows it in (``Shape``).

One renderer serves the ad hoc link (``/t/<slug>/screen/?…``), the configurator's live
preview (the same link, in a frame) and a saved screen (``/t/<slug>/screen/<code>/``): each
turns into a ``Setting`` and a ``Shape`` first. ``Setting.query`` is the inverse of
``Setting.from_query``, so a saved configuration has an ad hoc link too.
"""

from dataclasses import dataclass, field, replace

from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.i18n.choice import supported

ROTATE, COMBINED = "rotate", "combined"
MODES = ((ROTATE, _("Rotate, one league per page")), (COMBINED, _("One combined list")))

NEXT, INTERVIEWS, RESULTS, STANDINGS = "next", "interviews", "results", "standings"
PANELS = (
    (NEXT, _("Up next")),
    (INTERVIEWS, _("Interviews")),
    (RESULTS, _("Results")),
    (STANDINGS, _("Standings")),
)
DEFAULT_PANELS = (NEXT, INTERVIEWS, RESULTS)

SECONDS = (10, 15, 20, 30)
PER_LOCATION = (1, 2, 3)  # Up next: the slot playing now plus the next ones, per location
RESULTS_PER_LOCATION = (1, 2, 3)
STANDINGS_TOP = (3, 5, 8, 12, 20)

SIZE_15, SIZE_27, SIZE_42 = "15", "27", "42"
SIZES = ((SIZE_15, '15"'), (SIZE_27, '27"'), (SIZE_42, '42-60"'))
LANDSCAPE, PORTRAIT = "landscape", "portrait"
ORIENTATIONS = ((LANDSCAPE, _("Widescreen")), (PORTRAIT, _("Portrait")))

# Rows per column and columns per page, per size and orientation. Sized for FHD and up: the
# stylesheet sets text in viewport units, so a 4K screen shows the same page, larger.
CAPACITY = {
    (SIZE_15, LANDSCAPE): (2, 18),
    (SIZE_27, LANDSCAPE): (2, 14),
    (SIZE_42, LANDSCAPE): (2, 11),
    (SIZE_15, PORTRAIT): (1, 32),
    (SIZE_27, PORTRAIT): (1, 25),
    (SIZE_42, PORTRAIT): (1, 19),
}


def _choice(value, choices, default):
    keys = [str(key) for key, _label in choices]
    return value if value in keys else default


@dataclass(frozen=True)
class Shape:
    size: str = SIZE_42
    orientation: str = LANDSCAPE

    @classmethod
    def from_query(cls, query) -> Shape:
        return cls(
            size=_choice(query.get("size", ""), SIZES, SIZE_42),
            orientation=_choice(query.get("orient", ""), ORIENTATIONS, LANDSCAPE),
        )

    @property
    def columns(self) -> int:
        return CAPACITY[(self.size, self.orientation)][0]

    @property
    def rows(self) -> int:
        """Lines per column; a section heading takes one."""
        return CAPACITY[(self.size, self.orientation)][1]

    @property
    def width(self) -> int:
        return 1920 if self.orientation == LANDSCAPE else 1080

    @property
    def height(self) -> int:
        return 1080 if self.orientation == LANDSCAPE else 1920

    @property
    def label(self) -> str:
        size = {"size": dict(SIZES)[self.size]}
        if self.orientation == PORTRAIT:
            return gettext("%(size)s portrait") % size
        return gettext("%(size)s widescreen") % size

    def query(self) -> dict:
        return {"size": self.size, "orient": self.orientation}


ALL_SHAPES = tuple(Shape(s, o) for o, _name in ORIENTATIONS for s, _name in SIZES)


@dataclass(frozen=True)
class Setting:
    """``leagues``: League instances in the tournament's order; empty means none was chosen
    (the view refuses that) unless ``every_league``. ``panels`` keep ``PANELS`` order."""

    leagues: tuple = ()
    mode: str = ROTATE
    panels: tuple = DEFAULT_PANELS
    now_mark: bool = True
    seconds: int = 15
    per_location: int = 2
    results_per_location: int = 1
    standings_top: int = 8
    qr: bool = True
    language: str = ""  # fixed for whoever opens it; "" is the browser's
    # Leagues asked for by abbreviation that do not exist (the view answers 404, as before).
    unknown: tuple = field(default=(), compare=False)
    # The link named no league and no mode: every league, including ones added later.
    every_league: bool = field(default=False, compare=False)

    @classmethod
    def from_query(cls, query, leagues) -> Setting:
        """``query``: a QueryDict; ``leagues``: the tournament's leagues in
        order. ``?leagues=SIR,SV&mode=combined&show=next,results&now=0&every=20&next=1
        &results=2&top=5&qr=0&lang=de``; a key may repeat (``leagues=SIR&leagues=SV``, as a form sends
        it) and ``league=SIR`` is an alias. A missing or unknown value takes its default. No
        ``leagues``, ``league`` or ``mode`` at all: every league; an empty pick: none (refused).
        """

        def values(key):
            raw = query.getlist(key)
            return [part.strip() for value in raw for part in value.split(",") if part.strip()]

        asked = {code.upper() for code in values("leagues") + values("league")}
        everything = not asked and not {"leagues", "league", "mode"} & set(query.keys())
        known = {lg.abbrev for lg in leagues}
        shown = values("show")

        def number(key, choices, default):
            value = query.get(key, "")
            return next((choice for choice in choices if str(choice) == value), default)

        return cls(
            leagues=tuple(lg for lg in leagues if everything or lg.abbrev in asked),
            mode=_choice(query.get("mode", ""), MODES, ROTATE),
            panels=tuple(p for p, _label in PANELS if p in shown) or DEFAULT_PANELS,
            now_mark=query.get("now", "1") != "0",
            seconds=number("every", SECONDS, cls.seconds),
            per_location=number("next", PER_LOCATION, cls.per_location),
            results_per_location=number("results", RESULTS_PER_LOCATION, cls.results_per_location),
            standings_top=number("top", STANDINGS_TOP, cls.standings_top),
            qr=query.get("qr", "1") != "0",
            language=supported(query.get("lang")),
            unknown=tuple(sorted(asked - known)),
            every_league=everything,
        )

    @classmethod
    def from_config(cls, config) -> Setting:
        """A saved ``core.models.ScreenConfig``."""
        leagues = sorted(config.leagues.all(), key=lambda lg: (lg.order, lg.pk))
        return cls(
            leagues=tuple(leagues),
            mode=config.mode,
            panels=tuple(p for p, _label in PANELS if p in config.panels) or DEFAULT_PANELS,
            now_mark=config.now_mark,
            seconds=config.seconds,
            per_location=config.per_location,
            results_per_location=config.results_per_location,
            standings_top=config.standings_top,
            qr=config.qr,
            language=supported(config.language),
        )

    def _values(self) -> dict:
        return {
            "leagues": ",".join(lg.abbrev for lg in self.leagues),
            "mode": self.mode,
            "show": ",".join(self.panels),
            "now": "1" if self.now_mark else "0",
            "every": str(self.seconds),
            "next": str(self.per_location),
            "results": str(self.results_per_location),
            "top": str(self.standings_top),
            "qr": "1" if self.qr else "0",
            "lang": self.language,
        }

    def query(self) -> dict:
        """The query string values that give this setting back: ``leagues`` always (an absent one
        means every league) unless ``every_league``, the rest only where they differ from the
        default."""
        default = _DEFAULT_VALUES
        values = self._values()
        if self.every_league:
            del values["leagues"]
        return {k: v for k, v in values.items() if k == "leagues" or v != default[k]}

    def only(self, panel) -> Setting:
        """The same setting showing one panel (the screen's own panel links)."""
        return replace(self, panels=(panel,))


_DEFAULT_VALUES = Setting()._values()
