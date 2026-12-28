"""What is translated so far. Pages outside this list are shown in English.

To translate more pages: mark their texts, add them here, run
``manage.py translations update`` and fill in the new entries in ``locale/``.
"""

# View names whose pages follow the chosen language.
VIEWS = frozenset(
    {
        "accounts:login",
        "accounts:login_sent",
        "accounts:verify",
        "core:apply_confirm",
        "core:apply_sent",
        "core:volunteer_list",
        "core:contact",
        "core:join_code",
        "core:profile",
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
    "accounts/apply_confirm.html",
    "accounts/apply_invalid.html",
    "accounts/apply_sent.html",
    "accounts/login.html",
    "accounts/login_invalid.html",
    "accounts/login_sent.html",
    "accounts/_account_row.html",
    "join/form.html",
    "join/invalid.html",
    "join/requested.html",
    "join/slot_manager.html",
    "people/profile.html",
    "people/volunteer_form.html",
    "people/volunteer_list.html",
    "enquiries/contact.html",
    "notifications/email/message.html",
    "notifications/email/message.txt",
    # Python renders these two, so no include leads to them.
    "widgets/picklist.html",
    "widgets/ranked_picker.html",
)
# Reached from TEMPLATES, but not marked throughout yet: the sidebar's organizer part.
TEMPLATES_LATER = frozenset({"_sidebar.html"})

# Python files, or parts of them ("path.py::Name"), whose texts reach these pages. A line that
# ends in "# not translated" is skipped.
PYTHON = (
    "core/affiliation.py::ORGANIZATIONS_HELP,OrganizationsField,validate_organizations,"
    "validate_regions,add_regions_fields,clean_regions_fields",
    "core/calendar/hours.py",
    "core/enquiries/forms.py::ContactForm",
    "core/enquiries/public_views.py",
    "core/enquiries/questions.py",
    "core/enquiries/service.py::_footer",
    "core/enquiries/site.py::_footer",
    "core/forms/accommodation.py::VolunteerAccommodationForm",
    "core/forms/datetime.py::localize_datetime_fields",
    "core/forms/availability.py",
    "core/forms/consent.py",
    "core/forms/dietary.py",
    "core/forms/form_texts.py",
    "core/forms/join.py",
    "core/forms/past_tournaments.py",
    "core/forms/profile.py",
    "core/forms/qualification_fields.py",
    "core/forms/referee.py::ConflictTeamsField",
    "core/forms/referee_card.py",
    "core/forms/retract.py::RetractRequestForm",
    "core/forms/spoken.py",
    "core/forms/travel.py",
    "core/ical/blocks.py",
    "core/ical/team_events.py",
    "core/ical/views.py::_scope_label,build_body",
    "core/mail/texts.py::VOLUNTEER_DEFAULTS",
    "core/mail/volunteer_texts.py::_role_names",
    "core/notifications/archive_prompt.py::_texts",
    "core/notifications/items.py::display_opponent,_side_name,soccer_team_items,"
    "soccer_referee_items,rescue_run_item",
    "core/notifications/optin.py::welcome_payload,_welcome_title",
    "core/notifications/wording.py",
    "core/people/accommodation.py::_span,_and,nights_count",
    "core/people/approvers.py::waiting_summary,_span",
    "core/people/applications.py::record_application",
    "core/people/checklist.py",
    "core/people/consent.py::BUILT_IN_NOTICE,RETAIN_LABEL,OTHER_EVENTS_LABEL,BOXES_HELP",
    "core/people/models.py::EnglishLevel,Person.Gender,Person.Diet",
    "core/people/retract.py::LOCKED_LINE,retraction_refusal",
    "core/views/accommodation.py::STATE_PILLS,AccommodationFileView",
    "core/views/application_retract.py::VolunteerRetractView",
    "core/views/apply_confirm.py",
    "core/views/auth.py",
    "core/views/join.py::JoinCodeForm,JoinView,warn_kept_days",
    "core/views/profile.py",
    "core/views/volunteer_data.py",
    "core/views/volunteer_form.py",
    "core/views/volunteer_page.py",
    "core/views/volunteer_sections.py",
    "core/web/current_things.py",
    "core/web/widgets.py",
    "documents/deadlines.py::deadline_text,team_deadline_texts",
    "documents/review_digest.py::_texts",
    "documents/review_offers.py",
    "rescue/calendar_feed.py::RescueFeed.ical",
    "soccer/calendar/ical.py",
    "soccer/fixtures/labels.py",
)

# The same for scripts, with "// not translated".
SCRIPTS = (
    "static/js/card_notice.js",
    "static/js/copy_link.js",
    "static/js/deadline_local.js",
    "static/js/form_checks.js",
    "static/js/local_time.js",
    "static/js/nav.js",
    "static/js/nights_picker.js",
    "static/js/picklist.js",
    "static/js/ranked_picker.js",
    "static/js/rcj.js",
)
