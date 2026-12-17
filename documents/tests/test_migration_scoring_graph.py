"""``documents.0002`` and ``interviews.0002``: the site library of scoring graphs is loaded, the
template ids are filled for rows that already exist (shipped templates their fixed uid, a copy its
source's, the rest new and unique), and both migrations go back."""

import json
import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import TournamentFactory
from documents.graphs import bundled
from documents.library import BUNDLED

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("documents", "0001_initial"), ("interviews", "0001_initial")]


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return MigrationExecutor(connection).loader.project_state(targets).apps


def test_existing_templates_get_their_uids_the_library_is_loaded_and_the_migrations_reverse():
    latest = [
        (a, MigrationExecutor(connection).loader.graph.leaf_nodes(a)[0][1]) for a, _ in BEFORE
    ]
    shipped = json.loads(BUNDLED.read_text(encoding="utf-8"))["templates"][0]
    tournament = TournamentFactory()
    try:
        old = migrate(BEFORE)
        DocumentType, InterviewTemplate = (
            old.get_model("documents", "DocumentType"),
            old.get_model("interviews", "InterviewTemplate"),
        )
        site = DocumentType.objects.create(
            name=shipped["name"], year=shipped["year"], audience=shipped["audience"]
        )
        mine = DocumentType.objects.create(name="Made by hand", year=2026)
        copy = DocumentType.objects.create(name="Copy", tournament_id=tournament.pk, source=site)
        own = DocumentType.objects.create(name="Own", tournament_id=tournament.pk)
        site_interview = InterviewTemplate.objects.create(name="Interview")
        interview_copy = InterviewTemplate.objects.create(
            name="Interview", tournament_id=tournament.pk, source=site_interview
        )

        new = migrate(latest)
        documents = {r.pk: r.uid for r in new.get_model("documents", "DocumentType").objects.all()}
        interviews = {
            r.pk: r.uid for r in new.get_model("interviews", "InterviewTemplate").objects.all()
        }
        assert documents[site.pk] == uuid.UUID(shipped["uid"])
        assert documents[copy.pk] == documents[site.pk]
        assert len({documents[mine.pk], documents[own.pk], documents[site.pk]}) == 3
        assert interviews[interview_copy.pk] == interviews[site_interview.pk]
        library = new.get_model("documents", "ScoringGraph").objects.filter(tournament__isnull=True)
        assert sorted(library.values_list("name", flat=True)) == sorted(
            e["name"] for e in bundled.LIBRARY
        )

        # The release before this one inserts templates without a uid: the database fills it.
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT table_name, column_default FROM information_schema.columns "
                "WHERE column_name = 'uid' AND table_name IN "
                "('documents_documenttype', 'interviews_interviewtemplate')"
            )
            assert {t: d for t, d in cursor.fetchall()} == {
                "documents_documenttype": "gen_random_uuid()",
                "interviews_interviewtemplate": "gen_random_uuid()",
            }

        back = migrate(BEFORE)  # the columns go, the rows stay
        assert back.get_model("documents", "DocumentType").objects.count() == 4
        assert back.get_model("interviews", "InterviewTemplate").objects.count() == 2
    finally:
        migrate(latest)
