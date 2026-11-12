"""factory-boy factories for rescue models."""

from datetime import timedelta

import factory
from django.utils import timezone

from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE


class RescueRoundFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueRound"

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    name = factory.Sequence(lambda n: f"R{n}")


class RescueFieldFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueField"

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    name = factory.Sequence(lambda n: f"F{n}")


class RescueMapFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueMap"

    stage = factory.SubFactory(
        "core.tests.factories.StageFactory",
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    name = factory.Sequence(lambda n: f"M{n}")
    width = 4
    length = 4


class RescueMazeMapFactory(RescueMapFactory):
    stage = factory.SubFactory(
        "core.tests.factories.StageFactory",
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_MAZE,
    )


class RescueRunFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueRun"

    stage = factory.SubFactory(
        "core.tests.factories.StageFactory",
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    field = factory.LazyAttribute(
        lambda o: RescueFieldFactory(tournament=o.stage.league.tournament)
    )
    map = factory.LazyAttribute(lambda o: RescueMapFactory(stage=o.stage))


class CabinetFileFactory(factory.django.DjangoModelFactory):
    """Callers must pass exactly one of ``league=``/``team=`` (and a
    matching ``tournament=``) -- CabinetFile.clean(), run on every save(),
    rejects both-set/neither-set and cross-tournament mismatches."""

    class Meta:
        model = "rescue.CabinetFile"

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    original_name = factory.Sequence(lambda n: f"handout-{n}.txt")
    content_type = "text/plain"
    size = 11
    file = factory.django.FileField(filename="handout.txt", data=b"hello world")


class RescueTeamProfileFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueTeamProfile"

    team = factory.SubFactory("core.tests.factories.TeamFactory")


class RescueDocumentConfigFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.DocumentConfig"
        django_get_or_create = ("league", "kind")

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    kind = "document"
    tournament = factory.LazyAttribute(lambda o: o.league.tournament)
    enabled = True
    blocks = factory.LazyFunction(list)


class RescueTeamDocumentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.TeamDocument"

    profile = factory.SubFactory(RescueTeamProfileFactory)
    config = factory.LazyAttribute(
        lambda o: RescueDocumentConfigFactory(league=o.profile.team.league, enabled=False)
    )


class RescueDocumentFileFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.DocumentFile"

    document = factory.SubFactory(RescueTeamDocumentFactory)
    question_id = factory.Sequence(lambda n: f"q{n}")
    original_name = factory.Sequence(lambda n: f"upload-{n}.pdf")
    file = factory.django.FileField(filename="upload.pdf", data=b"%PDF-1.4 fake")


class RescueDocumentReviewerFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.DocumentReviewer"

    user = factory.SubFactory("core.tests.factories.UserFactory")
    league = factory.SubFactory("core.tests.factories.LeagueFactory")


class RescueDocumentReviewFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.DocumentReview"

    document = factory.SubFactory(RescueTeamDocumentFactory)
    reviewer = factory.SubFactory("core.tests.factories.UserFactory")
    scores = factory.LazyFunction(dict)


class RescueReviewBlockFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.ReviewBlock"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    config = factory.LazyAttribute(lambda o: RescueDocumentConfigFactory(league=o.league))
    client_key = factory.Sequence(lambda n: f"block-{n}")
    title = factory.Sequence(lambda n: f"Block {n}")


class RescueReviewQuestionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.ReviewQuestion"

    review_block = factory.SubFactory(RescueReviewBlockFactory)
    client_key = factory.Sequence(lambda n: f"question-{n}")
    title = factory.Sequence(lambda n: f"Question {n}")


class RescueReviewAssignmentFactory(factory.django.DjangoModelFactory):
    """``team=None`` (the model default) means "every team in the
    league" -- pass ``team=`` explicitly for a team-scoped grant."""

    class Meta:
        model = "rescue.ReviewAssignment"

    review_block = factory.SubFactory(RescueReviewBlockFactory)
    reviewer = factory.SubFactory(RescueDocumentReviewerFactory)


class SurveyFactory(factory.django.DjangoModelFactory):
    """``leagues=[...]``/``teams=[...]`` may be passed to target specific
    leagues/teams; leaving both unset targets the whole tournament (see
    ``rescue.surveys.Survey.targets_team``)."""

    class Meta:
        model = "rescue.Survey"
        skip_postgeneration_save = True

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    name = factory.Sequence(lambda n: f"Survey {n}")
    enabled = True
    opens_at = factory.LazyFunction(lambda: timezone.now() - timedelta(days=1))
    deadline = factory.LazyFunction(lambda: timezone.now() + timedelta(days=30))
    questions = factory.LazyFunction(list)

    @factory.post_generation
    def leagues(self, create, extracted, **kwargs):
        if not create or not extracted:
            return
        self.leagues.set(extracted)

    @factory.post_generation
    def teams(self, create, extracted, **kwargs):
        if not create or not extracted:
            return
        self.teams.set(extracted)


class SurveyAnswerFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.SurveyAnswer"

    survey = factory.SubFactory(SurveyFactory)
    team = factory.SubFactory("core.tests.factories.TeamFactory")


class SurveyFileAnswerFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.SurveyFileAnswer"

    answer = factory.SubFactory(SurveyAnswerFactory)
    question_id = factory.Sequence(lambda n: f"q{n}")
    original_name = factory.Sequence(lambda n: f"upload-{n}.pdf")
    file = factory.django.FileField(filename="upload.pdf", data=b"%PDF-1.4 fake")


class RescueReservationFactory(factory.django.DjangoModelFactory):
    """``leagues=[...]``/``teams=[...]`` may be passed to target specific
    leagues/teams -- unlike ``SurveyFactory``, leaving both unset means
    this reservation is invisible to every team (see
    ``rescue.reservations.RescueReservation.targets_team``)."""

    class Meta:
        model = "rescue.RescueReservation"
        skip_postgeneration_save = True

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    name = factory.Sequence(lambda n: f"Reservation {n}")
    enabled = True
    deadline = factory.LazyFunction(lambda: timezone.now() + timedelta(days=30))

    @factory.post_generation
    def leagues(self, create, extracted, **kwargs):
        if not create or not extracted:
            return
        self.leagues.set(extracted)

    @factory.post_generation
    def teams(self, create, extracted, **kwargs):
        if not create or not extracted:
            return
        self.teams.set(extracted)


class RescueReservationSlotFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "rescue.RescueReservationSlot"

    reservation = factory.SubFactory(RescueReservationFactory)
    start = factory.LazyFunction(lambda: timezone.now() + timedelta(days=1))
    duration_minutes = 15
    capacity = 1


class RescueReservationBookingFactory(factory.django.DjangoModelFactory):
    """``reservation`` is not a field here -- ``RescueReservationBooking.save()``
    always derives it from ``slot.reservation`` (see that model's docstring)."""

    class Meta:
        model = "rescue.RescueReservationBooking"

    slot = factory.SubFactory(RescueReservationSlotFactory)
    team = factory.SubFactory("core.tests.factories.TeamFactory")


def item_pk(league, template_key):
    """The pk of the league's hand-in item made from ``template_key`` (the URLs are by pk)."""
    from rescue.documents import DocumentConfig

    return DocumentConfig.objects.get(league=league, template_key=template_key).pk
