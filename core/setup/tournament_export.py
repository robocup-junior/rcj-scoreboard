"""Private handoff for a tournament. Project competition fields explicitly, even for hosts."""

import csv
import json
import re
from collections import defaultdict
from decimal import Decimal
from io import TextIOWrapper
from pathlib import PurePosixPath
from shutil import copyfileobj
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from django.apps import apps
from django.core.files.storage import default_storage
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Exists, OuterRef, Q
from django.template.loader import render_to_string
from django.utils import timezone

from core.activity.audit import scoped_models
from core.activity.page import tournament_entries
from core.csv_safe import csv_safe
from core.models import Team, User, tournament_tz
from documents.graphs import overall
from documents.models import Review, SubmissionImage, SubmissionVersion
from interviews.models import Interview, InterviewAssignment, InterviewScore
from interviews.ranking_page import InterviewsTabMixin

# The same scope paths that keep a tournament's Activity page separate. A model or field
# added later (e.g. a token, contact address or free-text note) stays out until it is listed
# here or in _LEFT_OUT below.
_FIELDS = {
    "core.Tournament": "name slug region timezone start_date end_date is_public is_archived archived_at award_scoring",
    "core.League": "tournament name abbrev order league_type points_win points_draw points_loss bye_home_goals goal_diff_cap tiebreak_order final_ranking_published_at final_ranking_published_places",
    "core.Stage": "league name order league_app stage_type status",
    "core.StageEntry": "stage team group seed status",
    "core.StageRound": "stage index paired_at",
    "core.Team": "league name seed start_number",
    "core.Field": "tournament group name short_name table_type",
    "core.FieldType": "tournament group code name",
    "core.PlaceOverride": "stage team place",
    "core.QualifyOverride": "stage team qualifies",
    "core.TeamEvent": "tournament name kind starts_at ends_at status public published_at",
    "documents.Document": "tournament league name description requirement default_deadline deadline_zone late_policy late_penalty_percent counts_toward_ranking scoring order max_length blocks",
    "documents.ReviewBlock": "document client_key title weight order",
    "documents.ReviewQuestion": "review_block client_key title description scale_least scale_most required levels order",
    "documents.Submission": "team document enabled public deadline penalty_percent submitted_at late",
    "documents.SubmissionVersion": "submission saved_at late answers files",
    "documents.SubmissionImage": "submission question_id file",
    "documents.Review": "submission reviewer scores comments submitted_at reviewed_version conflict_declared_at conflict_reason unassigned_at",
    "interviews.Interview": "league name description interviewers_per_team duration_minutes teams_per_interview mix_leagues buffer_before_minutes buffer_after_minutes counts_toward_ranking",
    "interviews.InterviewBlock": "interview client_key title weight order",
    "interviews.InterviewQuestion": "review_block client_key title description scale_least scale_most required levels order",
    "interviews.InterviewScore": "interview team interviewer scores comments submitted_at conflict_declared_at conflict_reason",
    "documents.RankingSettings": "league scoring_graph",
    "documents.ScoringGraph": "tournament league_kind year name notes definition",
    "inspection.Robot": "team number name",
    "inspection.Inspection": "robot inspection_date result occasion cleared_at cleared_how",
}

# Exported models the Activity page does not scope, with their path to the tournament.
_EXTRA_SCOPES = {
    SubmissionVersion: "submission__team__league__tournament",
    SubmissionImage: "submission__team__league__tournament",
}

# What tournament.json leaves out on purpose, and why: a model label leaves out the whole model,
# "label.field" one field of a model in _FIELDS. A new tournament model, or a new field of an exported
# one, fails the coverage tests in core/tests/test_tournament_export.py until it is exported or
# listed here. Each sport lists its own models next to its FIELDS.
BOOKKEEPING = "bookkeeping time or edit counter; audit.csv records when a record changed"
IMPORT_REF = "reference into an import source (CatiGoal, slot manager), not a competition record"
PLANNING = "scheduling or planner input; the exported matches and runs hold the outcome"
PRIVATE_NOTE = "private free-text note"
ACCOUNT = "points to an account; the copy omits account details, audit.csv has the ID"
SETUP = "venue or admin setup (screens, badges, calendar, permissions), not a competition record"
MAIL = "message content, recipient addresses or delivery state"
VENUE = "what the leagues ask the organizers to provide at the venue, not a competition record"
TOKEN = "secret link code or access token"
PERSONAL = "personal data of a volunteer or team member; the copy leaves out contact records"
UPLOAD = "uploaded file; of the uploads, the copy keeps only the files teams handed in"
UI_STATE = "editor or dashboard state"
TEMPLATE = (
    "template a record is copied from; each exported record keeps its own questions and rubric"
)
INSPECTION_SETUP = "inspection setup; each exported inspection keeps its result"

