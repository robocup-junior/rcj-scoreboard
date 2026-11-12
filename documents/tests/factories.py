"""factory-boy factories for the documents models."""

import io
from datetime import timedelta

import factory
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image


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


class DocumentFactory(factory.django.DjangoModelFactory):
    """One document per (league, name): asking again for the league's default-named document
    gives the same row."""

    class Meta:
        model = "documents.Document"
        django_get_or_create = ("league", "name")

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    name = "Document Submission"
    tournament = factory.LazyAttribute(lambda o: o.league.tournament)
    blocks = factory.LazyFunction(list)


class SubmissionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.Submission"

    team = factory.SubFactory("core.tests.factories.TeamFactory")
    document = factory.LazyAttribute(
        lambda o: DocumentFactory(league=o.team.league, requirement="off")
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


def first_document(league):
    """The league's (first) document, for tests that talk about "the document"."""
    from documents.models import Document

    return Document.objects.filter(league=league).order_by("order", "id").first()


def first_document_pk(league):
    """The pk of the league's first document, or 0 (no such document) when it has none."""
    from documents.models import Document

    return (
        Document.objects.filter(league=league)
        .order_by("order", "id")
        .values_list("pk", flat=True)
        .first()
        or 0
    )


REQUIRED_TEXT_QUESTION = {
    "question_id": "q_text",
    "type": "input",
    "title": "Describe your robot",
    "required": True,
    "max_length": 10,
}
SCALE_QUESTION = {
    "question_id": "q_scale",
    "type": "scale",
    "title": "Confidence",
    "required": True,
    "scale": {"least": 1, "most": 5},
}
SELECT_QUESTION = {
    "question_id": "q_select",
    "type": "select",
    "title": "Team category",
    "required": True,
    "options": [{"key": "junior", "label": "Junior"}, {"key": "senior", "label": "Senior"}],
}
PDF_QUESTION = {
    "question_id": "q_pdf",
    "type": "pdf",
    "title": "Team description PDF",
    "required": True,
}


INPUT_QUESTION = {"question_id": "q_text", "type": "input", "title": "Describe your team"}


def png_upload(name="image.png"):
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, format="PNG")
    buf.seek(0)
    return SimpleUploadedFile(name, buf.read(), content_type="image/png")


def item_kwargs(league, config):
    """URL kwargs of one document's pages (settings, files, ...)."""
    return {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": config.pk}
