"""Where the privacy answers show after the application (#692): the volunteer's own "Your data"
page, the staff's page of the person, and the privacy step of the checklist."""

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.forms.consent import ConsentForm
from core.people.consent import BUILT_IN_NOTICE, current_notice, record_answers, save_notice
from core.tests.archive_lock_helpers import set_archived
from core.tests.factories import make_applicant
from core.tests.volunteer_form_helpers import TICK, ticked
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db

NEW_WORDS = "We now also print your name on a badge."


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _data(client, tournament):
    return client.get(_url("volunteer_data", tournament))


def _save(client, tournament, **ticked):
    return client.post(_url("volunteer_data", tournament), ticked, follow=True)


def _privacy_step(client, tournament):
    rows = client.get(_url("volunteer_checklist", tournament)).context["rows"]
    return next((row for row in rows if row["step"].key == "privacy"), None)


def _confirmed(tournament, user, **fields):
    """An applicant who confirmed the notice ``tournament`` shows now."""
    person = make_applicant(tournament=tournament, user=user, **fields)
    record_answers(person, notice=current_notice(tournament))
    return person


class TestYourData:
    def test_an_earlier_applicant_was_not_asked_and_can_confirm_the_notice(
        self, client, volunteer, public_tournament
    ):
        person = make_applicant(tournament=public_tournament, user=volunteer)
        page = _data(client, public_tournament)
        assert not page.context["consent"]["asked"]
        assert 'data-consent="not-asked"' in page.content.decode()

        _save(client, public_tournament, **TICK)
        person.refresh_from_db()
        assert person.privacy_notice.body == BUILT_IN_NOTICE
        page = _data(client, public_tournament)
        assert page.context["form"].notice_confirmed_at == person.privacy_notice_at
        assert "data-notice-confirmed" in page.content.decode()

    def test_a_changed_notice_is_offered_and_confirming_it_is_recorded(
        self, client, volunteer, public_tournament
    ):
        save_notice(public_tournament, "Original <terms>", by=None)
        person = _confirmed(public_tournament, volunteer)
        first = person.privacy_notice
        save_notice(public_tournament, NEW_WORDS, by=None)

        page = _data(client, public_tournament)
        html = page.content.decode()
        assert NEW_WORDS in html
        assert "Original &lt;terms&gt;" in html
        assert f"#{first.pk}" in html
        assert "data-notice-changed" in html
        assert page.context["consent"]["newer"]

        _save(client, public_tournament)  # saving without the tick confirms nothing
        person.refresh_from_db()
        assert person.privacy_notice == first

        _save(client, public_tournament, **ticked(NEW_WORDS))
        person.refresh_from_db()
        assert person.privacy_notice.body == NEW_WORDS
        page = _data(client, public_tournament)
        assert not page.context["consent"]["newer"]
        assert "data-notice-changed" not in page.content.decode()

    def test_a_notice_changed_while_the_page_was_open_comes_back_with_nothing_saved(
        self, client, volunteer, public_tournament
    ):
        since = timezone.now() - datetime.timedelta(days=3)
        person = make_applicant(tournament=public_tournament, user=volunteer, retain_data_at=since)
        shown = re.compile(r'name="shown_notice" value="(\w+)"')
        old = shown.search(_data(client, public_tournament).content.decode()).group(1)
        save_notice(public_tournament, NEW_WORDS, by=None)

        page = _save(client, public_tournament, privacy_notice="on", shown_notice=old)
        html = page.content.decode()
        assert "The privacy notice changed while you had this page open" in html
        assert NEW_WORDS in html
        assert not page.context["form"]["retain_data"].value()  # withdrawn, as posted
        assert "Nothing changed." not in html
        person.refresh_from_db()
        assert (person.privacy_notice_id, person.retain_data_at) == (None, since)

        _save(client, public_tournament, privacy_notice="on", shown_notice=shown.search(html)[1])
        person.refresh_from_db()
        assert (person.privacy_notice.body, person.retain_data_at) == (NEW_WORDS, None)

    def test_withdrawing_a_box_empties_it_and_leaves_the_other(
        self, client, volunteer, public_tournament
    ):
        since = timezone.now() - datetime.timedelta(days=3)
        person = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            retain_data_at=since,
            other_events_at=since,
        )
        _save(client, public_tournament, other_events="on")
        person.refresh_from_db()
        assert person.retain_data_at is None
        assert person.other_events_at == since

        before = timezone.now()
        _save(client, public_tournament, retain_data="on", other_events="on")
        person.refresh_from_db()
        assert person.retain_data_at >= before  # ticked again: since now
        assert person.other_events_at == since

    def test_disabled_boxes_are_not_answers(self, client, volunteer, public_tournament):
        person = make_applicant(tournament=public_tournament, user=volunteer)
        set_archived(public_tournament, True)
        assert not _save(client, public_tournament).context["consent"]["asked"]
        set_archived(public_tournament, False)
        assert _save(client, public_tournament).context["consent"]["asked"]
        person.refresh_from_db()
        answered = person.answered_at
        _save(client, public_tournament)
        person.refresh_from_db()
        assert person.answered_at == answered

    def test_an_archived_tournament_takes_a_withdrawal_and_nothing_new(
        self, client, volunteer, public_tournament
    ):
        since = timezone.now() - datetime.timedelta(days=3)
        person = make_applicant(tournament=public_tournament, user=volunteer, retain_data_at=since)
        set_archived(public_tournament, True)

        form = _data(client, public_tournament).context["form"]
        assert "privacy_notice" not in form.fields
        assert form.fields["other_events"].disabled
        assert not form.fields["retain_data"].disabled

        answer = _save(
            client, public_tournament, privacy_notice="on", retain_data="on", other_events="on"
        )
        person.refresh_from_db()
        assert person.privacy_notice_id is None
        assert person.other_events_at is None
        assert person.retain_data_at == since
        assert [message.level_tag for message in answer.context["messages"]] == ["error"]

        _save(client, public_tournament)
        person.refresh_from_db()
        assert person.retain_data_at is None

    def test_a_prefixed_form_still_sees_a_new_box_on_an_archived_tournament(
        self, volunteer, public_tournament
    ):
        person = make_applicant(tournament=public_tournament, user=volunteer)
        set_archived(public_tournament, True)
        form = ConsentForm(
            {"your-other_events": "on"}, prefix="your", tournament=public_tournament, person=person
        )
        assert form.withdraw_only()