_LEFT_OUT = {
    "core.Tournament.archived_without_deletion": "archive policy, not a competition record",
    "core.Tournament.description": "public page text, not a competition record",
    "core.Tournament.points_win": "legacy CatiGoal import default; each league's points are exported",
    "core.Tournament.points_draw": "legacy CatiGoal import default; each league's points are exported",
    "core.Tournament.points_loss": "legacy CatiGoal import default; each league's points are exported",
    "core.Tournament.default_roles": SETUP,
    "core.Tournament.default_roles_for_self_added": SETUP,
    "core.Tournament.people_source": "where volunteers apply, not a competition record",
    "core.Tournament.slot_manager_season": IMPORT_REF,
    "core.Tournament.goes_live_on": "backup schedule, not a competition record",
    "core.Tournament.setup_checklist_hidden": UI_STATE,
    "core.Tournament.setup_template": UI_STATE,
    "core.Tournament.setup_wizard": UI_STATE,
    "core.Tournament.day_starts_at": PLANNING,
    "core.Tournament.day_ends_at": PLANNING,
    "core.Tournament.show_join_link_to_members": "volunteer sign-up setting",
    "core.Tournament.accept_volunteer_requests": "volunteer sign-up setting",
    "core.Tournament.volunteers_may_decide_requests": "volunteer sign-up setting",
    "core.Tournament.approval_mode": "volunteer sign-up setting",
    "core.Tournament.approval_hold_hours": "volunteer sign-up setting",
    "core.Tournament.peer_approval_from": "volunteer sign-up setting",
    "core.Tournament.volunteer_applications_close_on": "volunteer sign-up setting",
    "core.Tournament.draft_reminder_days": "volunteer sign-up setting",
    "core.Tournament.tshirts_enabled": "volunteer sign-up setting",
    "core.Tournament.visa_letters_by": "volunteer sign-up setting",
    "core.Tournament.main_language": "language of the volunteer texts, not a competition record",
    "core.Tournament.other_languages": "language of the volunteer texts, not a competition record",
    "core.Tournament.asks_dietary": "volunteer sign-up setting",
    "core.Tournament.availability_days_before": "volunteer sign-up setting",
    "core.Tournament.availability_days_after": "volunteer sign-up setting",
    "core.Tournament.accommodation_enabled": "volunteer accommodation setting",
    "core.Tournament.accommodation_total_beds": "volunteer accommodation setting",
    "core.Tournament.accommodation_night_beds": "volunteer accommodation setting",
    "core.Tournament.checkin_enabled": "volunteer on-site setting",
    "core.Tournament.vouchers_enabled": "volunteer on-site setting",
    "core.Tournament.todo_applications_days": "volunteer to-do setting",
    "core.Tournament.todo_applications_by": "volunteer to-do setting",
    "core.Tournament.todo_changes_days": "volunteer to-do setting",
    "core.Tournament.todo_changes_by": "volunteer to-do setting",
    "core.Tournament.todo_enquiries_days": "volunteer to-do setting",
    "core.Tournament.todo_enquiries_by": "volunteer to-do setting",
    "core.Tournament.todo_notices_days": "volunteer to-do setting",
    "core.Tournament.todo_notices_by": "volunteer to-do setting",
    "core.Tournament.todo_retractions_days": "volunteer to-do setting",
    "core.Tournament.todo_retractions_by": "volunteer to-do setting",
    "core.Tournament.pending_digest_sent_on": MAIL,
    "core.Tournament.external_ref": IMPORT_REF,
    "core.Tournament.created_at": BOOKKEEPING,
    "core.Tournament.updated_at": BOOKKEEPING,
    "core.League.day_starts_at": PLANNING,
    "core.League.day_ends_at": PLANNING,
    "core.League.table_type": "default for new fields; the export includes each field's type",
    "core.League.catalog_key": "catalog entry the league was created from; its name and type are exported",
    "core.League.document_deadline": "default for new documents, not a competition record",
    "core.League.document_deadline_zone": "default for new documents, not a competition record",
    "core.League.created_at": BOOKKEEPING,
    "core.Stage.created_at": BOOKKEEPING,
    "core.StageEntry.entered_at": BOOKKEEPING,
    "core.StageEntry.frozen_at": BOOKKEEPING,
    "core.StageRound.created_at": BOOKKEEPING,
    "core.Team.mentor_name": PERSONAL,
    "core.Team.mentor_email": PERSONAL,
    "core.Team.members": PERSONAL,
    "core.Team.organizations": "staff-only school or club; it can identify team members",
    "core.Team.regions": "staff-only home regions; they can identify team members",
    "core.Team.external_ref": IMPORT_REF,
    "core.Team.created_at": BOOKKEEPING,
    "core.Field.feature_table": PLANNING,
    "core.Field.is_test": PLANNING,
    "core.Field.leagues": PLANNING,
    "core.Field.created_at": BOOKKEEPING,
    "core.FieldType.order": "display order on setup pages",
    "core.PlaceOverride.reason": PRIVATE_NOTE,
    "core.PlaceOverride.set_by": ACCOUNT,
    "core.PlaceOverride.set_at": BOOKKEEPING,
    "core.QualifyOverride.reason": PRIVATE_NOTE,
    "core.QualifyOverride.set_by": ACCOUNT,
    "core.QualifyOverride.set_at": BOOKKEEPING,
    "core.TeamEvent.categories": "calendar color and defaults, not a competition record",
    "core.TeamEvent.disciplines": "who a calendar item invites, not a competition record",
    "core.TeamEvent.audience": "who a calendar item invites, not a competition record",
    "core.TeamEvent.leagues": "who a calendar item invites, not a competition record",
    "core.TeamEvent.teams": "who a calendar item invites, not a competition record",
    "core.TeamEvent.scheduling": PLANNING,
    "core.TeamEvent.grid_after": PLANNING,
    "core.TeamEvent.custom_start": PLANNING,
    "core.TeamEvent.fields": PLANNING,
    "core.TeamEvent.staff": "staff-only label, never shown to teams",
    "core.TeamEvent.staff_referees": "staff rota, not a competition record",
    "core.TeamEvent.staff_users": ACCOUNT,
    "core.TeamEvent.published_snapshot": "copy of the published fields, kept to show changes",
    "core.TeamEvent.series": "groups repeated items for editing",
    "core.TeamEvent.external_ref": IMPORT_REF,
    "core.TeamEvent.created_at": BOOKKEEPING,
    "core.TeamEvent.updated_at": BOOKKEEPING,
    "core.ApplicationMarker": PERSONAL,
    "core.ApplicationDecision": PERSONAL,
    "core.ApplicationDraft": PERSONAL,
    "core.UnconfirmedApplication": PERSONAL,
    "core.PersonComment": PERSONAL,
    "core.ApprovalGroup": SETUP,
    "core.ApprovalGroupMember": SETUP,
    "core.NotificationRecipientState": MAIL,
    "core.NotifiedItemState": MAIL,
    "core.OrganizerRequest": "a user's request to create the tournament, with their message",
    "core.UserPreference": UI_STATE,
    "documents.DocumentType": TEMPLATE,
    "documents.SubmissionImage.access_key": "live image credential; answers use ZIP paths",
    "documents.SubmissionImage.uploaded_at": BOOKKEEPING,
    "documents.SubmissionVersion.saved_by": ACCOUNT,
    "core.BadgeKind": SETUP,
    "core.BadgeLayout": SETUP,
    "core.CustomBadge": "names printed on badges for people without a role: personal data",
    "core.Enquiry": MAIL,
    "core.EnquiryMailbox": MAIL,
    "core.EnquiryMessage": MAIL,
    "core.ReqNode": VENUE,
    "core.ReqTeamEstimate": VENUE,
    "core.ReqItemType": VENUE,
    "core.ReqItem": VENUE,
    "core.ReqLine": VENUE,
    "core.ReqDifference": VENUE,
    "core.ReqEditor": VENUE,
    "core.ReqOrderStatus": VENUE,
    "core.ReqSnapshot": VENUE,
    "core.ReqNote": VENUE,
    "core.ReqChangeset": VENUE,
    "core.ReqChangesetAnswer": VENUE,
    "core.ReqShareGroup": VENUE,
    "core.ReqShareMember": VENUE,
    "core.ReqHall": VENUE,
    "core.ReqPlacement": VENUE,
    "core.PrivacyNotice": "privacy notice text volunteers agree to, not a competition record",
    "core.Checkin": PERSONAL,
    "core.CheckinPoint": SETUP,
    "core.VoucherIssue": PERSONAL,
    "core.RegistrationCase": PERSONAL,
    "core.AccommodationBlock": SETUP,
    "core.AccommodationRequest": PERSONAL,
    "core.ProofFile": PERSONAL,
    "core.VisaLetter": PERSONAL,
    "core.CalendarExportLink": TOKEN,
    "core.ContactKind": "labels of team contact records, which the copy leaves out",
    "core.EventCategory": SETUP,
    "core.JoinLink": TOKEN,
    "core.FormText": SETUP,
    "core.MailTemplate": MAIL,
    "core.Mailing": MAIL,
    "core.NotificationOptIn": "subscriber e-mail address and manage token",
    "core.NotificationSettings": MAIL,
    "core.OutboundEmail": MAIL,
    "core.Person": PERSONAL,
    "core.PersonAvailability": PERSONAL,
    "core.PersonQualification": PERSONAL,
    "core.Qualification": SETUP,
    "core.ReminderRule": MAIL,
    "core.Role": SETUP,
    "core.RoleAssignment": ACCOUNT,
    "core.RoleRequirement": SETUP,
    "core.Screen": TOKEN,
    "core.ScreenConfig": SETUP,
    "core.ScreenGroup": SETUP,
    "core.HiddenReadyDisplay": SETUP,
    "core.StandingsTemplate": UPLOAD,
    "core.TeamContact": "team contact record (e-mail, phone, Discord)",
    "core.TeamEventReferee": "staff rota, not a competition record",
    "core.TeamEventUser": ACCOUNT,
    "core.TeamFollow": "follower e-mail address and unsubscribe token",
    "core.TodoDismissal": UI_STATE,
    "core.TournamentMembership": ACCOUNT,
    "documents.CabinetFile": UPLOAD,
    "documents.Document.linked_files": "Cabinet files the description links to; the copy leaves out the Cabinet",
    "documents.Document.type": "template the document was copied from; only Update from template reads it",
    "documents.DocumentSettings": "switch for reviewer conflict checks, not a competition record",
    "documents.Review.reopened_at": BOOKKEEPING,
    "documents.Review.changed_at": "when a resubmission touched the review; the daily digest reads it",
    "documents.Review.reopen_requested_at": "a pending ask to reopen the review",
    "documents.Review.updated_at": BOOKKEEPING,
    "documents.ScoringGraph.source": TEMPLATE,
    "documents.ScoringGraph.archived": "whether organizers can still pick the graph; each league's graph is exported",
    "documents.ScoringGraph.created_at": BOOKKEEPING,
    "documents.ScoringGraph.updated_at": BOOKKEEPING,
    "documents.ReviewAssignment": "who is to review which team; each exported review names its reviewer",
    "documents.ReviewOffer": "how many teams someone offers to review; each exported review names its reviewer",
    "documents.Reviewer": ACCOUNT,
    "documents.Submission.answers": "the live draft; each submitted version is exported",
    "documents.Submission.answer_revisions": "save times of the live draft's answers",
    "documents.SubmissionFile": "the live draft's files; each submitted version lists its files, which the ZIP holds",
    "inspection.Robot.created_at": BOOKKEEPING,
    "inspection.Inspection.inspected_by": ACCOUNT,
    "inspection.Inspection.cleared_by": ACCOUNT,
    "inspection.Inspection.point": INSPECTION_SETUP,
    "inspection.Inspection.checklist_version": INSPECTION_SETUP,
    "inspection.Inspection.notes": PRIVATE_NOTE,
    "inspection.Inspection.clear_note": PRIVATE_NOTE,
    "inspection.Inspection.created_at": BOOKKEEPING,
    "inspection.Inspection.updated_at": BOOKKEEPING,
    "inspection.ChecklistItem": INSPECTION_SETUP,
    "inspection.ChecklistTemplate": INSPECTION_SETUP,
    "inspection.ChecklistVersion": INSPECTION_SETUP,
    "inspection.InspectionCondition": PRIVATE_NOTE,
    "inspection.InspectionPoint": INSPECTION_SETUP,
    "inspection.InspectionResult": "per-criterion measurements; each inspection's result is exported",
    "inspection.LeagueInspection": INSPECTION_SETUP,
    "inspection.Photo": UPLOAD,
    "interviews.Interview.template": TEMPLATE,
    "interviews.Interview.calendar_items": "scheduling link; the calendar items themselves are exported",
    "interviews.InterviewAssignment": "who interviews which team; each exported score says whether its interviewer is still assigned",
    "interviews.InterviewScore.reopened_at": BOOKKEEPING,
    "interviews.InterviewScore.reopen_requested_at": "a pending ask to reopen the score",
    "interviews.InterviewScore.updated_at": BOOKKEEPING,
    "interviews.InterviewTemplate": TEMPLATE,
}

