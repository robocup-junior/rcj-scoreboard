"""Where the privacy answers show after the application (#692): the volunteer's own "Your data"
on their profile page, the staff's page of the person, and the privacy step of the checklist."""

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.forms.consent import ConsentForm
from core.people.consent import BUILT_IN_NOTICE, current_notice, record_answers, save_notice
from core.tests.archive_lock_helpers import set_archived
from core.tests.factories import make_applicant
from core.tests.volunteer_form_helpers import NEW_WORDS, TICK, confirmed, ticked
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _data(client, tournament):
    return client.get(_url("volunteer_data", tournament), follow=True)


def _section(page):
    """The one tournament among the profile page's "Your data" cards."""
    (section,) = page.context["sections"]
    return section


def _save(client, tournament, **ticked):
    return client.post(_url("volunteer_data", tournament), ticked, follow=True)


def _privacy_step(client, tournament):
    rows = client.get(_url("volunteer_form", tournament)).context["rows"]
    return next((row for row in rows if row["step"].key == "privacy"), None)


def _set(person, **fields):
    """Put the person's answers back to a state, through ``save`` so the log sees it."""
    person.refresh_from_db()
    for name, value in fields.items():
        setattr(person, name, value)
    person.save()


class TestYourData:
    def test_the_volunteers_data_page_follows_the_notice(
        self, client, volunteer, public_tournament
    ):
        person = make_applicant(tournament=public_tournament, user=volunteer)
        # An earlier applicant was not asked, and can confirm the notice.
        page = _data(client, public_tournament)
        assert not _section(page)["consent"]["asked"]
        assert 'data-consent="not-asked"' in page.content.decode()
        _save(client, public_tournament, **TICK)
        person.refresh_from_db()
        assert person.privacy_notice.body == BUILT_IN_NOTICE
        page = _data(client, public_tournament)
        assert _section(page)["form"].notice_confirmed_at == person.privacy_notice_at
        assert "data-notice-confirmed" in page.content.decode()

        # A changed notice is offered, and confirming it is recorded.
        save_notice(public_tournament, "Original <terms>", by=None)
        _save(client, public_tournament, **ticked("Original <terms>"))
        person.refresh_from_db()
        first = person.privacy_notice
        save_notice(public_tournament, NEW_WORDS, by=None)
        page = _data(client, public_tournament)
        html = page.content.decode()
        assert NEW_WORDS in html
        assert "Original &lt;terms&gt;" in html
        assert f"#{first.pk}" in html
        assert "data-notice-changed" in html
        assert _section(page)["consent"]["newer"]
        _save(client, public_tournament)  # saving without the tick confirms nothing
        person.refresh_from_db()
        assert person.privacy_notice == first
        _save(client, public_tournament, **ticked(NEW_WORDS))
        person.refresh_from_db()
        assert person.privacy_notice.body == NEW_WORDS
        page = _data(client, public_tournament)
        assert not _section(page)["consent"]["newer"]
        assert "data-notice-changed" not in page.content.decode()

        # A notice changed while the page was open comes back with nothing saved.
        since = timezone.now() - datetime.timedelta(days=3)
        _set(person, retain_data_at=since, privacy_notice=None)
        shown = re.compile(r'name="shown_notice" value="(\w+)"')
        old = shown.search(_data(client, public_tournament).content.decode()).group(1)
        save_notice(public_tournament, "Changed again", by=None)
        page = _save(client, public_tournament, privacy_notice="on", shown_notice=old)
        html = page.content.decode()
        assert "The privacy notice changed while you had this page open" in html
        assert "Changed again" in html
        assert not _section(page)["form"]["retain_data"].value()  # withdrawn, as posted
        assert "Nothing changed." not in html
        person.refresh_from_db()
        assert (person.privacy_notice_id, person.retain_data_at) == (None, since)
        _save(client, public_tournament, privacy_notice="on", shown_notice=shown.search(html)[1])
        person.refresh_from_db()
        assert (person.privacy_notice.body, person.retain_data_at) == ("Changed again", None)

        # Disabled boxes are not answers.
        _set(
            person,
            answered_at=None,
            privacy_notice=None,
            privacy_notice_at=None,
            retain_data_at=None,
            other_events_at=None,
        )
        set_archived(public_tournament, True)
        assert not _section(_save(client, public_tournament))["consent"]["asked"]
        set_archived(public_tournament, False)
        assert _section(_save(client, public_tournament))["consent"]["asked"]
        person.refresh_from_db()
        answered = person.answered_at
        _save(client, public_tournament)
        person.refresh_from_db()
        assert person.answered_at == answered

        # An archived tournament takes a withdrawal and nothing new.
        _set(person, retain_data_at=since, privacy_notice=None, other_events_at=None)
        set_archived(public_tournament, True)
        form = _section(_data(client, public_tournament))["form"]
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
        public_tournament.refresh_from_db()
        assert public_tournament.archived_without_deletion, "their data can be deleted again"

    def test_a_prefixed_form_still_sees_a_new_box_on_an_archived_tournament(
        self, volunteer, public_tournament
    ):
        person = make_applicant(tournament=public_tournament, user=volunteer)
        set_archived(public_tournament, True)
        form = ConsentForm(
            {"your-other_events": "on"}, prefix="your", tournament=public_tournament, person=person
        )
        assert form.withdraw_only()


