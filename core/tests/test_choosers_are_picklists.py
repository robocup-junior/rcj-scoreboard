"""Every chooser over teams, leagues, kinds of league, volunteers, referees, fields or regions is
the pick list (W3-R6; CALF-6, FE-07, MV-1, TP-09; checklist CHOOSERS.md).

A chooser is a place where a person picks entities: a ``<select>``, a search box that narrows a
list of entities, a group of 3+ checkboxes or radios, a ``<datalist>`` or a combobox. The one
approved widget is the pick list (``core.web.widgets.PickList``, ``{% picklist %}``,
``static/js/picklist.js``): a ``[data-picklist]`` root with ``[data-pl-row]`` rows, to which the
script adds the search box and the footer count. Anything else fails here.

Three layers, because each misses what the others see:

1. **Rendered.** Crawl every GET page the host and one league-scoped role may open (Soccer and
   Rescue, plus ``?edit=1``). Collect every ``<select>``,
   every search-like text box outside a ``[data-picklist]``, every group of 3+ same-name
   checkboxes or radios outside one, every ``<datalist>`` and ``role=combobox|listbox``. A
   ``select`` or group is an *entity* chooser when its values are primary keys of the world's
   Teams, Leagues, Fields, Referees or Volunteers, or its texts carry their names.
2. **Static.** (a) every form field aimed at one of those models (or named like one) must use a
   ``PickList`` widget; (b) a template grep for ``<select``, ``type="search"``, ``name="q"``,
   ``<datalist``, ``role=combobox|listbox`` and hand-made entity checkboxes; (c) a JS grep for
   hand-made choosers.
3. **The pick list itself.** Every ``[data-picklist]`` root found has its rows and checkboxes and
   its page loads ``picklist.js``, which builds the search box and the footer count (and the
   script still does), so a fake attribute fails.

The lists, each entry with one reason. Keys name the layer: ``route:<route name>.<field>``,
``tpl:<template>:<field>``, ``form:<Form>.<field>``, ``js:<file>``.

* ``ALLOWED_SINGLE`` / ``ALLOWED_TEXT`` / ``ALLOWED_ROW_TICKS`` / ``ALLOWED_JS``: choosers that
  stay as they are, and why.
* ``NOT_ENTITY``: every other ``<select>`` and search box in a template; none picks a team,
  league, discipline, volunteer, referee, field or region (CHOOSER-SWEEP D-15).
* ``KNOWN_GAPS``: choosers that must become the pick list and are not yet. Each names the sweep
  ID, its ledger rows and checklist row, and the task that builds it. They are expected failures
  (xfail); the test **fails** when a gap closes while still listed, so the closing task removes
  its entry (as in ``test_reachability.py``).

Like ``UNLINKED``, a list grows only with the user's OK.
"""

from __future__ import annotations

import html.parser
import inspect
import re
from pathlib import Path

import pytest
from django import forms
from django.db import models as dj_models

from core.tests.access_matrix_declarations import Outcome
from core.tests.access_matrix_helpers import (
    expected_outcome,
    route_kwargs,
    url_for,
)
from core.tests.chooser_world import (
    CALLERS,
    TOURNAMENT_ROUTES,
    chooser_world,
    new_client,
    send,
)
from core.web.widgets import PickList
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"
STATIC_JS = ROOT / "static" / "js"
SOCCER, RESCUE = "soccer", "rescue"
CRAWL_CALLERS = ("host", "soccer.committee")

# ---------------------------------------------------------------------------
# The lists. Growing any of them needs the user's OK.
# ---------------------------------------------------------------------------

_D = "CHOOSER-SWEEP"
ALLOWED_SINGLE: dict[str, str] = {
    # D-1: "a match is on one table" (MV-1 a, the Match schedule table row; page12 frag-A:116).
    "form:MatchScheduleForm.field": f"{_D} D-1: the match schedule's Table select; a match is on one table",
    "route:soccer:match_schedule.field": f"{_D} D-1: the match schedule's Table select",
    # A run has one judge: the Runs page's bulk Judge select and the preview's per-run one, as the
    # run page's Judge select.
    "tpl:templates/rescue/run_overview.html:judge": "a run has one judge, as on the run page",
    "route:rescue:stage_runs.judge": "a run has one judge, as on the run page",
    # MV-1 a: stays single.
    "tpl:templates/tournament/dashboard.html:team": "public team finder (user OK 2026-11-18): the plain "
    "select under team_finder.js, kept so the finder works without JavaScript",
}