_providers = {}


def register(sport, provider):
    """Called from each sport's AppConfig.ready with its tournament_export module."""
    _providers[sport] = provider


def catalog():
    """Exported fields by model label, left-out entries with reasons, and each model's scope
    path, including the sports'."""
    fields_by_model, left_out = _FIELDS.copy(), _LEFT_OUT.copy()
    scopes = scoped_models() | _EXTRA_SCOPES
    for provider in _providers.values():
        fields_by_model.update(provider.FIELDS)
        left_out.update(provider.LEFT_OUT)
        scopes.update(getattr(provider, "EXTRA_SCOPES", {}))
    return fields_by_model, left_out, scopes


# The portal stores relative image URLs in rich text. Never copy a live capability
# into the ZIP, even when the answer points to another submission's image.
_IMAGE_URL = re.compile(r"/t/[-\w]+/documents/images/([-\w]+)/")

#: Handed-in files whose format is already compressed: photos, video, audio, PDFs, archives and the
#: office files that are ZIPs themselves.
_COMPRESSED = frozenset(
    [
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".heic",
        ".avif",
        ".mp4",
        ".m4v",
        ".mov",
        ".webm",
        ".mkv",
        ".avi",
        ".mp3",
        ".m4a",
        ".ogg",
        ".pdf",
        ".zip",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".docx",
        ".xlsx",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
    ]
)


