"""P-X2: the two shared reminder row partials render with their hooks."""

from django.template.loader import render_to_string

from core.notifications import reminders


def test_before_rows_render_values_units_and_the_template():
    html = render_to_string(
        "notifications/_reminder_rows.html",
        {
            "name": "offsets_match",
            "rows": reminders.rows([15, 60]),
            "units": ["minutes", "hours"],
            "label": "Matches",
        },
    )
    assert html.count("<li ") == 2 + 1  # two rows and the template
    assert 'name="offsets_match__value"' in html and 'name="offsets_match__unit"' in html
    assert "data-reminder-add" in html


def test_at_rows_render_one_field_per_time_under_the_given_name():
    html = render_to_string(
        "notifications/_reminder_at_rows.html",
        {"name": "at_x", "times": ["2026-11-07T07:30", "2026-11-07T08:00"], "label": "Briefing"},
    )
    assert (
        html.count('<input type="datetime-local"') == 2
        and html.count('name="at_x" value=') == 2
        and 'value="2026-11-07T07:30"' in html
    )
    assert "data-once-list" in html and 'data-once-add data-name="at_x"' in html
    assert "data-once-remove" in html


def test_at_rows_with_no_times_still_offer_add():
    html = render_to_string(
        "notifications/_reminder_at_rows.html", {"name": "at_x", "times": [], "label": "B"}
    )
    assert "data-once-add" in html and 'type="datetime-local"' not in html
