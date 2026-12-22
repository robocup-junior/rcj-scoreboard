"""Private competition records for an organizer, including archived tournaments."""

import csv
import json
from datetime import datetime, time
from io import BytesIO, StringIO
from zipfile import ZipFile

import pytest
from django.apps import apps
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone

from core.models import PlaceOverride, TeamFollow, Tournament, tournament_tz
from core.setup.tournament_export import catalog, write_export
from core.teams.contact_retention import archive_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from core.tests.team_contact_messaging_helpers import _contact
from documents.models import SubmissionImage
from documents.tests.factories import ReviewFactory, SubmissionFactory, SubmissionFileFactory
from interviews.models import InterviewAssignment
from interviews.tests.factories import InterviewFactory, score_by_title
from rescue.models import RescueTechnicalChallengeScore
from rescue.tests.factories import RescueRunFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, report_match
from soccer.tests.ranking_helpers import knockout


def unzip(data):
    with ZipFile(BytesIO(data)) as archive:
        return {name: archive.read(name).decode() for name in archive.namelist()}


def download(client, tournament):
    response = client.get(reverse("tournament:export", args=[tournament.slug]))
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    return unzip(b"".join(response.streaming_content))


def export(tournament):
    file = BytesIO()
    write_export(file, tournament)
    return unzip(file.getvalue())


def rows(files, name):
    return list(csv.DictReader(StringIO(files[name])))


def records(files, model):
    return [r for r in json.loads(files["tournament.json"]) if r["model"] == model]


def test_archived_handoff_links_assignments_results_and_audit(host_client, tournament, stage):
    kickoff = datetime.combine(tournament.start_date, time(10), tzinfo=tournament_tz(tournament))
    match = MatchFactory(
        stage=stage,
        scheduled_start=kickoff,
        field=FieldFactory(tournament=tournament),
        home_team=TeamFactory(league=stage.league, name="=Falcons <A>"),
    )
    for team in (match.home_team, match.away_team):
        StageEntryFactory(stage=stage, team=team)
    assignment = MatchRefereeFactory(match=match)
    report_match(match, 3, 0)
    tournament.is_archived = True
    tournament.save()
    files = download(host_client, tournament)
    table = f"standings/IR-stage-{stage.pk}.html"
    assert set(files) == {
        "README.md",
        table,
        "standings/IR-overall.html",
        "matches.csv",
        "teams.csv",
        "reviewers.csv",
        "interviewers.csv",
        "interview-results.csv",
        "referee-assignments.csv",
        "audit.csv",
        "tournament.json",
    }
    archived = tournament.archived_at.astimezone(kickoff.tzinfo)
    assert archived.strftime("%-d %b %Y %H:%M:%S %Z") in files["README.md"]
    assert "=Falcons &lt;A&gt;" in files[table]
    (result,) = rows(files, "matches.csv")
    (assigned,) = rows(files, "referee-assignments.csv")
    assert result["home"] == "'=Falcons <A>"
    assert result["home_goals"] == "3" and result["start"] == kickoff.isoformat()
    assert assigned["number"] == result["number"] == str(match.number)
    assert assigned["referee"] == assignment.referee.person.full_name
    assert any("is_archived" in r["changed_fields"] for r in rows(files, "audit.csv"))


def test_only_this_tournaments_competition_fields_leave_the_server(host, tournament, league):
    team = TeamFactory(
        league=league, mentor_email="private@example.test", members="Private players"
    )
    follower = TeamFollow.objects.create(tournament=tournament, team=team, email="fan@example.test")
    contact = _contact(team, discord_handle="private_handle")
    other = TeamFactory(name="Another tournament")
    archive_tournament(tournament.pk, actor=host)
    tournament.refresh_from_db()
    files = export(tournament)
    data = json.loads(files["tournament.json"])
    assert [r["pk"] for r in data if r["model"] == "core.Team"] == [team.pk]
    assert [r["name"] for r in rows(files, "teams.csv")] == [team.name]
    full = "".join(files.values())
    for private in (
        team.mentor_email,
        team.members,
        contact.email,
        contact.discord_handle,
        str(follower.token),
        follower.email,
        other.name,
    ):
        assert private not in full


@pytest.mark.django_db
def test_knockout_override_replaces_the_computed_explanation():
    bracket = knockout(4)
    bracket.play()
    stage = bracket.stage
    PlaceOverride.objects.create(stage=stage, team=bracket.team[2], place=1, reason="Private note")
    files = export(stage.league.tournament)
    table = files[f"standings/{stage.league.abbrev}-stage-{stage.pk}.html"]
    assert "Organizer override" in table
    assert "Lost the final" not in table and "Private note" not in table


def test_challenge_table_distinguishes_zero_from_missing(tournament):
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
    stage = StageFactory(league=league, league_app="rescue", stage_type="technical_challenge")
    TeamFactory(league=league, name="Missing")
    team = TeamFactory(league=league, name="Scored")
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=0)
    table = export(tournament)[f"standings/RL-stage-{stage.pk}.html"]
    assert "<td>Missing</td><td>—</td>" in table
    assert "<td>Scored</td><td>0.00</td>" in table