ALLOWED_TEXT: dict[str, str] = {
    "route:rescue:stage_runs.q": "the runs list's team-name search, like the other filter bars' searches",
    "tpl:templates/rescue/_run_filter_controls.html:q": "the runs list's team-name search, like the other filter bars' searches",
    "tpl:templates/activity/_filter_controls.html:match": f"{_D} D-7: a match code typed in, not a search over a list",
    "route:tournament:activity.match": f"{_D} D-7: a match code typed in",
    "tpl:templates/mail/outgoing.html:q": f"{_D} D-9: searches mail text (subject, any address)",
    "route:tournament:mail_outgoing.q": f"{_D} D-9: searches mail text",
    "tpl:templates/soccer/inspection/_module_filter_controls.html:q": (
        "MAC, label, team and robot search in the Modules filter bar (user OK 2026-11-15), "
        "like the other text searches"
    ),
    "route:soccer:modules.q": "MAC, label, team and robot search in the Modules filter bar (user OK 2026-11-15)",
    # D-8 b moved from the old staff roles page: organizers type a new address (anyone); the
    # datalist only suggests known accounts (Everyone's Add organizer, Add person).
    "tpl:templates/people/_known_accounts.html:known-accounts": (
        f"{_D} D-8 b: the address is typed (anyone); the datalist only suggests known accounts"
    ),
    **{
        f"route:{name}.known-accounts": f"{_D} D-8 b: address suggestions for organizers"
        for name in (
            "tournament:people",
            "tournament:person_create",
            "soccer:people",
            "rescue:people",
            "onstage:people",
        )
    },
    "tpl:templates/rescue/map_editor.html:search": "map tiles, not an entity (search over the tile palette)",
    "route:rescue:stage_map_editor.Search tiles": "map tiles, not an entity",
    "tpl:templates/portal/document.html:Search {{ question.title }}": "conversion pending: PickList only supports multiple choices; a team vote is single-choice (user OK 2026-11-13; to do: #539)",
    "tpl:templates/cabinet/_filter_controls.html:q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    "tpl:templates/documents/_reviewer_status_controls.html:r_q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    "tpl:templates/documents/_status_controls.html:q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    "tpl:templates/documents/teams.html:q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    "route:cabinet:browse.q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    "route:documents:submissions.q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    "route:documents:submissions.r_q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    "route:documents:teams.q": "documents port: a team-name search over a table of teams (spec 2026-11-12 Ranking filter bar: League pick list, Team search), like team_access_filter.js",
    # User OK 2026-11-13: the template filters' name search is a free-text search, not a pick.
    "tpl:templates/documents/_type_filter_controls.html:q": "template-name search in the Templates filter bar (user OK 2026-11-13), like the other filter bars' search boxes",
    "route:documents:tournament_types.q": "template-name search in the Templates filter bar (user OK 2026-11-13), like the other filter bars' search boxes",
    "tpl:templates/inspection/_checklist_filter_controls.html:q": "checklist-name search in the Checklists filter bar (user OK 2026-11-14), like the Templates filter bar",
    "route:inspection:checklists.q": "checklist-name search in the Checklists filter bar (user OK 2026-11-14), like the Templates filter bar",
    "tpl:templates/documents/_answers_controls.html:q": "question-text search in the Answers filter bar (user OK 2026-11-13), like the other filter bars' search boxes",
    "route:documents:answers.q": "question-text search in the Answers filter bar (user OK 2026-11-13), like the other filter bars' search boxes",
    "tpl:templates/inspection/_inspections_filter_controls.html:q": "team-name search in the Inspections filter bar (user OK 2026-11-15), like the other team-name searches",
    "route:inspection:hub.q": "team-name search in the Inspections filter bar (user OK 2026-11-15), like the other team-name searches",
}

ALLOWED_ROW_TICKS: dict[str, str] = {
    f"{key}": f"{_D} D-10: ticks on the rows of a result table (mail the selected teams), not a chooser"
    for key in ("tpl:templates/mail/_compose_recipients.html:teams",)
}
ALLOWED_ROW_TICKS.update(
    {
        key: "documents port: ticks on the rows of the Status table (message the selected teams), not a chooser"
        for key in (
            "tpl:templates/documents/submissions.html:teams",
            "route:documents:submissions.teams",
        )
    }
)

ALLOWED_JS: dict[str, str] = {
    "js:rescue_map_editor.js": "the map editor's tile palette search, not an entity",
    "js:portal_form.js": "team portal form: only the team-vote search filter (see the portal/document.html "
    "entry); conversion pending: PickList only supports multiple choices, a team vote is single-choice (user OK 2026-11-13; to do: #539)",
    "js:team_access_filter.js": "a team-name search over a table of per-team forms (rows with "
    "unsaved edits); its league filter is the pick list",
    "js:team_finder.js": "public team finder (user OK 2026-11-18)",
}

