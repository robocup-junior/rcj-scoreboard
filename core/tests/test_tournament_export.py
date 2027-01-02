"""Private competition records for an organizer, including archived tournaments."""

import csv
import json
from datetime import datetime, time
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest
from django.apps import apps
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone

from core.models import PlaceOverride, TeamFollow, Tournament, tournament_tz
from core.setup.tournament_export import catalog, write_export
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from core.tests.team_contact_messaging_helpers import _contact
from documents.graphs import overall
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


def test_archived_handoff_links_assignments_results_and_audit(
    host_client, host, tournament, stage, league
):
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
    # Only the competition fields leave the server: no contact, follower or other tournament's data.
    team = TeamFactory(
        league=league,
        name="Private team",
        mentor_email="private@example.test",
        members="Private players",
    )
    follower = TeamFollow.objects.create(tournament=tournament, team=team, email="fan@example.test")
    contact = _contact(team, discord_handle="private_handle")
    other = TeamFactory(name="Another tournament")
    tournament.is_archived = True
    tournament.save()
    files = download(host_client, tournament)
    table = f"standings/IR-stage-{stage.pk}.html"
    assert set(files) == {
        "README.md",
        table,
        "standings/IR-overall.html",
        "matches.csv",
        "live-outages.csv",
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

    data = json.loads(files["tournament.json"])
    exported = {r["pk"] for r in data if r["model"] == "core.Team"}
    assert team.pk in exported and other.pk not in exported
    assert other.name not in [r["name"] for r in rows(files, "teams.csv")]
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


def test_standings_and_run_records_without_private_notes(tournament):
    # A knockout override replaces the computed explanation, and its reason stays out.
    bracket = knockout(4)
    bracket.play()
    knock = bracket.stage
    PlaceOverride.objects.create(stage=knock, team=bracket.team[2], place=1, reason="Private note")
    files = export(knock.league.tournament)
    table = files[f"standings/{knock.league.abbrev}-stage-{knock.pk}.html"]
    assert "Organizer override" in table
    assert "Lost the final" not in table and "Private note" not in table

    # A rescue run is in the model dump and the internal ranking; a challenge table tells a zero
    # from a missing score; an imported abbreviation cannot create a path.
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
    challenge = StageFactory(league=league, league_app="rescue", stage_type="technical_challenge")
    TeamFactory(league=league, name="Missing")
    scored = TeamFactory(league=league, name="Scored")
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=scored, score=0)
    line = StageFactory(league=league, league_app="rescue", stage_type="line")
    team = TeamFactory(league=league)
    run = RescueRunFactory(stage=line, team=team, score=37, status="scored")
    sneaky = LeagueFactory(tournament=tournament, abbrev="../IR")
    # The award override reasons stay out too.
    tournament.award_scoring = {
        "overrides": {str(team.pk): {"total": 50, "reason": "Private total note"}},
        "gameplay_overrides": {str(team.pk): {"points": 9, "reason": "Private gameplay note"}},
    }
    tournament.save()
    files = export(tournament)
    table = files[f"standings/RL-stage-{challenge.pk}.html"]
    assert "<td>Missing</td><td>—</td>" in table
    assert "<td>Scored</td><td>0.00</td>" in table
    (result,) = [row for row in records(files, "rescue.RescueRun")]
    assert result["pk"] == run.pk and result["fields"]["team"] == team.pk
    assert result["fields"]["number"] == run.number
    assert result["fields"]["code"] == run.code
    (row,) = rows(files, "runs.csv")
    assert (row["number"], row["code"], row["score"]) == (str(run.number), run.code, "37")
    assert team.name in files[f"standings/RL-stage-{line.pk}.html"]
    assert team.name in files["standings/RL-overall.html"]
    assert f"standings/league-{sneaky.pk}-overall.html" in files
    assert not [name for name in files if ".." in name]
    assert "Private" not in "".join(files.values())
    (record,) = records(files, "core.Tournament")
    assert record["fields"]["award_scoring"] == {
        "overrides": {str(team.pk): {"total": 50}},
        "gameplay_overrides": {str(team.pk): {"points": 9}},
    }


