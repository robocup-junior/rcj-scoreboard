"""The one confirmation and warning dialog (rcj.dialog): order, colours, keys, per-kind muting, the hook."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.mail.models import MailTemplate
from core.team_events import categories as cats
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.ledger("FE-05", "CA-17", "CA-09", "DW7-L22")

OPEN = """(opts) => { window.__answer = 'pending'; rcj.dialog.ask(opts).then((r) => { window.__answer = r; }); }"""


@pytest.fixture
def where(host_page, smoke):
    host_page.goto(f"/t/{smoke.tournament.slug}/leagues/SMK/")
    host_page.wait_for_function("window.rcj && rcj.dialog")
    return host_page


def answer(page):
    return page.evaluate("window.__answer")


def buttons(page):
    return [
        b.inner_text()
        for b in page.locator(".rcj-dialog .rcj-dialog-actions button").all()
        if b.is_visible()
    ]


def stage_01_03_cancel_then_action_blue_and_cancel_changes_nothing(page, screenshot):
    page.evaluate(
        OPEN, {"title": "Place the match?", "body": "It moves to T3.", "action": "Place it"}
    )
    expect(page.locator(".rcj-dialog")).to_be_visible()
    assert buttons(page) == ["Cancel", "Place it"]
    action = page.locator('.rcj-dialog [data-rcj="action"]')
    expect(action).to_have_class("btn btn-primary")
    screenshot("CK-DIALOG-03", page.locator(".rcj-dialog"))
    page.locator('.rcj-dialog [data-rcj="cancel"]').click()
    expect(page.locator(".rcj-dialog")).to_have_count(0)
    assert answer(page)["ok"] is False


def stage_04_10_danger_is_red_and_enter_does_not_run_it(page, screenshot):
    page.evaluate(
        OPEN,
        {
            "title": "Delete the draft?",
            "body": "It is gone.",
            "action": "Delete the draft",
            "danger": True,
        },
    )
    expect(page.locator('.rcj-dialog [data-rcj="action"]')).to_have_class("btn btn-danger")
    assert buttons(page) == ["Cancel", "Delete the draft"]
    screenshot("CK-DIALOG-04", page.locator(".rcj-dialog"))
    # Focus starts on Cancel. With focus elsewhere, Enter does nothing at all.
    expect(page.locator('.rcj-dialog [data-rcj="cancel"]')).to_be_focused()
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Enter")
    expect(page.locator(".rcj-dialog")).to_be_visible()
    assert answer(page) == "pending"
    # A focused red action still requires a click.
    page.locator('.rcj-dialog [data-rcj="action"]').focus()
    page.keyboard.press("Enter")
    expect(page.locator(".rcj-dialog")).to_be_visible()
    assert answer(page) == "pending"
    # Enter on the focused Cancel just closes.
    page.locator('.rcj-dialog [data-rcj="cancel"]').focus()
    page.keyboard.press("Enter")
    expect(page.locator(".rcj-dialog")).to_have_count(0)
    assert answer(page)["ok"] is False


def stage_08_09_escape_cancels_and_enter_runs_a_normal_action(page):
    page.evaluate(OPEN, {"title": "Replace?", "body": "x", "action": "Replace"})
    page.keyboard.press("Escape")
    expect(page.locator(".rcj-dialog")).to_have_count(0)
    assert answer(page)["ok"] is False
    page.evaluate(OPEN, {"title": "Replace?", "body": "x", "action": "Replace"})
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Enter")
    expect(page.locator(".rcj-dialog")).to_have_count(0)
    assert answer(page)["ok"] is True


def stage_06_07_the_page_still_scrolls_and_there_is_one_dialog_at_a_time(page):
    page.evaluate(OPEN, {"title": "One", "body": "x", "action": "Go"})
    page.evaluate("document.body.style.minHeight = '3000px'")
    page.mouse.move(300, 400)
    page.mouse.wheel(0, 500)
    page.wait_for_function("window.scrollY > 100")
    expect(
        page.locator(".rcj-dialog")
    ).to_be_visible()  # fixed near the top: still there, page moved
    page.evaluate(OPEN, {"title": "Two", "body": "y", "action": "Go"})
    expect(page.locator(".rcj-dialog")).to_have_count(1)
    expect(page.locator(".rcj-dialog-title")).to_have_text("Two")
    page.keyboard.press("Escape")
    expect(page.locator(".rcj-dialog")).to_have_count(0)


def stage_17_20_warnings_have_dots_ticks_per_amber_kind_and_never_on_red(page, screenshot):
    warnings = [
        {"kind": "lunch", "level": "amber", "text": "Placed in the lunch break."},
        {"kind": "short", "level": "amber", "text": "Short transition."},
        {"kind": "two-fields", "level": "red", "text": "Team on two fields at once."},
    ]
    page.evaluate(
        "(w) => { window.__answer = 'pending'; rcj.dialog.warn({warnings: w, action: 'Schedule it anyway'}).then((r) => { window.__answer = r; }); }",
        warnings,
    )
    dialog = page.locator(".rcj-dialog")
    expect(dialog).to_contain_text("3 warnings (red: cannot both happen; amber: check it)")
    expect(dialog.locator(".rcj-warning-red")).to_have_count(1)
    expect(dialog.locator(".rcj-warning-amber")).to_have_count(2)
    # one tick per amber kind, on that kind's own line; the red line has none
    expect(dialog.locator(".rcj-mute")).to_have_count(2)
    expect(dialog.locator(".rcj-warning-red .rcj-mute")).to_have_count(0)
    expect(dialog.locator(".rcj-mute").first).to_have_text("Don't warn about this for 5 minutes")
    assert buttons(page) == ["Cancel", "Schedule it anyway"]
    screenshot("CK-DIALOG-17", dialog)
    # Tick only "lunch", confirm: only lunch is muted.
    dialog.locator(".rcj-warning-amber").first.locator("input").check()
    dialog.locator('[data-rcj="action"]').click()
    result = answer(page)
    assert result["ok"] is True and result["suppress"] == ["lunch"]
    assert page.evaluate(
        "[rcj.dialog.isSuppressed('lunch'), rcj.dialog.isSuppressed('short')]"
    ) == [True, False]
    # lunch alone is auto-confirmed; with the red kind or the unmuted kind it still asks
    assert page.evaluate("rcj.dialog.allSuppressed([{kind:'lunch',level:'amber'}])") is True
    assert (
        page.evaluate(
            "rcj.dialog.allSuppressed([{kind:'lunch',level:'amber'},{kind:'short',level:'amber'}])"
        )
        is False
    )
    assert (
        page.evaluate(
            "rcj.dialog.allSuppressed([{kind:'lunch',level:'amber'},{kind:'two-fields',level:'red'}])"
        )
        is False
    )
    assert (
        page.evaluate(
            "rcj.dialog.mute('two-fields'); rcj.dialog.allSuppressed([{kind:'two-fields',level:'red'}])"
        )
        is False
    )


def stage_19_a_muted_kind_confirms_at_once_in_a_command_and_asks_again_when_it_expires(page):
    result = page.evaluate(
        """async () => {
          const warnings = [{kind: 'lunch', level: 'amber', text: 'Lunch.'}];
          let posts = 0;
          const realFetch = window.fetch;
          window.fetch = async (url, init) => {
            posts++;
            const body = JSON.parse(init.body);
            if (!body.confirm) return new Response(JSON.stringify({needs_confirm: true, warnings, kinds: ['lunch']}), {status: 409});
            return new Response(JSON.stringify({ok: true, message: 'Moved.'}), {status: 200});
          };
          rcj.dialog.mute('lunch');
          const quiet = await rcj.command('/x/', {});
          const dialogsDuringQuiet = document.querySelectorAll('.rcj-dialog').length;
          rcj.dialog.mute('lunch', -1000);  // expired
          const asked = rcj.command('/x/', {});
          await new Promise((r) => setTimeout(r, 50));
          const dialogsWhenExpired = document.querySelectorAll('.rcj-dialog').length;
          document.querySelector('.rcj-dialog [data-rcj=cancel]').click();
          const cancelled = await asked;
          window.fetch = realFetch;
          return {quiet: quiet.kind, dialogsDuringQuiet, dialogsWhenExpired, cancelled: cancelled.kind, posts};
        }"""
    )
    assert result == {
        "quiet": "ok",
        "dialogsDuringQuiet": 0,
        "dialogsWhenExpired": 1,
        "cancelled": "cancelled",
        "posts": 3,
    }


def stage_21_22_stale_and_errors_open_the_info_dialog_not_a_toast(page):
    page.evaluate(
        "() => { rcj.dialog.info({title: 'Changed meanwhile', body: 'Poster (SE) was changed by Anna 2 minutes ago. Nothing was saved.', action: 'Reload'}); }"
    )
    assert buttons(page) == ["Reload"]
    page.locator('.rcj-dialog [data-rcj="action"]').click()
    page.evaluate("() => { rcj.toast('That table does not take the league.', {level: 'error'}); }")
    expect(page.locator(".rcj-dialog")).to_contain_text("That table does not take the league.")
    expect(page.locator(".toast-item")).to_have_count(0)
    page.locator('.rcj-dialog [data-rcj="action"]').click()
    # a success toast stays until the next click
    page.clock.install()
    page.evaluate("() => { rcj.toast('Saved.', {level: 'success'}); }")
    page.clock.fast_forward(4500)  # long past any timeout a toast could have
    expect(page.locator(".toast-item")).to_have_count(1)
    page.mouse.click(10, 300)
    expect(page.locator(".toast-item")).to_have_count(0)


def test_ck_dialog_01_03_04_10_08_09_06_07_17_20_19_21_22_the_shared_dialog_widget(
    where, screenshot
):
    """One page, one flow: each stage is a rule of the shared rcj.dialog; a failure names its stage."""
    page = where
    stage_01_03_cancel_then_action_blue_and_cancel_changes_nothing(page, screenshot)
    stage_04_10_danger_is_red_and_enter_does_not_run_it(page, screenshot)
    stage_08_09_escape_cancels_and_enter_runs_a_normal_action(page)
    stage_06_07_the_page_still_scrolls_and_there_is_one_dialog_at_a_time(page)
    stage_17_20_warnings_have_dots_ticks_per_amber_kind_and_never_on_red(page, screenshot)
    stage_19_a_muted_kind_confirms_at_once_in_a_command_and_asks_again_when_it_expires(page)
    stage_21_22_stale_and_errors_open_the_info_dialog_not_a_toast(page)  # last: it fakes the clock


def test_ck_dialog_23_25_data_confirm_forms_and_the_category_delete_ask_in_a_dialog(
    host_page, smoke, screenshot
):
    page = host_page
    dialog = page.locator(".rcj-dialog")
    # CK-23: a server form with data-confirm asks first.
    MailTemplate.objects.create(
        tournament=smoke.tournament, name="Old text", subject="s", html_body="<p>x</p>"
    )
    page.goto(reverse("tournament:mail_template_list", kwargs={"slug": smoke.tournament.slug}))
    page.wait_for_function("window.rcj && rcj.dialog")
    delete = (
        page.get_by_role("row").filter(has_text="Old text").get_by_role("button", name="Delete")
    )
    delete.click()
    expect(dialog).to_contain_text("Delete the template Old text? This cannot be undone.")
    expect(dialog.locator('[data-rcj="action"]')).to_have_text("Delete the template")
    expect(dialog.locator('[data-rcj="action"]')).to_have_class("btn btn-danger")
    dialog.locator('[data-rcj="cancel"]').click()
    assert MailTemplate.objects.filter(tournament=smoke.tournament, name="Old text").exists()
    delete.click()
    dialog.locator('[data-rcj="action"]').click()
    page.wait_for_load_state()
    assert not MailTemplate.objects.filter(tournament=smoke.tournament, name="Old text").exists()

    # CK-25: deleting a category is a red dialog on the same page.
    cats.ensure(smoke.tournament)
    cat = cats.add_category(smoke.tournament, "Photo call")
    page.goto(reverse("tournament:event_categories", kwargs={"slug": smoke.tournament.slug}))
    page.wait_for_function("window.rcj && rcj.dialog")
    row = page.locator(f"#category-{cat.key}")
    row.get_by_role("link", name="Delete").click()
    expect(dialog).to_contain_text("Delete the category Photo call")
    expect(dialog).to_contain_text("No calendar item is in this category.")
    expect(dialog.locator('[data-rcj="action"]')).to_have_class("btn btn-danger")
    expect(dialog.locator('[data-rcj="action"]')).to_have_text("Delete")
    assert "/delete/" not in page.url  # no separate confirmation page
    screenshot("CK-DIALOG-25", dialog)
    dialog.locator('[data-rcj="cancel"]').click()
    assert smoke.tournament.event_categories.filter(pk=cat.pk).exists()
    row.get_by_role("link", name="Delete").click()
    dialog.locator('[data-rcj="action"]').click()
    expect(row).to_have_count(0)
    assert not smoke.tournament.event_categories.filter(pk=cat.pk).exists()


# clause: DW7-L22.5
def test_publishing_uses_shared_dialog_and_posts_the_answer(host_page, smoke):
    """Both pages ask with the shared dialog; each answer and each count (1 or 2) is run once.
    The cases are chosen so every page meets both answers and both counts."""
    kwargs = {"slug": smoke.tournament.slug, "abbrev": smoke.league.abbrev, "pk": smoke.stage.pk}
    for page_name, publish, count in [
        ("stage_progress", True, 1),
        ("stage_progress", False, 2),
        ("stage_publish", True, 2),
        ("stage_publish", False, 1),
    ]:
        pending = [
            MatchFactory(stage=smoke.stage, visibility="internal", publish_prompt_pending=True)
            for _ in range(count)
        ]
        host_page.goto(reverse(f"soccer:{page_name}", kwargs=kwargs))
        dialog = host_page.locator(".rcj-dialog")
        expect(dialog).to_be_visible()
        assert host_page.evaluate(
            "rcj.dialog.current.node === document.querySelector('.rcj-dialog')"
        )
        assert dialog.evaluate("node => node.matches(':modal')")
        expect(host_page.locator("#publish-prompt")).to_be_hidden()  # the no-JavaScript question
        # Preserve the existing template's title, including for several pending matches.
        expect(dialog.locator('[data-rcj="title"]')).to_have_text("Publish this one too?")
        expect(dialog.locator('[data-rcj="body"]')).to_have_text(
            "Everything else in this round is published. "
            + ("Publish this one too?" if count == 1 else f"Publish these {count} too?")
        )
        expect(dialog.locator('[data-rcj="lines"] li')).to_have_count(count)
        for match in pending:
            expect(dialog).to_contain_text(f"{match.home_label} vs {match.away_label}")
        host_page.keyboard.press("Escape")
        expect(dialog).to_be_visible()
        # Tab stays inside the blocking shared dialog; neither key answers the question.
        host_page.keyboard.press("Tab")
        assert dialog.evaluate("node => node.contains(document.activeElement)")
        for match in pending:
            match.refresh_from_db()
            assert match.publish_prompt_pending and not match.is_published
        with host_page.expect_navigation():
            dialog.get_by_role(
                "button", name="Yes, publish" if publish else "No, keep internal"
            ).click()
        expect(host_page.locator(".rcj-dialog")).to_have_count(0)
        for match in pending:
            match.refresh_from_db()
            assert match.is_published is publish, (page_name, publish, count)
            assert not match.publish_prompt_pending