def _handed_in(tournament):
    """Filters by model label that keep only what was handed in and submitted, and the storage
    names of the files teams handed in. A team's live draft and a review not yet submitted stay
    out. Every version is a Submit; an inline image is in when a version's answer text shows it
    (its key is in the image's URL)."""
    path = "submission__team__league__tournament"
    names, referenced = set(), defaultdict(set)
    versions = SubmissionVersion.objects.filter(**{path: tournament})
    for submission_id, answers, files in versions.values_list(
        "submission_id", "answers", "files"
    ).iterator():
        names.update(file["name"] for file in files)
        for answer in answers.values():
            if isinstance(answer, str):
                referenced[submission_id].update(_IMAGE_URL.findall(answer))
    images = SubmissionImage.objects.filter(**{path: tournament}).values_list(
        "pk", "submission_id", "access_key", "file"
    )
    shown, paths = [], {}
    for pk, submission_id, key, name in images.iterator():
        if key in referenced.get(submission_id, ()):
            shown.append(pk)
            paths[submission_id, key] = name
            names.add(name)
    only = {
        "documents.Submission": Q(submitted_at__isnull=False),
        "documents.Review": Q(submitted_at__isnull=False),
        "documents.SubmissionImage": Q(pk__in=shown),
        "interviews.InterviewScore": Q(submitted_at__isnull=False),
    }
    return only, sorted(names), paths