def test_rescue_run_is_in_the_model_dump_and_internal_ranking(tournament):
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
    stage = StageFactory(league=league, league_app="rescue", stage_type="line")
    team = TeamFactory(league=league)
    run = RescueRunFactory(stage=stage, team=team, score=37, status="scored")
    files = export(tournament)
    records = json.loads(files["tournament.json"])
    (result,) = [row for row in records if row["model"] == "rescue.RescueRun"]
    assert result["pk"] == run.pk and result["fields"]["team"] == team.pk
    assert result["fields"]["number"] == run.number
    assert result["fields"]["code"] == run.code
    (row,) = rows(files, "runs.csv")
    assert (row["number"], row["code"], row["score"]) == (str(run.number), run.code, "37")
    assert team.name in files[f"standings/RL-stage-{stage.pk}.html"]
    assert team.name in files["standings/RL-overall.html"]


def test_only_what_a_team_handed_in_is_in_with_its_files(tournament, league, settings, tmp_path):
    """Each Submit's answers, its files and the inline images its text shows are in; the live
    draft and a hand-in never submitted are not."""
    settings.MEDIA_ROOT = tmp_path
    submission = SubmissionFactory(team=TeamFactory(league=league))
    handed_in = SubmissionFileFactory(submission=submission, file__data=b"handed-in file")
    shown = SubmissionImage.objects.create(
        submission=submission, question_id="q1", file=ContentFile(b"shown image", name="a.png")
    )
    url = reverse("documents:answer_image", args=[tournament.slug, shown.access_key])
    submission.answers = {"q1": f'<img src="{url}">'}
    submission.submitted_at = timezone.now()
    submission.save()
    version = submission.record_version()
    draft_file = SubmissionFileFactory(submission=submission, file__data=b"draft file")
    draft_image = SubmissionImage.objects.create(
        submission=submission, question_id="q1", file=ContentFile(b"draft image", name="b.png")
    )
    submission.answers = {
        "q1": f'Draft text <img src="/t/documents/images/{draft_image.access_key}/">'
    }
    submission.save()
    SubmissionFactory(
        team=TeamFactory(league=league),
        document=submission.document,
        answers={"q1": "Never handed in"},
    )
    files = export(tournament)
    assert [r["pk"] for r in records(files, "documents.Submission")] == [submission.pk]
    (kept,) = records(files, "documents.SubmissionVersion")
    assert kept["pk"] == version.pk
    assert kept["fields"]["answers"] == {"q1": f'<img src="{shown.file.name}">'}
    assert shown.access_key not in files["tournament.json"]
    assert [r["pk"] for r in records(files, "documents.SubmissionImage")] == [shown.pk]
    assert files[handed_in.file.name] == "handed-in file"
    assert files[shown.file.name] == "shown image"
    assert draft_file.file.name not in files and draft_image.file.name not in files
    full = "".join(files.values())
    assert "Draft text" not in full and "Never handed in" not in full


def test_only_submitted_reviews_are_in(tournament, league):
    submission = SubmissionFactory(team=TeamFactory(league=league), submitted_at=timezone.now())
    submitted = ReviewFactory(
        submission=submission,
        scores={"1": 4},
        comments={"overall": "Clear poster"},
        submitted_at=timezone.now(),
    )
    ReviewFactory(submission=submission, comments={"overall": "Half-written note"})
    files = export(tournament)
    (review,) = records(files, "documents.Review")
    assert review["pk"] == submitted.pk
    assert review["fields"]["scores"] == {"1": 4}
    assert review["fields"]["comments"] == {"overall": "Clear poster"}
    assert [row["id"] for row in rows(files, "reviewers.csv")] == [str(submitted.reviewer.pk)]
    assert "Half-written note" not in "".join(files.values())


@pytest.mark.parametrize(
    ("first_name", "last_name", "shown"),
    [("Ada", "Lovelace", "Ada Lovelace"), ("", "", "reviewer@example.test")],
)
def test_reviewers_are_named_as_the_review_screens_name_them(
    tournament, league, first_name, last_name, shown
):
    """Organizers see a reviewer's full name, or the e-mail address when no name is set."""
    reviewer = UserFactory(
        email="reviewer@example.test", first_name=first_name, last_name=last_name
    )
    submission = SubmissionFactory(team=TeamFactory(league=league), submitted_at=timezone.now())
    ReviewFactory(submission=submission, reviewer=reviewer, submitted_at=timezone.now())
    assert rows(export(tournament), "reviewers.csv") == [{"id": str(reviewer.pk), "name": shown}]


