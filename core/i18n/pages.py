"""What is translated so far. Pages outside this list are shown in English.

To translate more pages: mark their texts, add them here, run
``manage.py translations update`` and fill in the new entries in ``locale/``.
"""

# Views that open in the browser's language until the visitor picks one, and the requests their
# scripts send.
FOLLOW_BROWSER = frozenset(
    {
        "core:home",
        "core:notify_confirm",
        "core:notify_follow",
        "core:notify_manage",
        "portal:answer",
        "portal:answer_file",
        "portal:answer_file_remove",
        "portal:autosave_setting",
        "portal:cabinet_file",
        "portal:calendar",
        "portal:calendar_data",
        "portal:document",
        "portal:document_upload_image",
        "portal:documents",
        "portal:files",
        "portal:home",
        "portal:share",
        "portal:submit",
        "tournament:contact",
        "tournament:dashboard",
        "tournament:team_follow",
        "tournament:team_schedule",
        "tournament:volunteer_ask",
    }
)
# All views whose pages follow the chosen language.
VIEWS = FOLLOW_BROWSER | frozenset(
    {
        "accounts:login",
        "accounts:login_sent",
        "accounts:verify",
        "core:join",
        "core:join_code",
        "tournament:my_notifications",
        "tournament:volunteer_form",
        "tournament:volunteer_retract",
        "tournament:volunteer_checklist",
        "tournament:volunteer_accommodation",
        "tournament:volunteer_data",
    }
)

# The coverage test looks for unmarked texts in these templates and in everything they extend
# or include.
TEMPLATES = (
    "403.html",
    "403_csrf.html",
    "404.html",
    "_team_card.html",
    "_tournament_card.html",
    "accounts/login.html",
    "accounts/login_invalid.html",
    "accounts/login_sent.html",
    "accounts/_account_row.html",
    "home.html",
    "join/enter_code.html",
    "join/form.html",
    "join/invalid.html",
    "join/requested.html",
    "join/slot_manager.html",
    "people/volunteer_accommodation.html",
    "people/volunteer_checklist.html",
    "people/volunteer_data.html",
    "people/volunteer_form.html",
    "people/volunteer_retract.html",
    "calendar/_export.html",
    "calendar/_readonly.html",
    "calendar/_readonly_list.html",
    "enquiries/ask.html",
    "enquiries/contact.html",
    "notifications/confirm.html",
    "notifications/follow_manage.html",
    "notifications/manage.html",
    "portal/document.html",
    "portal/documents.html",
    "portal/files.html",
    "portal/overview.html",
    "portal/_upload_file.html",
    "portal/_view_as_banner.html",
    "team/schedule.html",
    "team/_schedule.html",
    "team/_appointment.html",
    "tournament/archived.html",
    "_replace_confirm.html",
    "ical/_personal_link.html",
    "notifications/email/message.html",
    "notifications/email/message.txt",
    # Python renders these two, so no include leads to them.
    "widgets/picklist.html",
    "widgets/ranked_picker.html",
)
# Reached from TEMPLATES, but not marked throughout yet: the sidebar's organizer part, and the parts
# of the dashboard for people with a staff role, who get that page in English.
TEMPLATES_LATER = frozenset(
    {
        "_sidebar.html",
        "tournament/_dashboard_approvals.html",
        "tournament/_dashboard_staff.html",
        "tournament/_dashboard_todo.html",
    }
)

