"""factory-boy factories for the documents models.

A hand-in needs a version: build it with ``SubmissionFactory(submitted_at=...)``; without
``submitted_at`` the row is a draft that reviews, scores and Status do not read."""

import io
import json
from urllib.parse import urlencode

import factory
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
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
    # The tests built on this factory read a document that closes at the deadline; a new
    # document's own defaults are tested apart.
    late_policy = "closed"


class SubmissionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "documents.Submission"
        skip_postgeneration_save = True

    team = factory.SubFactory("core.tests.factories.TeamFactory")
    document = factory.LazyAttribute(
        lambda o: DocumentFactory(league=o.team.league, requirement="off")
    )

    @factory.post_generation
    def submitted_version(self, create, extracted, **kwargs):
        """A submitted row has the version Submit keeps, as the readers expect."""
        if create and self.submitted_at and not self.versions.exists():
            self.record_version(late=self.late, at=self.submitted_at)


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

    document = factory.SubFactory(DocumentFactory, league=factory.SelfAttribute("..league"))

    class Params:
        #: Shorthand for ``document__league`` when no document is given.
        league = factory.SubFactory("core.tests.factories.LeagueFactory")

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


SITE_TYPE_NAMES = {
    "tdp": "Team description paper",
    "poster": "Poster (PDF upload)",
    "video": "Short-form video",
    "community_award": "Community award vote",
}
#: What a standard document used to be worth in points; seed_standard turns them into weights.
STANDARD_POINTS = {"tdp": 7, "poster": 5, "video": 1}


def ensure_site_library():
    """The site library, loaded from the bundled file when it is empty (the migrations seed
    nothing, and a transactional test flushes every table)."""
    from documents.library import import_bundled
    from documents.models import DocumentType

    if not DocumentType.objects.filter(tournament__isnull=True).exists():
        import_bundled()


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


def add_document(league, type=None, name=None, *, deadline=None):
    """``documents.types.new_document`` saved, with a copy of ``type``'s rubric (the Add
    document editor's Save, without the page)."""
    from copy import deepcopy

    from documents.rubric import sync_review_blocks
    from documents.types import new_document

    document = new_document(league, type, name, deadline=deadline)
    document.save()
    if type is not None and type.rubric:
        sync_review_blocks(document, deepcopy(type.rubric))
    return document


def seed_item(league, key, tournament=None, deadline=None):
    """``(document, created)``: the league's document of the type ``key``, added when it has
    none."""
    from documents.models import Document

    tournament = tournament or league.tournament
    existing = Document.objects.filter(league=league, type__name=SITE_TYPE_NAMES[key]).first()
    if existing is not None:
        return existing, False
    return add_document(league, tournament_type(tournament, key), deadline=deadline), True


def seed_standard(league):
    """The standard soccer documents (TDP, poster upload, video) in ``league``, with the
    weights of their points share. Returns how many were created."""
    from decimal import ROUND_HALF_UP, Decimal

    from documents.models import Document

    created = sum(seed_item(league, key)[1] for key in ("tdp", "poster", "video"))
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


def set_mentor(team, email):
    """Make ``email`` a mentor contact of the team (the "contacts" conflict rule reads it)."""
    from core.models import TeamContact

    return TeamContact.objects.create(team=team, email=email, kind=TeamContact.Kind.MENTOR)


def post_review_submit(client, url, submission):
    """Submit a review the way the page does: saying which version it shows (the newest)."""
    return client.post(
        url,
        json.dumps({"version": submission.submitted_version().pk}),
        content_type="application/json",
    )


def assign_reviewer(block, reviewer=None, team=None):
    """Assign ``reviewer`` (default: a new reviewer of the block's league) to ``block`` (all
    teams, or just ``team``) and re-sync coverage as the app does. Returns the assignment."""
    from documents.coverage import sync_coverage
    from documents.models import ReviewAssignment

    reviewer = reviewer or ReviewerFactory(league=block.document.league)
    assignment = ReviewAssignment.objects.get_or_create(
        review_block=block, reviewer=reviewer, team=team
    )[0]
    sync_coverage(block.document)
    return assignment


def unassign_reviewer(assignment):
    """Remove an assignment and re-sync coverage: the reviewer's reviews it covered stop counting."""
    from documents.coverage import sync_coverage

    document = assignment.review_block.document
    assignment.delete()
    sync_coverage(document)


def login_host(client, tournament, **user_fields):
    """Sign ``client`` in as a new host of ``tournament``; returns the user."""
    from core.models import TournamentMembership
    from core.tests.factories import UserFactory

    user = UserFactory(**user_fields)
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def hand_in(submission, at=None, late=False):
    """Hand a draft in as it is now (answers and files): stamp it and keep the version Submit
    keeps. For a draft made earlier whose files are stored afterwards; otherwise pass
    ``submitted_at`` to ``SubmissionFactory``."""
    submission.submitted_at = at or timezone.now()
    submission.late = late
    submission.save()
    submission.record_version(late=late, at=submission.submitted_at)
    return submission


def portal_answer(client, url, question_id, value):
    """Save one answer on the portal's ``answer/`` endpoint ``url``."""
    return client.post(
        url,
        json.dumps({"question_id": question_id, "value": value}),
        content_type="application/json",
    )


def portal_submit(client, url, payload=None):
    """Submit the hand-in on the portal's ``submit/`` endpoint ``url``."""
    return client.post(url, json.dumps(payload or {}), content_type="application/json")


def team_contact(team, *, kind="mentor"):
    """A user registered as a contact of ``team``: who may sign in to its portal."""
    from core.tests.factories import UserFactory

    user = UserFactory()
    team.contacts.create(email=user.email, kind=kind)
    return user


def portal_home_url(tournament, team):
    return reverse("portal:home", kwargs={"slug": tournament.slug, "team_pk": team.pk})


def team_document_url(tournament, team, document=None, name="document"):
    """A portal page of the team's document (default: the first one of its league)."""
    document = document or first_document(team.league)
    return reverse(
        f"portal:{name}",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "pk": document.pk},
    )


def add_url(league, **query):
    """The Add document editor of ``league`` (``type=``, ``name=`` as the hub's add form)."""
    url = reverse("documents:add", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev})
    return f"{url}?{urlencode(query)}"


def editor_data(page) -> dict:
    """What an editor page posts unchanged: every field's shown value (unticked boxes left out)."""
    data = {}
    for field in page.context["form"]:
        value = field.value()
        if value is None or value is False:
            continue
        data[field.html_name] = "on" if value is True else value
    return data


def add_and_save(client, league, **query):
    """Open the Add document editor and Save it unchanged."""
    url = add_url(league, **query)
    page = client.get(url)
    assert page.status_code == 200
    return client.post(url, editor_data(page))