def test_a_file_missing_from_storage_is_skipped_and_listed(tournament, league, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    submission = SubmissionFactory(team=TeamFactory(league=league))
    gone = SubmissionFileFactory(submission=submission)
    submission.submitted_at = timezone.now()
    submission.save()
    submission.record_version()
    name = gone.file.name
    gone.file.delete(save=False)
    files = export(tournament)
    assert name not in files
    assert f"- {name}\n" in files["README.md"]


def test_only_submitted_interview_scores_are_in_with_the_result(tournament, league):
    interview = InterviewFactory(league=league)
    team = TeamFactory(league=league)
    submitted = score_by_title(
        interview,
        team,
        UserFactory(),
        {"Design": 4, "Code": 6, "Teamwork": 10},
        comments={"overall": "Strong demo"},
    )
    score_by_title(
        interview, team, UserFactory(), {"Design": 1}, submitted=False, comments={"overall": "Half"}
    )
    files = export(tournament)
    (record,) = records(files, "interviews.InterviewScore")
    assert record["pk"] == submitted.pk
    assert record["fields"]["comments"] == {"overall": "Strong demo"}
    assert [row["id"] for row in rows(files, "interviewers.csv")] == [str(submitted.interviewer.pk)]
    (result,) = rows(files, "interview-results.csv")
    assert (result["team_id"], result["scored"], result["expected"]) == (str(team.pk), "1", "2")
    assert (result["points"], result["result"]) == ("20.00", "90.91")
    assert "Half" not in "".join(files.values())


@pytest.mark.parametrize(
    ("conflict", "assigned", "reason", "unassigned"),
    [(True, True, "Coached them", False), (False, False, "", True)],
)
def test_an_interview_score_says_whether_it_was_a_conflict_or_unassigned(
    tournament, league, conflict, assigned, reason, unassigned
):
    """Either keeps a submitted score from counting; the reason goes with a conflict."""
    interview = InterviewFactory(league=league)
    score = score_by_title(
        interview,
        TeamFactory(league=league),
        UserFactory(),
        {"Design": 4},
        conflict_declared_at=timezone.now() if conflict else None,
        conflict_reason=reason,
    )
    if not assigned:
        InterviewAssignment.objects.filter(interview=interview).delete()
    (record,) = records(export(tournament), "interviews.InterviewScore")
    assert record["pk"] == score.pk
    assert record["fields"]["conflict_reason"] == reason
    assert record["fields"]["unassigned"] is unassigned


def tournament_models():
    """Every model with a foreign key path to a tournament, directly or through other models."""
    found, grew = {Tournament}, True
    while grew:
        grew = False
        for model in apps.get_models():
            if model not in found and any(
                (field.many_to_one or field.one_to_one) and field.related_model in found
                for field in model._meta.concrete_fields
            ):
                found.add(model)
                grew = True
    return {model._meta.label for model in found}


def test_award_override_reasons_stay_out(tournament, league):
    team = TeamFactory(league=league)
    tournament.award_scoring = {
        "overrides": {str(team.pk): {"total": 50, "reason": "Private total note"}},
        "gameplay_overrides": {str(team.pk): {"points": 9, "reason": "Private gameplay note"}},
    }
    tournament.save()
    files = export(tournament)
    assert "Private" not in "".join(files.values())
    (record,) = [r for r in json.loads(files["tournament.json"]) if r["model"] == "core.Tournament"]
    assert record["fields"]["award_scoring"] == {
        "overrides": {str(team.pk): {"total": 50}},
        "gameplay_overrides": {str(team.pk): {"points": 9}},
    }


def test_every_tournament_model_is_exported_or_left_out():
    """A new tournament model goes in the export's FIELDS, or in LEFT_OUT with a reason."""
    fields, left_out, scopes = catalog()
    labels = tournament_models()
    assert all(apps.get_model(label) in scopes for label in fields), (
        "an exported model needs a scope path"
    )
    unlisted = sorted(labels - fields.keys() - left_out.keys())
    assert not unlisted, f"export these or add them to LEFT_OUT with a reason: {unlisted}"
    left_out_models = {key for key in left_out if key.count(".") == 1}
    assert not left_out_models - labels, "LEFT_OUT names a model that is not tournament-scoped"
    assert not left_out_models & fields.keys(), "a model is both exported and left out"
    assert all(left_out.values()), "every LEFT_OUT entry needs a reason"


def test_every_field_of_an_exported_model_is_exported_or_left_out():
    """A new field of an exported model goes in FIELDS, or in LEFT_OUT with a reason."""
    fields, left_out, _scopes = catalog()
    model_fields = set()
    for label in fields:
        meta = apps.get_model(label)._meta
        model_fields.update(
            f"{label}.{field.name}"
            for field in [*meta.concrete_fields, *meta.many_to_many]
            if not field.primary_key
        )
    exported = {f"{label}.{name}" for label, names in fields.items() for name in names.split()}
    left_out_fields = {key for key in left_out if key.count(".") == 2}
    unlisted = sorted(model_fields - exported - left_out_fields)
    assert not unlisted, f"export these or add them to LEFT_OUT with a reason: {unlisted}"
    assert not left_out_fields - model_fields, "LEFT_OUT names a field no exported model has"
    assert not left_out_fields & exported, "a field is both exported and left out"


def test_imported_abbreviation_cannot_create_a_path(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="../IR")
    files = export(tournament)
    assert [name for name in files if name.endswith(".html")] == [
        f"standings/league-{league.pk}-overall.html"
    ]
