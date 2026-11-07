"""factory-boy factories for the documents models."""

from datetime import timedelta

import factory
from django.utils import timezone


class CabinetFileFactory(factory.django.DjangoModelFactory):
    """Callers must pass exactly one of ``league=``/``team=`` (and a
    matching ``tournament=``) -- CabinetFile.clean(), run on every save(),
    rejects both-set/neither-set and cross-tournament mismatches."""

    class Meta:
        model = "documents.CabinetFile"

    tournament = factory.SubFactory("core.tests.factories.TournamentFactory")
    original_name = factory.Sequence(lambda n: f"handout-{n}.txt")
    content_type = "text/plain"
    size = 11
    file = factory.django.FileField(filename="handout.txt", data=b"hello world")


class TeamPortalFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.TeamPortal"
        django_get_or_create = ("team",)

    team = factory.SubFactory("core.tests.factories.TeamFactory")


class DocumentFactory(factory.django.DjangoModelFactory):
    """One document per (league, name): asking again for the league's default-named document
    gives the same row."""

    class Meta:
        model = "documents.Document"
        django_get_or_create = ("league", "name")

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    name = "Document Submission"
    tournament = factory.LazyAttribute(lambda o: o.league.tournament)
    enabled = True
    blocks = factory.LazyFunction(list)


class SubmissionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.Submission"

    portal = factory.SubFactory(TeamPortalFactory)
    document = factory.LazyAttribute(
        lambda o: DocumentFactory(league=o.portal.team.league, enabled=False)
    )


class SubmissionFileFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.SubmissionFile"

    submission = factory.SubFactory(SubmissionFactory)
    question_id = factory.Sequence(lambda n: f"q{n}")
    original_name = factory.Sequence(lambda n: f"upload-{n}.pdf")
    file = factory.django.FileField(filename="upload.pdf", data=b"%PDF-1.4 fake")


class ReviewerFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.Reviewer"

    user = factory.SubFactory("core.tests.factories.UserFactory")
    league = factory.SubFactory("core.tests.factories.LeagueFactory")


class ReviewFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.Review"

    submission = factory.SubFactory(SubmissionFactory)
    reviewer = factory.SubFactory("core.tests.factories.UserFactory")
    scores = factory.LazyFunction(dict)


class ReviewBlockFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.ReviewBlock"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    document = factory.LazyAttribute(lambda o: DocumentFactory(league=o.league))
    client_key = factory.Sequence(lambda n: f"block-{n}")
    title = factory.Sequence(lambda n: f"Block {n}")


class ReviewQuestionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.ReviewQuestion"

    review_block = factory.SubFactory(ReviewBlockFactory)
    client_key = factory.Sequence(lambda n: f"question-{n}")
    title = factory.Sequence(lambda n: f"Question {n}")


class ReviewAssignmentFactory(factory.django.DjangoModelFactory):
    """``team=None`` (the model default) means "every team in the
    league" -- pass ``team=`` explicitly for a team-scoped grant."""

    class Meta:
        model = "documents.ReviewAssignment"

    review_block = factory.SubFactory(ReviewBlockFactory)
    reviewer = factory.SubFactory(ReviewerFactory)


class SurveyFactory(factory.django.DjangoModelFactory):
    """``leagues=[...]``/``teams=[...]`` may be passed to target specific
    leagues/teams; leaving both unset targets the whole tournament (see
    ``documents.surveys.Survey.targets_team``)."""

    class Meta:
        model = "documents.Survey"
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
        model = "documents.SurveyAnswer"

    survey = factory.SubFactory(SurveyFactory)
    team = factory.SubFactory("core.tests.factories.TeamFactory")


class SurveyFileAnswerFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.SurveyFileAnswer"

    answer = factory.SubFactory(SurveyAnswerFactory)
    question_id = factory.Sequence(lambda n: f"q{n}")
    original_name = factory.Sequence(lambda n: f"upload-{n}.pdf")
    file = factory.django.FileField(filename="upload.pdf", data=b"%PDF-1.4 fake")