# Python files, or parts of them ("path.py::Name"), whose texts reach these pages. A line that
# ends in "# not translated" is skipped.
PYTHON = (
    "core/affiliation.py::ORGANIZATIONS_HELP,OrganizationsField,validate_organizations,"
    "validate_regions,add_regions_fields,clean_regions_fields",
    "core/calendar/hours.py",
    "core/calendar/page.py::day_list,list_days",
    "core/calendar/public.py",
    "core/calendar/ready_displays.py",
    "core/enquiries/forms.py::_league_needs_sport,ContactForm,AskForm",
    "core/enquiries/models.py::Enquiry.Status",
    "core/enquiries/public_views.py",
    "core/enquiries/service.py::_footer",
    "core/forms/accommodation.py::VolunteerAccommodationForm",
    "core/forms/availability.py",
    "core/forms/consent.py",
    "core/forms/dietary.py",
    "core/forms/join.py",
    "core/forms/qualification_fields.py",
    "core/forms/referee.py::ConflictTeamsField",
    "core/forms/referee_card.py",
    "core/forms/retract.py::RetractRequestForm",
    "core/forms/spoken.py",
    "core/ical/blocks.py",
    "core/ical/links.py::apply_action",
    "core/ical/team_events.py",
    "core/ical/views.py::_scope_label,build_body,MyMatchesCalendarView",
    "core/mail/texts.py::VOLUNTEER_DEFAULTS",
    "core/mail/volunteer_texts.py::_role_names",
    "core/models/field.py::Field.Group",
    "core/notifications/archive_prompt.py::_texts",
    "core/notifications/items.py::display_opponent,_side_name,soccer_team_items,"
    "soccer_referee_items,rescue_run_item",
    "core/notifications/optin.py::welcome_payload,_welcome_title",
    "core/notifications/views.py::MyNotificationsView,NotifyManageView,FOLLOW_NEUTRAL,"
    "TeamFollowView,NotifyConfirmView,NotifyFollowManageView",
    "core/notifications/wording.py",
    "core/people/accommodation.py::_span,_and,nights_count",
    "core/people/applications.py::record_application",
    "core/people/approvers.py::waiting_summary,_span",
    "core/people/checklist.py",
    "core/people/consent.py::BUILT_IN_NOTICE,RETAIN_LABEL,OTHER_EVENTS_LABEL,BOXES_HELP",
    "core/people/models.py::EnglishLevel,Person.Gender,Person.Diet",
    "core/people/retract.py::LOCKED_LINE,retraction_refusal",
    "core/publish/state.py::STATE_LABELS",
    "core/teams/schedule.py",
    "core/templatetags/ui.py::publish_words",
    "core/views/accommodation.py::STATE_PILLS,VolunteerAccommodationView,AccommodationFileView",
    "core/views/application_retract.py::VolunteerRetractView",
    "core/views/auth.py",
    "core/views/errors.py",
    "core/views/join.py::JoinCodeForm,JoinCodeEntryView,JoinView,warn_kept_days",
    "core/views/tournament.py::TournamentDashboardView.get_context_data,"
    "TournamentDashboardView._public_context,TournamentDashboardView._my_tasks",
    "core/views/volunteer_checklist.py",
    "core/views/volunteer_data.py",
    "core/views/volunteer_form.py",
    "core/web/widgets.py",
    "documents/deadlines.py::deadline_text,team_deadline_texts,AOE_HELP,deadline_html",
    "documents/forms.py::DocumentFileUploadForm,AnswerImageUploadForm",
    "documents/models/document.py::Document.Requirement",
    "documents/portal.py",
    "documents/portal_api.py",
    "documents/portal_views.py",
    "documents/review_digest.py::_texts",
    "documents/review_offers.py",
    "documents/submit.py",
    "rescue/calendar_feed.py::RescueFeed.ical",
    "soccer/calendar/ical.py",
    "soccer/fixtures/labels.py",
)

# The same for scripts, with "// not translated".
SCRIPTS = (
    "static/js/autosave.js",
    "static/js/calendar_app.js",
    "static/js/calendar_core.js",
    "static/js/calendar_export.js",
    "static/js/calendar_grid.js",
    "static/js/card_notice.js",
    "static/js/copy_link.js",
    "static/js/deadline_local.js",
    "static/js/form_checks.js",
    "static/js/local_time.js",
    "static/js/nav.js",
    "static/js/nights_picker.js",
    "static/js/picklist.js",
    "static/js/portal_form.js",
    "static/js/portal_submit.js",
    "static/js/portal_upload.js",
    "static/js/ranked_picker.js",
    "static/js/rcj.js",
    "static/js/rich_text_editor.js",
)
