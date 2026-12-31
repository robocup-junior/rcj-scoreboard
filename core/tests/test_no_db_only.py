"""No feature lives only in the database (W3-R3, DW7-L58 a/b, DW7-L46).

The 2026-11-07 sweep (``DBONLY.md``) found models and fields that only Django admin, a migration or
a test could reach: inspection points, checklists, who confirmed a condition, region admins. The
user's rule: a feature that exists must have a screen. This test pins it.

(a) Every project model (the enumeration of ``test_audit_scope.py``) needs a way for a
    non-admin user to write it, one of:

    * a ``ModelForm`` with ``Meta.model`` in project code (found by importing every module);
    * ``WRITERS``: model -> the URL name of the view that creates or edits it (the model is
      written by that view's POST or by a helper it calls);
    * ``ADMIN_ONLY``: model -> why no screen is wanted (DBONLY.md (a), "intended or bookkeeping");
    * ``PENDING``: model -> the open task that removes the gap. Reported as an expected failure
      (xfail) until that task lands; the test fails as soon as the model gains a path, so the
      entry must then be deleted.

(b) Every field in ``SHOWN_FIELDS`` is shown in at least one template. A field that is not shown
    yet sits in ``SHOWN_PENDING`` with the task that shows it (expected failure, strict).

The registries live here, not in ``core/db_only.py``, so that this task changes test files only.
Growing ``ADMIN_ONLY`` needs the user's OK (plan section 0).

DW7-L46 ("hidden or lost"): the answer, written down by the sweep, is that the mechanism for
putting a condition on a robot at inspection exists on the robot inspection page; only the
who/where record was hidden. ``SHOWN_FIELDS`` / ``SHOWN_PENDING`` keep that answer current.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from functools import cache
from pathlib import Path

import pytest
from django import forms
from django.apps import apps
from django.conf import settings
from django.urls import URLPattern, URLResolver, get_resolver

pytestmark = pytest.mark.django_db

_APPS = ("core", "soccer", "rescue", "inspection", "interviews")

# ---------------------------------------------------------------------------
# The registries
# ---------------------------------------------------------------------------

#: model label -> URL name of the view whose POST creates or edits it (directly or through a
#: helper it calls). Reviewed by hand against the sweep; the test checks the name still exists.
WRITERS: dict[str, str] = {
    "core.User": "accounts:verify",  # first sign-in by e-mail link creates the account
    "core.VolunteerProfile": "core:profile",
    "core.TournamentMembership": "tournament:people",  # Everyone: add organizer
    "core.StageRound": "tournament:stage_next_round",
    "core.StandingsTemplate": "tournament:league_standings_pdf",
    "core.TodoDismissal": "tournament:todo_dismiss",
    "core.HiddenReadyDisplay": "tournament:screen_ready_public",  # the Public tick of a ready-made display
    "core.PlaceOverride": "soccer:place_override",
    "core.QualifyOverride": "soccer:place_override",
    "core.CalendarExportLink": "tournament:ical_link_create",
    "core.ReqDifference": "tournament:locreq_difference",
    "core.ReqEditor": "tournament:locreq_setup",
    "core.ReqOrderStatus": "tournament:locreq_order",
    "core.ReqSnapshot": "tournament:locreq_setup",  # loading a list file keeps last year's lists
    "core.ApplicationMarker": "tournament:application_delete",
    "core.Checkin": "tournament:onsite",  # the On site desk: Check in
    "core.VoucherIssue": "tournament:onsite",  # the On site desk: Give voucher
    "core.RegistrationCase": "tournament:registration",  # Cvent registration: Add, Mark registered
    "core.AccommodationRequest": "tournament:volunteer_accommodation",  # Save, I need no bed
    "core.ProofFile": "tournament:volunteer_accommodation",  # upload, Delete
    "core.VisaLetter": "tournament:visa_letters",  # Upload letter, Remove
    "core.ReminderRule": "tournament:calendar_reminders",
    "core.NotificationOptIn": "core:notify_manage",
    "core.BackupRun": "core:backup_start",  # Back up now; the command fills in the run
    "core.NotificationRecipientState": "tournament:calendar_publish",  # planner baseline
    "core.NotifiedItemState": "tournament:calendar_publish",  # what each person was told
    "core.TeamFollow": "tournament:team_follow",
    "core.OutboundEmail": "tournament:mail_compose",
    "core.Mailing": "tournament:mail_compose",
    "core.EventCategory": "tournament:event_categories",
    "core.ContactKind": "tournament:contact_kinds",
    "core.FieldType": "tournament:field_types",
    "core.TeamEvent": "tournament:team_event_create",
    "core.TeamEventReferee": "tournament:team_event_create",  # the People rows of the form
    "core.TeamEventUser": "tournament:team_event_create",
    "core.PendingToast": "tournament:application_decide",  # tells the requester the outcome
    "core.ApplicationDecision": "tournament:application_decide",  # the decide view records it
    "core.ApplicationDraft": "tournament:volunteer_form",  # the form saves and clears it
    "core.UnconfirmedApplication": "tournament:volunteer_form",  # sent without signing in
    "core.PersonComment": "tournament:application_comment",  # the comment form
    "core.ApprovalGroup": "tournament:applications_groups",
    "core.ApprovalGroupMember": "tournament:applications_groups",
    "core.PrivacyNotice": "tournament:applications_notice",  # a tournament's own text
    "core.EnquiryMessage": "tournament:mail_enquiry_detail",  # replies and staff notes
    "core.UserPreference": "tournament:referee_list",  # list filters are saved by core.web.saved_filters._save
    "soccer.AwardScore": "soccer:ranking_overall",
    "soccer.SoccerStageConfig": "tournament:stage_series",
    "inspection.LeagueInspection": "inspection:setup",  # robots per team
    "inspection.InspectionPoint": "inspection:setup",
    "inspection.ChecklistTemplate": "inspection:checklists",
    "inspection.ChecklistItem": "inspection:checklist_edit",
    "inspection.Robot": "inspection:team",
    "inspection.Inspection": "inspection:team",
    "inspection.InspectionCondition": "inspection:team",
    "inspection.InspectionResult": "inspection:team",
    "interviews.InterviewBlock": "interviews:interview_edit",
    "interviews.InterviewQuestion": "interviews:interview_edit",
    "interviews.InterviewAssignment": "interviews:assignments",
    "interviews.InterviewScore": "interviews:score_save",
    "core.PersonAvailability": "tournament:calendar_referees_paint",
    "core.PersonQualification": "tournament:person_edit",  # the person form's fields
    "core.RoleRequirement": "tournament:role_edit",  # the role form's Requirements
    "soccer.RefereeLeagueEligibility": "tournament:referee_edit",
    "soccer.MatchNoteReview": "soccer:match_note_review",
    "soccer.MatchReferee": "soccer:match_referee_assign",
    "soccer.ResultSubmission": "soccer_api:match_result",
    "soccer.LiveEvent": "soccer_api:match_events",
    "soccer.LiveState": "soccer_api:match_events",
    "soccer.RefereePlanDraft": "soccer:referee_plan",
    "soccer.FieldAvailability": "tournament:calendar_paint",
    "soccer.FieldHoursDay": "tournament:calendar_paint",
    "soccer.LeagueScheduleOverrides": "tournament:league_edit",
    "rescue.RescueLeagueConfig": "tournament:league_create",  # provisioning of a Rescue league
    "rescue.RescueTechnicalChallengeScore": "rescue:stage_technical_challenge",
    "rescue.RunNoteReview": "rescue:stage_run_note_review",
    "rescue.RescueRunCounter": "rescue:stage_runs",  # saving the schedule assigns codes
    "rescue.RunPerson": "rescue:stage_run",  # the run page's Judge picker
    "rescue.RescuePublishedRound": "rescue:ranking_runs",
    "rescue.RescueRuleSet": "rescue:rule_set_edit",
    "rescue.RescueElementType": "rescue:stage_map_element_type_edit",
    "rescue.RescueTileDesign": "rescue_tiles:library_edit",
    "rescue.RescueStageRules": "rescue:stage_rules",
    "rescue.RescueOverallOverride": "rescue:ranking_overall",
}

#: DBONLY.md (a), "Intended or bookkeeping (listed, not a problem)": no screen is wanted.
#: ``core.ShortLink`` (also listed there) has a ``ModelForm``, so it needs no entry here.
ADMIN_ONLY: dict[str, str] = {
    "core.NotifierStatus": "single-row heartbeat of the notification sender; read on the notifications and Sending messages pages",
    "soccer.MatchCapabilityToken": "minted by the match page for the referee app; revoked from there",
    "core.JoinLink": "minted by JoinLink.create_for when a tournament is made; shown and rotated on the join settings page",
    "core.RoleAssignment": "given and taken through core.people.service (assign_role, assign_roles); shown on the volunteer pages",
    "core.RegionAdmin": "granted in Django admin by site admins (VA-09 a); a page is backlog NB-37",
    "core.SiteSettings": "site admins switch archive deletion (owner, 2026-12-20, #753) and sending mail (#184) on in Django admin",
    "inspection.ChecklistVersion": "immutable snapshot written when an inspection is recorded; needs no screen of its own",
    "rescue.RescueRuleSetVersion": "immutable snapshot written when a run is scored; its rule set's editor is the screen",
}

#: DBONLY.md (a) "Should have a screen": model -> (ledger rows, the wave-3 task that removes the
#: gap). Expected failures until that task lands.
PENDING: dict[str, tuple[str, str]] = {
    "core.ReqNote": ("venue requirements", "#858 step 2: notes and questions on a list"),
    "core.ReqChangeset": ("venue requirements", "#858 step 2: suggested changes"),
    "core.ReqChangesetAnswer": ("venue requirements", "#858 step 2: suggested changes"),
    "core.ReqShareGroup": ("venue requirements", "#858 step 3: leagues that share an item"),
    "core.ReqShareMember": ("venue requirements", "#858 step 3: leagues that share an item"),
    "core.ReqHall": ("venue requirements", "#858 step 4: the floor plan"),
    "core.ReqPlacement": ("venue requirements", "#858 step 4: the floor plan"),
}

#: "Model.field" -> shown in at least one template (DBONLY.md (b)).
SHOWN_FIELDS = (
    "Inspection.point",
    "Inspection.checklist_version",
    "InspectionCondition.met_by",
    "InspectionCondition.met_via",
    "InspectionCondition.met_occasion",
    "Inspection.cleared_by",
)

#: Fields of ``SHOWN_FIELDS`` that no template shows yet: field -> (ledger rows, task).
SHOWN_PENDING: dict[str, tuple[str, str]] = {}


# ---------------------------------------------------------------------------
# What the code has
# ---------------------------------------------------------------------------


def _project_models():
    """The enumeration of ``test_audit_scope.py``."""
    return [
        model
        for model in apps.get_models()
        if model._meta.app_label in _APPS and not model._meta.auto_created
    ]


def _subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _subclasses(sub)


@cache
def _modelform_models() -> frozenset[str]:
    """Labels of models with a project ``ModelForm`` (admin and test forms do not count)."""
    for app in _APPS:
        package = importlib.import_module(app)
        for module in pkgutil.walk_packages(package.__path__, f"{app}."):
            name = module.name
            if ".tests" in name or ".migrations" in name or ".management" in name:
                continue
            if name.endswith(".admin") or name.endswith(".conftest"):
                continue
            importlib.import_module(name)
    labels = set()
    for form in _subclasses(forms.ModelForm):
        model = getattr(getattr(form, "Meta", None), "model", None)
        module = form.__module__
        if model is None or module.split(".")[0] not in _APPS:
            continue
        if module.endswith(".admin") or ".tests" in module:
            continue
        labels.add(model._meta.label)
    return frozenset(labels)


@cache
def _route_names() -> frozenset[str]:
    names = set()

    def walk(patterns, namespace=""):
        for entry in patterns:
            if isinstance(entry, URLResolver):
                ns = (
                    f"{namespace}:{entry.namespace}"
                    if namespace and entry.namespace
                    else (entry.namespace or namespace)
                )
                walk(entry.url_patterns, ns)
            elif isinstance(entry, URLPattern) and entry.name:
                names.add(f"{namespace}:{entry.name}" if namespace else entry.name)

    walk(get_resolver().url_patterns)
    return frozenset(names)


def _has_path(label: str) -> bool:
    return label in _modelform_models() or label in WRITERS or label in ADMIN_ONLY


# ---------------------------------------------------------------------------
# (a) models
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_every_model_has_a_non_admin_write_path():
    problems = []
    for model in _project_models():
        label = model._meta.label
        if not _has_path(label) and label not in PENDING:
            problems.append(
                f"{label}: only Django admin, a migration or a service can write it. Give it a "
                "ModelForm, list the view that writes it in WRITERS, explain it in ADMIN_ONLY "
                "(needs the user's OK), or build the screen"
            )
    assert not problems, "\n" + "\n".join(problems)


def test_the_registries_are_not_stale():
    labels = {m._meta.label for m in _project_models()}
    forms_for = _modelform_models()
    problems = []
    for table, name in ((WRITERS, "WRITERS"), (ADMIN_ONLY, "ADMIN_ONLY"), (PENDING, "PENDING")):
        problems += [f"{name} names no model: {k}" for k in sorted(set(table) - labels)]
    problems += [
        f"WRITERS names no route for {label}: {view}"
        for label, view in sorted(WRITERS.items())
        if view not in _route_names()
    ]
    for label in sorted(set(ADMIN_ONLY) & forms_for):
        problems.append(f"ADMIN_ONLY lists {label}, which has a ModelForm: delete the entry")
    for label in sorted(set(WRITERS) & forms_for):
        problems.append(f"WRITERS lists {label}, which has a ModelForm: delete the entry")
    for label in sorted((set(WRITERS) | set(ADMIN_ONLY)) & set(PENDING)):
        problems.append(f"{label} is in PENDING but already has a path: delete the PENDING entry")
    for label in sorted(set(WRITERS) & set(ADMIN_ONLY)):
        problems.append(f"{label} is in both WRITERS and ADMIN_ONLY")
    problems += [f"ADMIN_ONLY {k} has no reason" for k, v in ADMIN_ONLY.items() if not v.strip()]
    assert not problems, "\n" + "\n".join(problems)


@pytest.mark.parametrize("label", sorted(PENDING))
def test_pending_models_are_expected_failures(label):
    ledger, task = PENDING[label]
    if label in _modelform_models() or label in WRITERS or label in ADMIN_ONLY:
        pytest.fail(f"{label} now has a non-admin write path: delete it from PENDING ({task})")
    pytest.xfail(f"{label} has no screen yet ({ledger}; {task})")


# ---------------------------------------------------------------------------
# (b) fields
# ---------------------------------------------------------------------------


@cache
def _template_text() -> str:
    roots = {Path(settings.BASE_DIR) / "templates"}
    for app in _APPS:
        roots.add(Path(importlib.import_module(app).__path__[0]) / "templates")
    chunks = []
    for root in sorted(roots):
        if root.is_dir():
            for path in sorted(root.rglob("*.html")):
                chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


#: Fields a template shows under another name: field -> a regex for the template text.
SHOWN_AS = {
    "InspectionCondition.met_by": r"condition\.met_text",
    "InspectionCondition.met_via": r"condition\.met_text",
    "InspectionCondition.met_occasion": r"condition\.met_text",
    # robot_readonly.html: "Checked against {{ entry.version.checklist.name }} v{{ ... }}"
    "Inspection.checklist_version": r"entry\.version\.checklist",
}


def _shown(field: str) -> bool:
    if field in SHOWN_AS:
        return bool(re.search(SHOWN_AS[field], _template_text()))
    attr = field.split(".", 1)[1]
    return bool(re.search(rf"(?:\.|['\"]){re.escape(attr)}(?![\w])", _template_text()))


@pytest.mark.sweep
def test_shown_fields_are_real_fields():
    problems = []
    for entry in SHOWN_FIELDS:
        model_name, field = entry.split(".")
        model = next((m for m in _project_models() if m.__name__ == model_name), None)
        if model is None or field not in {f.name for f in model._meta.get_fields()}:
            problems.append(f"SHOWN_FIELDS names no field: {entry}")
    problems += [
        f"SHOWN_PENDING not in SHOWN_FIELDS: {k}" for k in set(SHOWN_PENDING) - set(SHOWN_FIELDS)
    ]
    assert not problems, "\n" + "\n".join(problems)


@pytest.mark.sweep
@pytest.mark.parametrize("field", SHOWN_FIELDS)
def test_stored_fields_are_shown_somewhere(field):
    shown = _shown(field)
    if field in SHOWN_PENDING:
        ledger, task = SHOWN_PENDING[field]
        if shown:
            pytest.fail(f"{field} is shown now: delete it from SHOWN_PENDING ({task})")
        pytest.xfail(f"{field} is stored and shown nowhere ({ledger}; {task})")
    assert shown, f"{field} is stored but no template shows it"