def _added():
    # Columns a model has no field for. An interview score stops counting when its
    # interviewer's assignment is removed, which leaves no timestamp as a review's has.
    assigned = InterviewAssignment.objects.filter(
        interview=OuterRef("interview"), team=OuterRef("team"), interviewer=OuterRef("interviewer")
    )
    return {"interviews.InterviewScore": {"unassigned": ~Exists(assigned)}}


def _localize_images(answers, submission_id, image_paths):
    def local_path(match):
        return image_paths.get((submission_id, match[1]), "")

    for question, answer in answers.items():
        if isinstance(answer, str) and "/documents/images/" in answer:
            answers[question] = _IMAGE_URL.sub(local_path, answer)


def _records(tournament, only, image_paths):
    added = _added()
    fields_by_model, _left_out, scopes = catalog()
    for label, fields in fields_by_model.items():
        model = apps.get_model(label)
        path = scopes[model]
        filters = {"pk": tournament.pk} if path == "self" else {path: tournament}
        extra = added.get(label, {})
        rows = (
            model.objects.filter(only.get(label, Q()), **filters)
            .annotate(**extra)
            .order_by("pk")
            .values("id", *fields.split(), *extra)
        )
        for row in rows.iterator():
            if label == "core.Tournament":
                row["award_scoring"] = _without_reasons(row["award_scoring"])
            elif label == "documents.SubmissionVersion":
                _localize_images(row["answers"], row["submission"], image_paths)
            yield {"model": label, "pk": row.pop("id"), "fields": row}