_NOT_ENTITY_ENUM = f"{_D} a short list of options, not a team, league, discipline, volunteer, referee, field or region"
NOT_ENTITY: dict[str, str] = {
    "form:OrganizerRequestForm.region": "conversion pending: PickList only supports multiple choices; region must stay single-choice",
    "form:OrganizerRequestForm.timezone": "W3-FU-6 FU6-NEW-ZONE, tentatively accepted 2026-11-10",
    "tpl:templates/field/type_delete.html:move_to": "W3-FU-6 FU6-ADDED-RECORDS, tentatively accepted 2026-11-10",
    "tpl:templates/inspection/setup.html:checklist": "W3-FU-6 FU6-ADDED-RECORDS, tentatively accepted 2026-11-10",
    "tpl:templates/inspection/setup.html:existing": "W3-FU-6 FU6-ADDED-RECORDS, tentatively accepted 2026-11-10",
    "tpl:templates/inspection/team_record.html:checklist": "IN-04 Q36: the user chose a dropdown of the checklists to compare with, 2026-11-14 (the texts name leagues, not the values)",
    "tpl:templates/team/contact_kind_delete.html:move_to": "W3-FU-6 FU6-ADDED-RECORDS, tentatively accepted 2026-11-10",
    "tpl:templates/inspection/setup.html:moment": "W3-FU-6 FU6-ADDED-SETTINGS, tentatively accepted 2026-11-10",
    "tpl:templates/inspection/setup.html:new_moment": "W3-FU-6 FU6-ADDED-SETTINGS, tentatively accepted 2026-11-10",
    "tpl:templates/inspection/setup.html:new_league": "conversion pending: PickList only supports multiple choices; league must stay single-choice",
    "form:CalendarPaintForm.fields": "an id list posted by the calendar's script; no widget is rendered",
    "form:_FieldAdminForm.leagues": "conversion pending: Django admin does not load picklist.js or the pick list styles; needs admin asset integration",
    "form:RefereeTeamConflictAdminForm.referee": "conversion pending: PickList only supports multiple choices; referee must stay single-choice",
    "form:RefereeTeamConflictAdminForm.team": "conversion pending: PickList only supports multiple choices; team must stay single-choice",
    **{
        f"tpl:templates/{path}": reason
        for path, reason in {
            "activity/_filter_controls.html:source": f"{_D} Source is a short list of kinds (MV-1 a keeps it single)",
            "documents/_type_filter_controls.html:audience": f"{_D} For is Everyone plus the sports, a short list (user OK 2026-11-13)",
            "documents/_type_list.html:audience": f"{_D} For is Everyone plus the sports, a short list (user OK 2026-11-13)",
            "interviews/templates.html:audience": f"{_D} For is Everyone plus the sports, a short list (user OK 2026-11-18)",
            "inspection/_checklist_filter_controls.html:sport": f"{_D} Sport is the sports with inspection, a short list (user OK 2026-11-14)",
            "inspection/_inspections_filter_controls.html:status": f"{_D} Status is passed / conditional / failed / missing, a short list (user OK 2026-11-15)",
            "soccer/inspection/_module_filter_controls.html:assigned": f"{_D} Assigned is to a robot / not assigned, a short list (user OK 2026-11-15)",
            "inspection/_checklist_list.html:league_type": f"{_D} For is the sports with inspection, a short list (user OK 2026-11-14)",
            "activity/_filter_controls.html:what": f"{_D} What is a short list of kinds",
            "calendar/_by_bar.html:experience": "experience level of a referee (People view filter): a short list",
            "calendar/_component.html:Day": "a day of the tournament, not an entity: user-requested compact drop-down (round 3)",
            "calendar/_readonly.html:Day": "the read-only calendar's copy of calendar/_component.html:Day: a day of the tournament, not an entity",
            "calendar/_component.html:Show by": "a view mode (location, people, team), not an entity: user-requested compact drop-down (round 3)",
            "field/types.html:new_group": "group of a new field type (soccer or rescue): a short list",
            "locations/add.html:group": "a location group to add (soccer field, rescue field, room), not an entity: user-requested compact drop-down (round 3)",
            "locations/add.html:table_type": "field type of the group (1v1, 2v2, Line, Maze...)",
            "locations/page.html:table_type": "field type of the group (1v1, 2v2, Line, Maze...)",
            "mail/compose.html:template-pick": "which mail template: not an entity of the list",
            "notifications/_reminder_editor.html:rem-category": "a category of event",
            "notifications/_reminder_rows.html:{{ name }}__unit": "unit of a reminder (minutes, hours, days)",
            "rescue/judge_line.html:select": "kind of victim or zone in the judge's screen",
            "rescue/_map_save_as_modal.html:target_stage": "a stage, not an entity of the list",
            "rescue/_run_filter_controls.html:round": f"{_D} C-13 note: rounds are not an entity of the list",
            "rescue/_run_filter_controls.html:status": "run status",
            "setup/stage_series.html:{{ prefix }}intake": "how a stage takes its teams",
            "setup/stage_series.html:{{ prefix }}kind": "kind of stage",
            "setup/stage_series.html:{{ prefix }}legs": "number of legs",
            "setup/stage_series.html:{{ prefix }}size": "size of a stage",
            "soccer/_match_referees.html:role": "Main / Assistant / Reserve; W3-A16 removes it (FLD-6 b)",
            "soccer/_publish_split.html:verb": "what to do with the ticked matches",
            "soccer/standings/_qualify_override.html:qualifies": "yes / no / automatic",
            "stage/autoplace_confirm.html:round": "a round of a stage",
            "team_events/categories.html:new_scheduling": "how a category is scheduled",
            "team_events/categories.html:scheduling_{{ c.pk }}": "how a category is scheduled",
            "team_events/category_delete.html:move_to": "another event category",
            "team/import_preview.html:decision-{{ r.row_number }}-{{ forloop.counter0 }}": (
                f"{_D} D-5: a decision about a contact's consent, not an entity"
            ),
            "documents/_block_builder.html:select": "documents port: kind of question in the form builder",
            "documents/_reviewer_status_controls.html:r_document": "documents port: a document of the tournament, not a team, league or other listed entity",
            "documents/_reviewer_status_controls.html:r_status": "documents port: review status",
            "documents/_reviewers_controls.html:document": "documents port: a document of the tournament",
            "documents/_status_controls.html:item": "documents port: a document of the tournament",
            "documents/_answers_controls.html:document": "Answers tab: a document of the tournament, like the Status filter (user OK 2026-11-13)",
            "documents/_answers_controls.html:block": f"{_D} a block name of a document, a short list (user OK 2026-11-13)",
            "documents/_status_controls.html:status": "documents port: hand-in status",
            "documents/hub.html:requirement": "documents port: Required / Optional / Off",
            "documents/hub.html:type": "documents port: a template to add a document from",
            "interviews/hub.html:template": "documents port: a template to add an interview from (user OK 2026-11-18)",
            "documents/hub.html:zone": "documents port: time zone of a deadline",
            "portal/document.html:Autosave delay": "team portal: 1 / 3 / 5 / 10 seconds, beside the save status (2026-11-13 team portal design)",
            "portal/document.html:portal-sections": "team portal: the Sections jump dropdown on phones (2026-11-13 team portal design)",
            "portal/document.html:{{ question.question_id }}": "documents port: a choice question's own options in a team's hand-in",
            "people/_type_select.html:row_type_{{ person.pk }}": "conversion pending: people.js reads select[data-row-type]; needs JS changes and single-choice pick list support",
        }.items()
    },
}