def test_only_what_a_team_handed_in_is_in_with_its_files(tournament, league, settings, tmp_path):
    """Each Submit's answers, its files and the inline images its text shows are in; the live
    draft and a hand-in never submitted are not. A file missing from storage is skipped and
    listed. A PDF or an image is stored as it is, other files are deflated. One export holds the
    whole world, which is why it is slow."""
    settings.MEDIA_ROOT = tmp_path
    submission = SubmissionFactory(team=TeamFactory(league=league))
    handed_in = SubmissionFileFactory(submission=submission, file__data=b"handed-in file")
    notes = SubmissionFileFactory(
        submission=submission, file__filename="notes.txt", file__data=b"plain notes"
    )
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
    lost = SubmissionFactory(team=TeamFactory(league=league))
    gone = SubmissionFileFactory(submission=lost)
    lost.submitted_at = timezone.now()
    lost.save()
    lost.record_version()
    name = gone.file.name
    gone.file.delete(save=False)
    # Reviews: only submitted ones are in, and a reviewer is named as the review screens name
    # them (the full name, or the e-mail address when no name is set).
    reviewed = SubmissionFactory(team=TeamFactory(league=league), submitted_at=timezone.now())
    submitted = ReviewFactory(
        submission=reviewed,
        reviewer=UserFactory(email="ada@example.test", first_name="Ada", last_name="Lovelace"),
        scores={"1": 4},
        comments={"overall": "Clear poster"},
        submitted_at=timezone.now(),
    )
    nameless = ReviewFactory(
        submission=reviewed,
        reviewer=UserFactory(email="reviewer@example.test", first_name="", last_name=""),
        submitted_at=timezone.now(),
    )
    ReviewFactory(submission=reviewed, comments={"overall": "Half-written note"})

    data = BytesIO()
    write_export(data, tournament)
    files = unzip(data.getvalue())
    with ZipFile(data) as archive:
        packing = {entry.filename: entry.compress_type for entry in archive.infolist()}
    assert packing[handed_in.file.name] == packing[shown.file.name] == ZIP_STORED
    assert packing[notes.file.name] == packing["tournament.json"] == ZIP_DEFLATED
    assert files[notes.file.name] == "plain notes"
    assert {r["pk"] for r in records(files, "documents.Submission")} >= {submission.pk, lost.pk}
    kept = {r["pk"]: r for r in records(files, "documents.SubmissionVersion")}
    assert version.pk in kept
    assert kept[version.pk]["fields"]["answers"] == {"q1": f'<img src="{shown.file.name}">'}
    assert shown.access_key not in files["tournament.json"]
    assert [r["pk"] for r in records(files, "documents.SubmissionImage")] == [shown.pk]
    assert files[handed_in.file.name] == "handed-in file"
    assert files[shown.file.name] == "shown image"
    assert draft_file.file.name not in files and draft_image.file.name not in files
    assert name not in files and f"- {name}\n" in files["README.md"]
    full = "".join(files.values())
    assert "Draft text" not in full and "Never handed in" not in full

    assert {r["pk"] for r in records(files, "documents.Review")} == {submitted.pk, nameless.pk}
    review = next(r for r in records(files, "documents.Review") if r["pk"] == submitted.pk)
    assert review["fields"]["scores"] == {"1": 4}
    assert review["fields"]["comments"] == {"overall": "Clear poster"}
    assert sorted(rows(files, "reviewers.csv"), key=lambda r: r["name"]) == [
        {"id": str(submitted.reviewer.pk), "name": "Ada Lovelace"},
        {"id": str(nameless.reviewer.pk), "name": "reviewer@example.test"},
    ]
    assert "Half-written note" not in full


def test_only_submitted_interview_scores_are_in_with_the_result(tournament, league, monkeypatch):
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
    # A conflict or an unassigned interviewer keeps a submitted score from counting; the reason
    # goes with a conflict.
    conflicted = score_by_title(
        InterviewFactory(league=league),
        TeamFactory(league=league),
        UserFactory(),
        {"Design": 4},
        conflict_declared_at=timezone.now(),
        conflict_reason="Coached them",
    )
    loose_interview = InterviewFactory(league=league)
    unassigned = score_by_title(
        loose_interview, TeamFactory(league=league), UserFactory(), {"Design": 4}
    )
    InterviewAssignment.objects.filter(interview=loose_interview).delete()

    evaluated, evaluate = [], overall.evaluate
    monkeypatch.setattr(overall, "evaluate", lambda lg: evaluated.append(lg.pk) or evaluate(lg))
    files = export(tournament)
    assert evaluated == [league.pk], "the results and the standings share one evaluation"
    by_pk = {r["pk"]: r for r in records(files, "interviews.InterviewScore")}
    assert set(by_pk) == {submitted.pk, conflicted.pk, unassigned.pk}
    assert by_pk[submitted.pk]["fields"]["comments"] == {"overall": "Strong demo"}
    assert by_pk[conflicted.pk]["fields"]["conflict_reason"] == "Coached them"
    assert by_pk[conflicted.pk]["fields"]["unassigned"] is False
    assert by_pk[unassigned.pk]["fields"]["conflict_reason"] == ""
    assert by_pk[unassigned.pk]["fields"]["unassigned"] is True
    assert str(submitted.interviewer.pk) in [row["id"] for row in rows(files, "interviewers.csv")]
    (result,) = [
        r
        for r in rows(files, "interview-results.csv")
        if (r["interview_id"], r["team_id"]) == (str(interview.pk), str(team.pk))
    ]
    assert (result["scored"], result["expected"]) == ("1", "2")
    assert (result["points"], result["result"]) == ("20.00", "90.91")
    assert "Half" not in "".join(files.values())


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


@pytest.mark.sweep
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


@pytest.mark.sweep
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