@pytest.mark.sweep
def test_a_rejected_applicant_of_a_private_tournament_can_withdraw_a_box(
    client, volunteer, tournament
):
    person = make_applicant(tournament=tournament, user=volunteer, status="declined")
    # Both pages link only what the person may open: the way to ask stays, the dashboard, the
    # checklist and the contact form (404 for them) go.
    closed = [_url(name, tournament) for name in ("dashboard", "volunteer_checklist", "contact")]
    for archived in (False, True):
        _set(person, retain_data_at=timezone.now())
        set_archived(tournament, archived)
        page = _data(client, tournament)
        assert page.status_code == 200
        if not archived:
            assert [client.get(link).status_code for link in closed] == [404, 404, 404]
            ask = client.get(_url("volunteer_ask", tournament), follow=True)
            assert ask.status_code == 200
            for html in (page.content.decode(), ask.content.decode()):
                assert not any(f'href="{link}"' in html for link in closed)
        _save(client, tournament)
        person.refresh_from_db()
        assert person.retain_data_at is None, archived


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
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
    assert not record["newer"]

    save_notice(tournament, NEW_WORDS, by=None)
    assert host_client.get(url).context["consent"]["newer"]


def test_the_privacy_step_follows_the_confirmation(client, volunteer, public_tournament):
    public_tournament.timezone = "Asia/Tokyo"
    public_tournament.save(update_fields=["timezone"])
    person = confirmed(public_tournament, volunteer)
    person.privacy_notice_at = datetime.datetime(2026, 12, 16, 19, 30, tzinfo=datetime.UTC)
    person.save(update_fields=["privacy_notice_at"])
    step = _privacy_step(client, public_tournament)
    assert step["state"] == "done"
    assert "17 Dec 2026" in step["detail"]

    save_notice(public_tournament, NEW_WORDS, by=None)
    step = _privacy_step(client, public_tournament)
    assert (step["state"], step["action"][0]) == ("todo", _url("volunteer_data", public_tournament))
    assert "changed" in step["detail"]
    assert "17 Dec 2026" in step["detail"]

    _save(client, public_tournament, **ticked(NEW_WORDS))
    assert _privacy_step(client, public_tournament)["state"] == "done"


@pytest.mark.sweep
def test_a_tournament_without_a_notice_has_no_privacy_step(client, volunteer, public_tournament):
    save_notice(None, "", by=None)  # the site's notice is blank: nothing is shown or confirmed
    make_applicant(tournament=public_tournament, user=volunteer)
    assert _privacy_step(client, public_tournament) is None