# id -> (ledger rows, checklist row, task, what, marks). Marks are the findings that make it a
# gap: when every mark has gone the entry has to go too, and a mark that goes stale on its own
# fails as well, so the closing task cannot forget.
def _gap(ledger, ck, task, what, *marks):
    return (ledger, ck, task, what, tuple(marks))


_P = "tpl:templates/"
KNOWN_GAPS: dict[str, tuple[str, str, str, str, tuple[str, ...]]] = {
    "C-1": _gap(
        "CALF-6",
        "CK-CHOOSERS-15",
        "W3-B2",
        "Teams list: name box instead of the Teams pick list",
        _P + "_filter_league_name.html:q",
        "route:tournament:team_list_all.q",
    ),
    "C-2": _gap(
        "CALF-6",
        "CK-CHOOSERS-16",
        "W3-B2",
        "Referees list: name box instead of the Referees pick list",
        _P + "_filter_league_name.html:q",
        "route:tournament:referee_list.q",
    ),
    "C-3": _gap(
        "CALF-6, MV-1",
        "CK-CHOOSERS-01",
        "W3-B5",
        "Everyone and Volunteer applications: name/e-mail box instead of the People pick list",
        _P + "people/_filter_controls.html:q",
        _P + "people/_application_filters.html:q",
        "route:tournament:people.q",
        "route:soccer:people.q",
        "route:rescue:people.q",
        "route:onstage:people.q",
        "route:tournament:applications.q",
        "route:tournament:applications_approved.q",
        "route:tournament:applications_declined.q",
    ),
    "C-7": _gap(
        "CALF-6, MV-1",
        "CK-CHOOSERS-04",
        "W3-B5",
        "Dashboard approved volunteers: search box",
        _P + "tournament/_volunteer_panel.html:approved-search",
        "route:tournament:dashboard.approved-search",
        "js:approved_volunteers.js",
    ),
    "C-8": _gap(
        "CALF-6, FE-07",
        "CK-CHOOSERS-05",
        "W3-B5",
        "Add a team to a stage: plain team select",
        "form:StageEntryForm.team",
        "route:tournament:entry_create.team",
    ),
    "C-9": _gap(
        "CALF-6, FE-07",
        "CK-CHOOSERS-06",
        "W3-B5",
        "Module registry: plain grouped team select",
        "form:ModuleForm.team",
        "route:soccer:modules.team",
        "route:soccer:module_edit.team",
        "route:tournament:setup_modules.team",
    ),
    "C-10": _gap(
        "CALF-6, FLD-6, FE-07",
        "CK-CHOOSERS-20",
        "W3-A16",
        "Match page: plain referee select",
        _P + "soccer/_match_referees.html:referee",
        "route:soccer:match_edit.referee",
    ),
    "C-11": _gap(
        "CALF-6",
        "none (Rescue proposal CH-1)",
        "Rescue proposal CH-1 / X-12 (not built)",
        "Rescue run edit and run page: plain team and field selects",
        "form:RunPageForm.field",
        "form:RescueRunForm.team",
        "route:rescue:stage_run_edit.team",
        "route:rescue:stage_run.field",
    ),
    "C-12": _gap(
        "CALF-6",
        "none (Rescue proposal X-12)",
        "Rescue proposal CH-1 / X-12 (not built)",
        "Rescue runs list: native select of fields in the filter bar",
        _P + "rescue/_run_filter_controls.html:field",
        "route:rescue:stage_runs.field",
    ),
    "C-15": _gap(
        "CALF-6, WZ-09",
        "CK-CHOOSERS-21",
        "W3-D1-fu",
        "Choose leagues: hand-made checkbox per league",
        _P + "league/select.html:leagues",
        "route:tournament:league_select.leagues",
    ),
    "C-19": _gap(
        "CALF-6, FE-07",
        "CK-CHOOSERS-08",
        "W3-B5",
        "Volunteer role edit: plain league select",
        "form:VolunteerRoleForm.league",
        "route:tournament:role_edit.league",
    ),
    "C-20": _gap(
        "CALF-6, MV-1",
        "CK-CHOOSERS-09",
        "W3-B5",
        "Dashboard to-do: plain league filter select",
        _P + "tournament/dashboard.html:Filter the to-do list by league",
        "route:tournament:dashboard.select",
    ),
    "C-22": _gap(
        "CALF-6, FE-07",
        "CK-CHOOSERS-11",
        "W3-B5",
        "Fixture preview: plain team select per seat",
        _P + "stage/_seat_select.html:seat-{{ seat }}",
    ),
    "C-23-forms": _gap(
        "CALF-6, FE-07",
        "CK-CHOOSERS-12",
        "W3-B5",
        "Region selects on the team, referee, tournament create and CatiGoal forms",
        "form:TeamForm.home_region",
        "form:RefereeForm.home_region",
        "form:TournamentCreateForm.region",
        "form:CatigoalImportForm.region",
    ),
    "C-23-filter": _gap(
        "CALF-6, TP-09",
        "CK-CHOOSERS-17",
        "W3-B2",
        "Teams list: Region filter is a single select; TP-09 makes it multi",
        _P + "team/_filter_controls.html:region",
    ),
    "TP-09-inspection": _gap(
        "TP-09",
        "CK-FILTERBAR (W3-B2)",
        "W3-B2",
        "Teams list: Inspection filter is a single select; TP-09 makes it multi",
        _P + "team/_filter_controls.html:inspection",
    ),
    "TP-09-status": _gap(
        "TP-09",
        "CK-FILTERBAR (W3-B2)",
        "W3-B2",
        "Referees list: Status filter is a single select; TP-09 makes it multi",
        _P + "referee/_filter_controls.html:status",
    ),
    "TP-09-event": _gap(
        "TP-09",
        "CK-FILTERBAR (W3-B2)",
        "W3-B2",
        "Activity: Event filter is a single select; TP-09 makes it multi",
        _P + "activity/_filter_controls.html:event",
    ),
    "C-24": _gap(
        "CALF-6, ST-12",
        "CK-CHOOSERS-22",
        "W3-D5-fu",
        "Stage series: Copy from league is a plain league select",
        _P + "setup/stage_series.html:copy_source.{{ section.league.abbrev }}",
    ),
    "C-25": _gap(
        "CALF-6, MV-1",
        "CK-CHOOSERS-18",
        "W3-B2",
        "Activity: Who is a plain select",
        _P + "activity/_filter_controls.html:who",
    ),
    "C-27": _gap(
        "CALF-6, FE-07",
        "CK-CHOOSERS-14",
        "W3-B5",
        "Robot inspection: hand-made module combobox",
        _P + "soccer/inspection/_robot_modules.html:module_pk",
        "js:module_combobox.js",
    ),
    "TZ": _gap(
        "CALF-6, FE-07",
        "CK-PICK1-24 (time zone)",
        "W3-B5",
        "Time zone selects (the single-choice mode from the absorbed W3-D9)",
        "form:CatigoalImportForm.timezone",
        "form:TournamentCreateForm.timezone",
        "form:TournamentSettingsForm.timezone",
        "form:TournamentUpdateForm.timezone",
    ),
}

