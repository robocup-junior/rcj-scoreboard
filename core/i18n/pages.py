"""Every page is in the reader's language. Here is what stays in English.

A new page needs nothing here: mark its texts, run ``manage.py translations update`` and fill in
the new entries in ``locale/``. The check finds texts nobody marked.
"""

# Addresses that answer with a file, a feed or data for other programs, not with a page. Column
# names and printed sheets are the same for everyone.
ENGLISH_VIEWS = frozenset(
    {
        "android_assetlinks",
        "core:ical_feed",  # in the language of the link
        "core:shortlink_qr",
        "documents:types_export",
        "metrics",
        "rescue:map_tiles_pdf",
        "rescue:stage_map_export",
        "rescue:stage_maps_pdf",
        "rescue_tiles:library_pdf",
        "tournament:activity_csv",
        "tournament:badge_sample",
        "tournament:export",
        "tournament:league_standings_pdf",
        "tournament:overall_standings_pdf",
        "tournament:people_badges_pdf",
        "tournament:people_import_template",
        "tournament:referee_import_template",
        "tournament:registration_export",
        "tournament:saved_screen",  # until #902
        "tournament:stage_standings_pdf",
        "tournament:team_badges_pdf",
        "tournament:team_import_template",
        "tournament:venue_screen",  # until #902
    }
)
ENGLISH_NAMESPACES = frozenset({"admin", "soccer_api"})


def translated(match) -> bool:
    """Whether a page (its ``resolver_match``) is shown in the reader's language."""
    return match.view_name not in ENGLISH_VIEWS and not ENGLISH_NAMESPACES & set(match.namespaces)


# Files whose texts reach no page or are the same in every language, so the check for unmarked
# texts leaves them out. Single lines end in "# not translated" ("// not translated").
UNCHECKED = (
    # printed and exported
    "core/people/cvent_export.py",
    "core/setup/tournament_export.py",
    "rescue/maps/maps_pdf.py",
    "rescue/maps/targets_pdf.py",
    "rescue/views/ranking.py",
    "rescue/views/tournament_export.py",
    "soccer/results/tournament_export.py",
    "soccer/views/standings.py",
    "templates/tournament/export_readme.txt",
    "templates/tournament/export_standings.html",
    # stored names and vocabulary, the activity log
    "core/activity/audit.py",
    "core/activity/migration_audit.py",
    "core/activity/tags.py",
    "core/league_catalog.py",
    "core/people/names.py",
    "core/setup/setup_templates/__init__.py",
    "documents/graphs/bundled.py",
    "rescue/elements/seeds.py",
    # for programs and commands
    "core/i18n/",
    "core/models/__init__.py",
    "core/pdf_text.py",
    "core/richtext.py",
    "documents/models/__init__.py",
    "rescue/maps/elements.py",
    "rescue/maps/line_placement.py",
    "rescue/maps/maze_placement.py",
    "soccer/api/",
    "soccer/catigoal/replay.py",
    "soccer/catigoal/replay_input.py",
    "soccer/models/__init__.py",
    "static/js/jsqr.",
    "static/js/quill.",
    # the Django admin, and the page the server shows without the app
    "core/models/site.py",
    "templates/500.html",
    # HTML tags inside template strings, no text
    "templates/components/card.html",
    # until #902
    "core/calendar/screen.py",
    "core/calendar/screen_setting.py",
    "core/views/venue_screen.py",
    "templates/calendar/_door_slot.html",
    "templates/calendar/screen.html",
    "templates/screens/empty.html",
)