#: The site types of the seeded library, by the short names the soccer tests use.
SITE_TYPE_NAMES = {
    "tdp": "Team description paper",
    "poster": "Poster",
    "video": "Short-form video",
    "journal": "Engineering journal",
    "community_award": "Community award vote",
}
#: What a standard document used to be worth in points; seed_standard turns them into weights.
STANDARD_POINTS = {"tdp": 7, "poster": 5, "video": 1}


def ensure_site_library():
    """The seeded site library. Migrations seed it, but a transactional test flushes every table
    (and the migration tests run 0008 again); this puts it back the way the migration made it."""
    from importlib import import_module

    from django.apps import apps

    import_module("documents.migrations.0008_seed_document_types").seed_site_types(apps)


def tournament_type(tournament, key):
    """The tournament's copy of the site type ``key`` (made on first use)."""
    from documents.models import DocumentType
    from documents.types import copy_to_tournament

    name = SITE_TYPE_NAMES[key]
    existing = DocumentType.objects.filter(tournament=tournament, name=name).first()
    if existing:
        return existing
    ensure_site_library()
    site = DocumentType.objects.get(tournament__isnull=True, name=name)
    return copy_to_tournament([site], tournament)[0]


def item_pk(league, key):
    """The pk of the league's document made from the site type ``key`` (the URLs are by pk)."""
    from documents.models import Document

    return Document.objects.get(league=league, type__name=SITE_TYPE_NAMES[key]).pk


def seed_item(league, key, tournament=None, deadline=None):
    """``(document, created)``: the league's document of the type ``key``, added when it has
    none (the old "seed the template" behaviour the soccer tests rely on)."""
    from documents.models import Document
    from documents.types import add_document

    tournament = tournament or league.tournament
    existing = Document.objects.filter(league=league, type__name=SITE_TYPE_NAMES[key]).first()
    if existing is not None:
        return existing, False
    return add_document(league, tournament_type(tournament, key), deadline=deadline), True


ensure_material = seed_item


def seed_wide_item(tournament, key, name=None):
    """``(document, created)``: the document for everyone made from the type ``key``."""
    from documents.models import Document
    from documents.types import add_wide_document

    existing = Document.objects.filter(
        tournament=tournament, league__isnull=True, type__name=SITE_TYPE_NAMES[key]
    ).first()
    if existing is not None:
        return existing, False
    return add_wide_document(tournament, tournament_type(tournament, key), name), True


def seed_standard(league, *, together=False):
    """The standard soccer documents (TDP, poster, video, journal) in ``league`` -- what the
    removed "Use the standard items" button added -- with the weights of their points share.
    ``together`` links them with the same documents of the tournament's other leagues. Returns
    how many were created."""
    from decimal import ROUND_HALF_UP, Decimal

    from documents.models import Document
    from documents.types import link_shared

    created = 0
    for key in ("tdp", "poster", "video", "journal"):
        config, fresh = seed_item(league, key)
        if fresh:
            created += 1
            if together:
                link_shared(config)
    counting = [
        d
        for d in Document.objects.filter(league=league, counts_toward_ranking=True).order_by(
            "order", "id"
        )
        if not d.is_unscored
    ]
    points = {d.pk: STANDARD_POINTS[_key_of(d)] for d in counting}
    total = sum(points.values())
    given = Decimal(0)
    for index, d in enumerate(counting):
        last = index == len(counting) - 1
        d.ranking_weight = (
            Decimal(100) - given
            if last
            else (Decimal(points[d.pk]) / total * 100).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
        given += d.ranking_weight
        d.save(update_fields=["ranking_weight"])
    return created


def _key_of(document):
    return next(k for k, name in SITE_TYPE_NAMES.items() if name == document.type.name)


def rescue_document(league):
    """The league's (first) document, for tests that talk about "the document"."""
    from documents.models import Document

    return Document.objects.filter(league=league).order_by("order", "id").first()


def rescue_document_pk(league):
    """The pk of the league's first document, or 0 (no such document) when it has none."""
    from documents.models import Document

    return (
        Document.objects.filter(league=league)
        .order_by("order", "id")
        .values_list("pk", flat=True)
        .first()
        or 0
    )