# ---------------------------------------------------------------------------
# What counts
# ---------------------------------------------------------------------------

_SEARCH_LIKE = re.compile(r"(^|[^a-z])(q|search|filter|find|query|contains)([^a-z]|$)", re.I)
_ENTITY_NAME = re.compile(
    r"^(team|teams|league|leagues|field|fields|referee|referees|volunteer|volunteers|"
    r"discipline|disciplines|region|regions|home_region|time_?zone|copy_source[.\w]*)$"
)
_VOID = {"input", "br", "hr", "img", "meta", "link", "source", "area", "col", "wbr"}


class Chooser:
    def __init__(self, kind, name="", ident="", placeholder="", multiple=False):
        self.kind, self.name, self.ident = kind, name, ident
        self.placeholder, self.multiple = placeholder, multiple
        self.options: list[tuple[str, str]] = []  # (value, text)
        self.in_picklist = False

    @property
    def field(self):
        return self.name or self.ident or self.placeholder or self.kind


class Page(html.parser.HTMLParser):
    """Choosers of one HTML page, with the pick-list roots seen."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.choosers: list[Chooser] = []
        self.roots: list[dict] = []
        self.scripts: list[str] = []
        self._select = None
        self._option = None
        self._labels: list[dict] = []
        self._label_text: dict[str, str] = {}
        self._boxes: list[tuple[Chooser, str, list]] = []  # chooser, id, wrapping label

    def _in_picklist(self):
        return any(flag for _, flag in self.stack)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        picklist = "data-picklist" in a
        if picklist:
            self.roots.append({"attrs": a, "rows": 0, "boxes": 0})
        if tag == "script" and a.get("src"):
            self.scripts.append(a["src"])
        if self._in_picklist() or picklist:
            root = self.roots[-1]
            if "data-pl-row" in a:
                root["rows"] += 1
            if (
                tag == "input"
                and a.get("type") in ("checkbox", "radio")
                and "data-pl-tick" not in a
            ):
                root["boxes"] += 1
        if tag == "select":
            self._select = Chooser(
                "select", a.get("name", ""), a.get("id", ""), multiple="multiple" in a
            )
            self._select.in_picklist = self._in_picklist()
        elif tag == "option" and self._select is not None:
            self._option = [a.get("value", ""), ""]
        elif tag == "input":
            kind = (a.get("type") or "text").lower()
            probe = " ".join(a.get(k, "") for k in ("name", "id", "placeholder", "aria-label"))
            if kind == "search" or (kind == "text" and _SEARCH_LIKE.search(probe)):
                c = Chooser("text", a.get("name", ""), a.get("id", ""), a.get("placeholder", ""))
                c.in_picklist = self._in_picklist()
                self.choosers.append(c)
            elif kind in ("checkbox", "radio") and "data-pl-tick" not in a:
                c = Chooser("box", a.get("name", ""), a.get("id", ""))
                c.in_picklist = self._in_picklist()
                c.options.append((a.get("value", ""), ""))
                self._boxes.append((c, a.get("id", ""), [d for d in self._labels]))
        elif tag == "datalist":
            c = Chooser("datalist", a.get("name", ""), a.get("id", ""))
            c.in_picklist = self._in_picklist()
            self.choosers.append(c)
        elif tag == "label":
            self._labels.append({"for": a.get("for", ""), "text": ""})
        if a.get("role") in ("combobox", "listbox"):
            c = Chooser(a["role"], a.get("name", ""), a.get("id", ""))
            c.in_picklist = self._in_picklist()
            self.choosers.append(c)
        if tag not in _VOID:
            self.stack.append((tag, picklist))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag == "option" and self._option is not None and self._select is not None:
            value, text = self._option
            self._select.options.append((value, text.strip()))
            self._option = None
        elif tag == "select" and self._select is not None:
            self.choosers.append(self._select)
            self._select = None
        elif tag == "label" and self._labels:
            label = self._labels.pop()
            if label["for"]:
                self._label_text[label["for"]] = label["text"].strip()
        if tag in _VOID:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._option is not None:
            self._option[1] += data
        for label in self._labels:
            label["text"] += data
        self._tail = data

    def close(self):
        super().close()
        groups: dict[str, Chooser] = {}
        for c, ident, wrapping in self._boxes:
            text = self._label_text.get(ident) or (wrapping[-1]["text"].strip() if wrapping else "")
            if c.in_picklist or not c.name:
                continue
            group = groups.setdefault(c.name, Chooser("group", c.name))
            group.options.append((c.options[0][0], text))
        self.choosers.extend(g for g in groups.values() if len(g.options) >= 3)


def parse(markup: str) -> Page:
    page = Page()
    page.feed(markup)
    page.close()
    return page


def pick_list_problems(page: Page) -> list[str]:
    """What is wrong with the ``[data-picklist]`` roots of a page (a fake attribute fails).

    ``picklist.js`` builds the search box and the footer count for a root that has rows with
    checkboxes, and does nothing for an empty one (nothing to choose). So a root must load the
    script, may not hold a ``<select>``, a datalist or a ready-made search box of its own, and a
    row must hold its checkbox.
    """
    problems = []
    loads_script = any("picklist" in src for src in page.scripts)
    for root in page.roots:
        if root["rows"] and not root["boxes"]:
            problems.append("a [data-picklist] root whose rows hold no checkbox")
        if root["rows"] and not loads_script:
            problems.append("a [data-picklist] page that does not load picklist.js (no search box)")
    problems += [
        f"a {c.kind} ({c.field}) inside a [data-picklist] root: it is a fake pick list"
        for c in page.choosers
        if c.in_picklist
    ]
    return problems


def is_entity(c: Chooser, world) -> bool:
    """Name-independent: the world's keys, or its names, are what the chooser lists."""
    if c.kind not in ("select", "group"):
        return True
    values = [v for v, _ in c.options if v]
    texts = " ".join(t for _, t in c.options)
    if any(n in texts for n in world.names):
        return True
    if any(rx.match(t.strip()) for _, t in c.options for rx in world.league_texts):
        return True
    # By key. Small numbers (ratings, counts, 1..4) are also somebody's primary key, so only
    # values from 10 up count; the world has more than ten of each thing a chooser lists.
    for pks in world.pks.values():
        hits = [v for v in values if v in pks and v.isdigit() and int(v) >= 10]
        if len(hits) >= 3 and len(hits) * 2 > len(values):
            return True
    return False


