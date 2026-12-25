"""factory-boy factories for the inspection models."""

import datetime

import factory
from django.utils.text import slugify

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from inspection.library import bundled
from inspection.models import ChecklistItem, Inspection


def plain_checklist(tournament, category: str, name: str):
    """``seed_checklist`` without the library's photo slots and team photo, for tests that save
    inspections without adding photos."""
    from inspection.checklists import seed_checklist

    checklist = seed_checklist(tournament, category, name)
    checklist.photo_slots, checklist.team_photo = [], False
    checklist.save(update_fields=["photo_slots", "team_photo"])
    return checklist


def criteria_for(category: str) -> tuple:
    """The checks the bundled library has for the rulebook ``category`` (empty when it has no
    template)."""
    entry = next((t for t in bundled() if t["template_key"] == category), None)
    fields = ("key", "label", "kind", "unit", "limit", "expected", "rule", "measured_allowance")
    return tuple(
        ChecklistItem(
            **{f: item[f] for f in fields},
            choices=item["choices"],
            passing=item["passing"],
        ).criterion()
        for item in (entry["items"] if entry else ())
    )


def passing_answers(category: str) -> dict:
    """A passing answer to every recorded item of the rulebook ``category``'s checklist, as the
    form posts it (a battery by its nominal voltage, a number at its limit)."""
    answers = {}
    for crit in filter(None, criteria_for(category)):
        if crit.kind == "bool":
            answers[f"crit_{crit.key}"] = "true" if crit.expected else "false"
        elif crit.kind == "choice":
            answers[f"crit_{crit.key}"] = sorted(crit.passing)[0]
        else:
            answers[f"crit_{crit.key}"] = "0" if crit.limit is None else f"{crit.limit:g}"
    return answers


class LeagueInspectionFactory(factory.django.DjangoModelFactory):
    """A league's inspection setup and, unless ``mode=None``, the inspection point that makes the
    league inspected.

    ``mode`` (default once a day: most tests describe that rule) and ``category`` (default
    Infrared) are not fields any more: they pick the point's moment and the rulebook template its
    own checklist ("<League> checklist") is copied from. That checklist asks for no photos unless
    ``photos=True`` (the library's slots would block every save that does not add them).
    """

    class Meta:
        model = "inspection.LeagueInspection"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    robots_per_team = 2

    @classmethod
    def _create(
        cls,
        model_class,
        *args,
        mode="daily",
        category="infrared",
        photos=False,
        **kwargs,
    ):
        from inspection.models import InspectionPoint

        setup = super()._create(model_class, *args, **kwargs)
        if mode is None:
            return setup
        moment, name = {
            "once": ("once", "Check-in"),
            "daily": ("daily", "Each morning"),
            "every_game": ("before_each", "Before each match"),
        }[str(mode)]
        league = setup.league
        checklist = league_checklist(league, category, photos)
        InspectionPoint.objects.create(league=league, name=name, moment=moment, checklist=checklist)
        return setup


class RobotFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.Robot"

    team = factory.SubFactory(TeamFactory)
    number = factory.Sequence(lambda n: n + 1)


class ChecklistTemplateFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.ChecklistTemplate"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Checklist {n}")
    sport = "soccer"


class ChecklistItemFactory(factory.django.DjangoModelFactory):
    """A yes / no item at the end of ``checklist``."""

    class Meta:
        model = "inspection.ChecklistItem"

    checklist = factory.SubFactory(ChecklistTemplateFactory)
    label = factory.Sequence(lambda n: f"Item {n}")
    key = factory.LazyAttribute(lambda o: slugify(o.label).replace("-", "_"))
    kind = "bool"
    position = factory.LazyAttribute(lambda o: o.checklist.items.count())


def league_checklist(league, category="infrared", photos=False):
    """The league's own checklist ("<League> checklist"), copied from the rulebook template
    ``category`` on first use. It asks for no photos unless ``photos`` (the library's slots would
    block every save that does not add them)."""
    from inspection.checklists import ensure_league_checklist

    checklist = ensure_league_checklist(league, str(category))
    if not photos and (checklist.photo_slots or checklist.team_photo):
        checklist.photo_slots, checklist.team_photo = [], False
        checklist.save(update_fields=["photo_slots", "team_photo"])
    return checklist


class InspectionPointFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.InspectionPoint"

    league = factory.SubFactory(LeagueFactory)
    name = "Check-in"
    moment = "once"
    checklist = factory.LazyAttribute(lambda o: league_checklist(o.league))


def point_of(robot, occasion: str = ""):
    """The league's active point an inspection of ``robot`` counts for: its first "before each"
    point for an occasion, else its first other point; one is made when the league has none."""
    from inspection.models import InspectionPoint

    league = robot.team.league
    wanted_before = bool(occasion)
    for point in InspectionPoint.objects.filter(league=league, active=True).order_by("order", "pk"):
        if (point.moment == "before_each") == wanted_before:
            return point
    moment, name = ("before_each", "Before each") if wanted_before else ("once", "Check-in")
    return InspectionPoint.objects.create(
        league=league, name=name, moment=moment, checklist=league_checklist(league)
    )


class InspectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "inspection.Inspection"

    robot = factory.SubFactory(RobotFactory)
    inspection_date = factory.LazyFunction(datetime.date.today)
    result = Inspection.Result.PASS
    occasion = ""
    point = factory.LazyAttribute(lambda o: point_of(o.robot, o.occasion))
    checklist_version = factory.LazyAttribute(lambda o: o.point.checklist.current_version())


class PhotoFactory(factory.django.DjangoModelFactory):
    """Writes a real 10x10 PNG, so point ``settings.MEDIA_ROOT`` at a tmp dir first."""

    class Meta:
        model = "inspection.Photo"

    robot = factory.SubFactory(RobotFactory)
    image = factory.django.ImageField(filename="robot.png", format="PNG", width=10, height=10)


# --- helpers shared by the inspection tests of every app ---------------------------------------

FULL_PASS = {
    "crit_dimensions_ok": "true",
    "crit_ball_zone_ok": "true",
    "crit_weight_g": "1490",
    "crit_no_ir_emission": "true",
    "crit_voltage_v": "12",
    "crit_top_marker": "true",
    "crit_handle": "true",
    "crit_kicker_compliant": "yes",
    "crit_colors_ok": "true",
    "crit_comm_module": "true",
    "result": "pass",
    "notes": "",
}


def staff_client(client, tournament, role):
    """``client`` logged in as a new user holding ``role`` in ``tournament``."""
    from core.tests.factories import UserFactory
    from tests.helpers import give_permission

    user = UserFactory()
    give_permission(user, tournament, role)
    client.force_login(user)
    return client


def html(response) -> str:
    return response.content.decode()


def robot_url(team, number=1, **query):
    """The team inspection page narrowed to robot ``number`` (``query`` adds more)."""
    from inspection.nav import team_url

    return team_url(team.league.tournament.slug, team, number, **query)


def league_url(name, league):
    from django.urls import reverse

    return reverse(name, kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev})


def upload(image, name="robot.png", fmt="PNG", **save_kwargs):
    """``image`` (a PIL image) encoded as an uploaded file."""
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile

    buf = io.BytesIO()
    image.save(buf, format=fmt, **save_kwargs)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f"image/{fmt.lower()}")


def png(name="robot.png"):
    from PIL import Image

    return upload(Image.new("RGB", (10, 10), "red"), name)


def gps_jpeg(orientation=1):
    """A noisy JPEG carrying GPS, camera make and (optionally) orientation EXIF, plus a comment."""
    import io

    from PIL import Image

    image = Image.effect_noise((64, 48), 80).convert("RGB")
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    if orientation != 1:
        exif[0x0112] = orientation
    exif.get_ifd(0x8825).update({1: "N", 2: (48.0, 51.0, 24.0), 3: "E", 4: (2.0, 17.0, 40.0)})
    buf = io.BytesIO()
    image.save(buf, "JPEG", exif=exif, comment=b"hello", quality=90)
    return buf.getvalue()


def pixels_equal(a: bytes, b: bytes) -> bool:
    import io

    from PIL import Image, ImageChops

    with Image.open(io.BytesIO(a)) as x, Image.open(io.BytesIO(b)) as y:
        return (
            x.size == y.size
            and ImageChops.difference(x.convert("RGB"), y.convert("RGB")).getbbox() is None
        )