@pytest.mark.parametrize("archived", [False, True])
def test_a_rejected_applicant_of_a_private_tournament_can_withdraw_a_box(
    client, volunteer, tournament, archived
):
    person = make_applicant(
        tournament=tournament, user=volunteer, status="declined", retain_data_at=timezone.now()
    )
    set_archived(tournament, archived)
    assert _data(client, tournament).status_code == 200

    _save(client, tournament)
    person.refresh_from_db()
    assert person.retain_data_at is None


def test_the_staff_see_what_a_volunteer_answered(host_client, tournament):
    person = make_applicant(tournament=tournament)
    url = _url("person_edit", tournament, pk=person.pk)
    assert 'data-consent="not-asked"' in host_client.get(url).content.decode()

    record_answers(person, notice=current_notice(tournament), retain=True)
    page = host_client.get(url)
    record = page.context["consent"]
    assert record["asked"]
    assert record["notice"].body == BUILT_IN_NOTICE
    assert [bool(since) for _label, since in record["boxes"]] == [True, False]
    html = page.content.decode()
    assert "yes, since" in html
    assert "newer text not confirmed" not in html

    save_notice(tournament, NEW_WORDS, by=None)
    assert "newer text not confirmed" in host_client.get(url).content.decode()


def test_the_privacy_step_follows_the_confirmation(client, volunteer, public_tournament):
    assert _privacy_step(client, public_tournament)["action"][0] == "tournament:volunteer_form"

    public_tournament.timezone = "Asia/Tokyo"
    public_tournament.save(update_fields=["timezone"])
    person = _confirmed(public_tournament, volunteer)
    person.privacy_notice_at = datetime.datetime(2026, 12, 16, 19, 30, tzinfo=datetime.UTC)
    person.save(update_fields=["privacy_notice_at"])
    step = _privacy_step(client, public_tournament)
    assert step["state"] == "done"
    assert "17 Dec 2026" in step["detail"]

    save_notice(public_tournament, NEW_WORDS, by=None)
    step = _privacy_step(client, public_tournament)
    assert (step["state"], step["action"][0]) == ("todo", "tournament:volunteer_data")
    assert "changed" in step["detail"]
    assert "17 Dec 2026" in step["detail"]

    _save(client, public_tournament, **ticked(NEW_WORDS))
    assert _privacy_step(client, public_tournament)["state"] == "done"


def test_a_tournament_without_a_notice_has_no_privacy_step(client, volunteer, public_tournament):
    save_notice(None, "", by=None)  # the site's notice is blank: nothing is shown or confirmed
    make_applicant(tournament=public_tournament, user=volunteer)
    assert _privacy_step(client, public_tournament) is None