# ---------------------------------------------------------------------------
# Layer 1: rendered
# ---------------------------------------------------------------------------


def _pages(world):
    base = world.base
    for kind in CRAWL_CALLERS:
        client = new_client(kind, base)
        caller = CALLERS[kind]
        for route in TOURNAMENT_ROUTES:
            if route.view is not None and not hasattr(route.view, "get"):
                continue
            suffixes = ["", "?edit=1"]
            for sport in route.sports:
                if (
                    expected_outcome(route, caller, "GET", public=True, sport=sport, world=base)
                    is not Outcome.ALLOW
                ):
                    continue
                url = url_for(route, route_kwargs(route, base, sport))
                for suffix in suffixes:
                    response = send(client, "get", url + suffix)
                    if response.status_code != 200 or not response.get(
                        "Content-Type", ""
                    ).startswith("text/html"):
                        continue
                    yield route.name, kind, response.content.decode()


def rendered_findings(world):
    """``{key: description}`` of the entity choosers that are not pick lists, plus the pick-list
    problems."""
    found: dict[str, str] = {}
    problems: list[str] = []
    roots = 0
    for route, kind, markup in _pages(world):
        page = parse(markup)
        roots += len(page.roots)
        problems += [f"{route} ({kind}): {p}" for p in pick_list_problems(page)]
        for c in page.choosers:
            if c.in_picklist:
                continue  # reported by pick_list_problems
            if c.kind in ("select", "group") and not is_entity(c, world):
                continue
            sample = " | ".join(t for _, t in c.options[:3])
            found[f"route:{route}.{c.field}"] = f"{c.kind} on {route}" + (
                f", options: {sample}" if sample else ""
            )
    return found, sorted(set(problems)), roots