def _without_reasons(award_scoring):
    # Hand overrides keep their numbers; the typed reason is a private note, like
    # PlaceOverride.reason and QualifyOverride.reason.
    scoring = dict(award_scoring or {})
    for key in ("overrides", "gameplay_overrides"):
        if isinstance(scoring.get(key), dict):
            scoring[key] = {
                team: {k: v for k, v in value.items() if k != "reason"}
                if isinstance(value, dict)
                else value
                for team, value in scoring[key].items()
            }
    return scoring


def _audit_rows(tournament, tz):
    # Contact data can be removed after the fact. Include the action and object identity,
    # never the stored values, object descriptions or login addresses.
    entries = (
        tournament_entries(tournament).select_related("content_type").order_by("timestamp", "pk")
    )
    for entry in entries.iterator():
        data = entry.additional_data
        yield (
            entry.timestamp.astimezone(tz).isoformat(),
            entry.actor_id,
            entry.get_action_display(),
            f"{entry.content_type.app_label}.{entry.content_type.model}",
            entry.object_pk,
            data.get("source"),
            data.get("event"),
            ", ".join(sorted(entry.changes_dict)),
        )


def _people(judged):
    # Named as the judging screens name them for organizers: the full name, else the e-mail.
    for user in User.objects.filter(pk__in=judged).order_by("pk").iterator():
        yield user.pk, user.get_full_name() or user.email


def _interview_results(tournament, evaluations):
    # The Interviews tab of the Ranking page, row for row: each league's scoring graph is
    # evaluated once for all of its interviews, and kept in ``evaluations`` for its standings.
    interviews = (
        Interview.objects.filter(league__tournament=tournament)
        .select_related("league")
        .prefetch_related("review_blocks__questions")
    )
    for interview in interviews.order_by("league__order", "league", "pk"):
        league = interview.league
        if league.pk not in evaluations:
            evaluations[league.pk] = overall.evaluate(league)
        for row in InterviewsTabMixin.card(league, interview, evaluations[league.pk])["rows"]:
            value = row["value"]
            yield (
                interview.league.abbrev,
                interview.pk,
                interview.name,
                row["team"].pk,
                row["team"].name,
                row["scored"],
                row["expected"],
                row["score"],
                row["max_points"],
                None if value is None else value.quantize(Decimal("0.01")),
            )


