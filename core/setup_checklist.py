"""The host's getting-started checklist shown on a new tournament's dashboard."""

from dataclasses import dataclass

from django.urls import reverse

from core.models import Field, Stage, Team, Tournament


@dataclass(frozen=True)
class SetupStep:
    key: str
    title: str
    hint: str
    count: int
    # None while an earlier step blocks this one (e.g. fields need a league to live under).
    url: str | None
    required: bool = True
    # Shown instead of a link while ``url`` is None: what the host must do first.
    blocked_by: str = ""

    @property
    def done(self) -> bool:
        return self.count > 0


def checklist(tournament: Tournament) -> list[SetupStep]:
    slug = tournament.slug
    first_league = tournament.leagues.order_by("order", "name").first()

    def league_url(name):
        if first_league is None:
            return None
        return reverse(name, kwargs={"slug": slug, "abbrev": first_league.abbrev})

    needs_league = "" if first_league else "Add a league first."

    return [
        SetupStep(
            key="leagues",
            title="Leagues",
            hint="Pick the leagues played at this tournament.",
            count=tournament.leagues.count(),
            url=reverse("tournament:league_list", kwargs={"slug": slug}),
        ),
        SetupStep(
            key="fields",
            title="Fields",
            hint="Add the fields matches are played on and when each is available.",
            count=Field.objects.filter(tournament=tournament).count(),
            url=league_url("tournament:field_list"),
            blocked_by=needs_league,
        ),
        SetupStep(
            key="referees",
            title="Referees",
            hint="Add referees, or share the join link so volunteers add themselves.",
            count=tournament.referees.count(),
            url=reverse("tournament:referee_list", kwargs={"slug": slug}),
            required=False,
        ),
        SetupStep(
            key="teams",
            title="Teams",
            hint="Add each league's teams by hand or import a CSV.",
            count=Team.objects.filter(league__tournament=tournament).count(),
            url=reverse("tournament:team_list_all", kwargs={"slug": slug}),
        ),
        SetupStep(
            key="stages",
            title="Stages",
            hint="Decide how each league is played: round robin, Swiss, knockout.",
            count=Stage.objects.filter(league__tournament=tournament).count(),
            url=league_url("tournament:league_detail"),
            blocked_by=needs_league,
        ),
    ]


def is_complete(steps: list[SetupStep]) -> bool:
    return all(step.done for step in steps if step.required)