# ---------------------------------------------------------------------------
# Layer 2: static
# ---------------------------------------------------------------------------

_ENTITY_MODELS = ("Team", "League", "Field", "Referee", "Person")
_SELECTY = (forms.Select, forms.SelectMultiple, forms.RadioSelect, forms.CheckboxSelectMultiple)


def _all_subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _all_subclasses(sub)


def _fields_of(cls, pool):
    """The form's fields as a page would get them: instantiated with what its ``__init__`` asks
    for when that works (``__init__`` often swaps in a pick list or adds a field), else the
    declared ``base_fields``."""
    try:
        params = inspect.signature(cls.__init__).parameters
    except TypeError, ValueError:
        params = {}
    kwargs = {name: pool[name] for name in params if name in pool}
    for attempt in (kwargs, {}):
        try:
            return cls(**attempt).fields
        except Exception:
            continue
    return getattr(cls, "base_fields", {})


def form_findings(pool):
    found: dict[str, str] = {}
    for cls in {c for c in _all_subclasses(forms.BaseForm)}:
        if (
            cls.__module__.split(".")[0] not in ("core", "rescue", "soccer")
            or ".tests" in cls.__module__
        ):
            continue
        for name, f in _fields_of(cls, pool).items():
            if isinstance(f.widget, PickList) or not isinstance(f.widget, _SELECTY):
                continue
            queryset = getattr(f, "queryset", None)
            model = queryset.model.__name__ if isinstance(queryset, dj_models.QuerySet) else ""
            if model in _ENTITY_MODELS or (not model and _ENTITY_NAME.match(name)):
                found[f"form:{cls.__name__}.{name}"] = (
                    f"{type(f.widget).__name__} in {cls.__module__}"
                )
    return found


_TAG = re.compile(r"<(select|datalist)\b[^>]*>|<input\b[^>]*>", re.I | re.S)
_ATTR = lambda tag, attr: (  # noqa: E731
    m.group(1) if (m := re.search(rf'\b{attr}="([^"]*)"', tag)) else ""
)


def template_findings():
    found: dict[str, str] = {}
    for path in sorted(TEMPLATES.rglob("*.html")):
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text()
        for m in _TAG.finditer(text):
            tag = m.group(0)
            kind = m.group(1) or "input"
            ident = _ATTR(tag, "name") or _ATTR(tag, "id") or _ATTR(tag, "aria-label")
            if kind == "input":
                itype = _ATTR(tag, "type")
                name = _ATTR(tag, "name")
                if itype == "hidden":
                    continue
                if itype == "search" or name == "q":
                    found[f"tpl:{rel}:{ident or 'search'}"] = "search box"
                elif itype == "checkbox" and _ENTITY_NAME.match(name):
                    found[f"tpl:{rel}:{name}"] = "hand-made entity checkbox"
                if 'role="combobox"' in tag or 'role="listbox"' in tag:
                    found[f"tpl:{rel}:{ident or 'combobox'}"] = "combobox"
            else:
                found[f"tpl:{rel}:{ident or kind}"] = kind
        for role in re.finditer(r'<[a-z0-9]+\b[^>]*role="(combobox|listbox)"[^>]*>', text):
            if not role.group(0).startswith("<input"):
                found[f"tpl:{rel}:{_ATTR(role.group(0), 'id') or role.group(1)}"] = role.group(1)
    return found


_JS_MARK = re.compile(
    r"createElement\(\s*[\"'](select|datalist)[\"']|combobox|listbox|data-conflict-list|"
    r"data-team-row|type=[\"']?search|data-approved-search|module-search|referee-conflict-search|"
    r"filter-q|filter-text|[-_]search[\"'\]]|search-input|getElementById\([\"'][^\"']*"
    r"(search|filter)"
)
WIDGET_JS = "picklist.js"


def js_findings():
    found = {}
    for path in sorted(STATIC_JS.glob("*.js")):
        if path.name.endswith(".min.js") or path.name == WIDGET_JS:
            continue
        if _JS_MARK.search(path.read_text()):
            found[f"js:{path.name}"] = "builds or filters a chooser by hand"
    return found


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