def _member(name):
    """The entry of a handed-in file: stored as it is when its format is already compressed, which
    deflating again only slows down."""
    entry = ZipInfo(name)
    packed = PurePosixPath(name).suffix.lower() in _COMPRESSED
    entry.compress_type = ZIP_STORED if packed else ZIP_DEFLATED
    return entry


def _files(archive, names):
    """Copies each file under its storage name, which tournament.json lists in each version's
    files and each inline image's file. Returns the names missing from storage."""
    missing = []
    for name in names:
        try:
            source = default_storage.open(name)
        except FileNotFoundError:
            missing.append(name)
            continue
        with source, archive.open(_member(name), "w") as member:
            copyfileobj(source, member)
    return missing


def _csv(archive, name, headers, rows):
    with (
        archive.open(name, "w") as member,
        TextIOWrapper(member, encoding="utf-8", newline="") as stream,
    ):
        writer = csv.writer(stream)
        writer.writerow(headers.split())
        writer.writerows(map(csv_safe, row) for row in rows)


def _standings(archive, tournament, generated, evaluations):
    for league in tournament.leagues.order_by("order", "pk"):
        provider = _providers.get(league.league_type)
        if provider is None:
            continue
        # Imports can bypass the abbreviation validator. Keep every page directly in standings/.
        prefix = (
            league.abbrev
            if re.fullmatch(r"[A-Z0-9]{1,10}", league.abbrev)
            else f"league-{league.pk}"
        )
        for stage, sections in provider.tables(league, evaluations.pop(league.pk, None)):
            suffix = f"stage-{stage.pk}" if stage else "overall"
            page = render_to_string(
                "tournament/export_standings.html",
                {"league": league, "stage": stage, "sections": sections, "generated": generated},
            )
            archive.writestr(f"standings/{prefix}-{suffix}.html", page)


def write_export(file, tournament):
    tz = tournament_tz(tournament)
    stamp = "%-d %b %Y %H:%M:%S %Z"
    generated = timezone.now().astimezone(tz).strftime(stamp)
    archived = tournament.archived_at
    teams = Team.objects.filter(league__tournament=tournament).order_by("league__order", "name")
    only, handed_in_files, image_paths = _handed_in(tournament)
    reviews = Review.objects.filter(
        only["documents.Review"], submission__team__league__tournament=tournament
    )
    scores = InterviewScore.objects.filter(
        only["interviews.InterviewScore"], interview__league__tournament=tournament
    )
    evaluations = {}  # league pk -> its overall.evaluate, until its standings are written
    with ZipFile(file, "w", compression=ZIP_DEFLATED) as archive:
        _csv(
            archive,
            "teams.csv",
            "id league name start_number seed",
            teams.values_list("pk", "league__abbrev", "name", "start_number", "seed").iterator(),
        )
        _csv(
            archive,
            "reviewers.csv",
            "id name",
            _people(reviews.values("reviewer")),
        )
        _csv(archive, "interviewers.csv", "id name", _people(scores.values("interviewer")))
        _csv(
            archive,
            "interview-results.csv",
            "league interview_id interview team_id team scored expected points max_points result",
            _interview_results(tournament, evaluations),
        )
        _csv(
            archive,
            "audit.csv",
            "when actor_id action model object_id source operation changed_fields",
            _audit_rows(tournament, tz),
        )
        for provider in _providers.values():
            for name, headers, rows in provider.csv_files(tournament, tz):
                _csv(archive, name, headers, rows)
        with (
            archive.open("tournament.json", "w") as member,
            TextIOWrapper(member, encoding="utf-8") as stream,
        ):
            stream.write("[")
            for index, record in enumerate(_records(tournament, only, image_paths)):
                if index:
                    stream.write(",")
                stream.write("\n")
                json.dump(record, stream, cls=DjangoJSONEncoder, ensure_ascii=False)
            stream.write("\n]\n")
        _standings(archive, tournament, generated, evaluations)
        missing = _files(archive, handed_in_files)
        # Last, so it can list the files missing from storage.
        archive.writestr(
            "README.md",
            render_to_string(
                "tournament/export_readme.txt",
                {
                    "tournament": tournament,
                    "generated": generated,
                    "archived": archived.astimezone(tz).strftime(stamp) if archived else None,
                    "missing": missing,
                },
            ),
        )