def judge(found: dict[str, str], layers: set[str]):
    """``(unexpected, stale)`` for the findings of ``layers`` against all the lists."""
    covered: dict[str, str] = {}
    for table, label in (
        (ALLOWED_SINGLE, "ALLOWED_SINGLE"),
        (ALLOWED_TEXT, "ALLOWED_TEXT"),
        (ALLOWED_ROW_TICKS, "ALLOWED_ROW_TICKS"),
        (ALLOWED_JS, "ALLOWED_JS"),
        (NOT_ENTITY, "NOT_ENTITY"),
    ):
        covered.update({k: label for k in table})
    for gap_id, (_l, _c, _t, _w, marks) in KNOWN_GAPS.items():
        covered.update({k: f"KNOWN_GAPS {gap_id}" for k in marks})
    unexpected = {k: v for k, v in found.items() if k not in covered}
    stale = {
        k: where for k, where in covered.items() if k.split(":", 1)[0] in layers and k not in found
    }
    return unexpected, stale


def _gap_text(marks):
    lines = []
    for gap_id, (ledger, ck, task, what, _m) in KNOWN_GAPS.items():
        if any(m in marks for m in KNOWN_GAPS[gap_id][4]):
            lines.append(f"{gap_id} ({ledger}; {ck}; {task}): {what}")
    return lines


def test_every_chooser_is_the_pick_list(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = chooser_world()
    rendered, pick_problems, roots = rendered_findings(world)
    base = world.base
    pool = {
        "tournament": base.tournament,
        "league": base.league[SOCCER],
        "stage": base.stage[SOCCER],
        "user": make_caller("host", base.tournament),
    }
    found = {**rendered, **form_findings(pool), **template_findings(), **js_findings()}

    unexpected, stale = judge(found, {"route", "form", "tpl", "js"})
    problems = [
        f"NEW chooser that is not the pick list: {key} ({found[key]}). Use PickList / "
        "{% picklist %}, or ask the user to add it to the right list with a reason."
        for key in sorted(unexpected)
    ]
    problems += [
        f"{where} entry no longer matches a chooser, remove it: {key}"
        for key, where in sorted(stale.items())
    ]
    problems += [f"pick list contract: {p}" for p in pick_problems]
    if roots == 0:
        problems.append("the crawl found no [data-picklist] at all: the crawl itself is broken")
    assert not problems, "\n" + "\n".join(problems)

    gaps = _gap_text(found)
    if gaps:
        pytest.xfail("expected failures (KNOWN_GAPS): " + "; ".join(gaps))


def test_the_script_builds_the_search_box_and_the_footer_count():
    source = (STATIC_JS / WIDGET_JS).read_text()
    assert "pl-search" in source and "pl-count" in source
    assert 'document.createElement("input")' in source


def test_the_widget_template_carries_what_the_script_and_the_rule_need():
    markup = (TEMPLATES / "widgets" / "picklist.html").read_text()
    for needle in ("data-picklist", "data-noun", "data-search-label", "_picklist_node"):
        assert needle in markup


def test_the_detector_sees_a_plain_select_of_teams_and_a_fake_pick_list():
    class W:
        names = {"Zq Team 17"}
        pks = {"Team": {"11", "12", "13"}}
        league_texts = [re.compile(r"^(?:SO\s*[\u00b7\u2014\u2013-]\s*)?Zq League$")]

    plain = parse(
        '<select name="who"><option value="7">Zq Team 17</option><option value="8">x</option>'
        "</select>"
    )
    (chooser,) = plain.choosers
    assert not chooser.in_picklist and is_entity(chooser, W)
    by_pk = parse(
        '<select name="z"><option value="11">a</option><option value="12">b</option>'
        '<option value="13">c</option></select>'
    )
    assert is_entity(by_pk.choosers[0], W)
    league = parse('<select name="l"><option>SO · Zq League</option></select>')
    stage = parse('<select name="s"><option>Stage 0 (Zq League)</option></select>')
    assert is_entity(league.choosers[0], W) and not is_entity(stage.choosers[0], W)
    ratings = parse(
        '<select name="r">'
        + "".join(f'<option value="{i}">x</option>' for i in (1, 2, 3))
        + "</select>"
    )
    assert not is_entity(ratings.choosers[0], W)
    other = parse(
        '<select name="size"><option value="a">S</option><option value="b">M</option></select>'
    )
    assert not is_entity(other.choosers[0], W)
    fake = parse('<div data-picklist><select name="t"><option>x</option></select></div>')
    assert pick_list_problems(fake)
    real = parse(
        '<script src="/static/js/picklist.js"></script>'
        '<div data-picklist data-noun="x" data-search-label="s"><div data-pl-row>'
        '<input type="checkbox" name="t" value="1"></div></div>'
    )
    assert not pick_list_problems(real)
    search = parse('<input type="search" name="q"><div data-picklist><input type="search"></div>')
    assert [c.in_picklist for c in search.choosers] == [False, True]
    boxes = parse("".join(f'<input type="checkbox" name="t" value="{i}">' for i in range(3)))
    assert boxes.choosers[0].kind == "group"
