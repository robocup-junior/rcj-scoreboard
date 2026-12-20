"""The privacy notice and the two opt-in boxes on the volunteer application (#692)."""

import datetime
import re

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.models import JoinLink, PrivacyNotice
from core.people.consent import BUILT_IN_NOTICE, current_notice, record_answers, save_notice
from core.people.drafts import draft_for
from core.people.models import Person
from core.people.service import referee_role
from core.tests.factories import RoleFactory, TournamentFactory, UserFactory, make_applicant
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db

REFUSED = "Confirm that you have read the privacy notice."
NEW_WORDS = "We now also print your name on a badge."


@pytest.fixture
def runner(public_tournament):
    return RoleFactory(tournament=public_tournament, name="Runner")


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Production PostgreSQL constraints")
def test_previous_release_deletes_without_knowing_the_privacy_notices(tournament):
    """Use the pre-consent collector. It knows neither the notices nor who saved them."""
    old = MigrationExecutor(connection).loader.project_state([("core", "0008_enquiries")]).apps
    staff = UserFactory()
    site = PrivacyNotice.objects.create(body="The site's notice.", created_by=staff)
    ours = PrivacyNotice.objects.create(tournament=tournament, body="Ours.", created_by=staff)
    make_applicant(tournament=tournament, privacy_notice=ours)

    old.get_model(staff._meta.label).objects.filter(pk=staff.pk).delete()
    site.refresh_from_db()
    ours.refresh_from_db()
    assert (site.created_by_id, ours.created_by_id) == (None, None)

    old.get_model("core", "Tournament").objects.filter(pk=tournament.pk).delete()
    assert not PrivacyNotice.objects.filter(pk=ours.pk).exists()
    assert PrivacyNotice.objects.filter(pk=site.pk).exists()


def _send(client, tournament, runner, **answers):
    data = {"first_name": "Grace", "last_name": "Hopper", **wishes(runner), **answers}
    return client.post(volunteer_url(tournament), data)


def _notice_url(tournament):
    return reverse("tournament:applications_notice", kwargs={"slug": tournament.slug})


def _form(client, tournament):
    return client.get(volunteer_url(tournament)).context["form"]


def _shown(page) -> str:
    """The token of the notice ``page`` showed, as the page posts it back."""
    return re.search(r'name="shown_notice" value="(\w+)"', page.content.decode()).group(1)


class TestApplying:
    def test_an_application_is_refused_until_the_notice_is_confirmed(
        self, client, volunteer, public_tournament, runner
    ):
        refused = _send(client, public_tournament, runner)
        assert refused.context["form"].errors == {"privacy_notice": [REFUSED]}
        assert not Person.objects.exists()

        _send(client, public_tournament, runner, **TICK)
        person = Person.objects.get(user=volunteer)
        assert person.privacy_notice.body == BUILT_IN_NOTICE
        assert person.privacy_notice_at is not None

    def test_a_tick_without_the_token_of_the_shown_words_is_refused(
        self, client, volunteer, public_tournament, runner
    ):
        refused = _send(client, public_tournament, runner, privacy_notice="on")
        assert "privacy_notice" in refused.context["form"].errors
        assert not Person.objects.exists()

    def test_a_tick_from_a_page_that_showed_other_words_is_refused(
        self, client, volunteer, public_tournament, runner
    ):
        shown = _shown(client.get(volunteer_url(public_tournament)))
        save_notice(public_tournament, NEW_WORDS, by=None)
        refused = _send(client, public_tournament, runner, privacy_notice="on", shown_notice=shown)
        assert "privacy_notice" in refused.context["form"].errors
        assert NEW_WORDS in refused.content.decode()
        assert not Person.objects.exists()

        _send(client, public_tournament, runner, privacy_notice="on", shown_notice=_shown(refused))
        assert Person.objects.get(user=volunteer).privacy_notice.body == NEW_WORDS

    def test_both_boxes_start_unticked_and_each_is_stored_with_its_time(
        self, client, volunteer, public_tournament, runner
    ):
        form = _form(client, public_tournament)
        assert not form["retain_data"].value()
        assert not form["other_events"].value()

        before = timezone.now()
        _send(client, public_tournament, runner, **TICK, retain_data="on")
        person = Person.objects.get(user=volunteer)
        assert person.retain_data_at >= before
        assert person.other_events_at is None

    def test_a_draft_keeps_the_boxes_but_not_the_confirmation(
        self, client, volunteer, public_tournament, runner
    ):
        _send(
            client,
            public_tournament,
            runner,
            save_draft="1",
            **TICK,
            other_events="on",
        )
        assert "privacy_notice" not in draft_for(public_tournament, volunteer).data
        form = _form(client, public_tournament)
        assert form["other_events"].value()
        assert not form["retain_data"].value()
        assert not form["privacy_notice"].value()

    @pytest.mark.parametrize("auto_approve", [True, False])
    def test_a_join_link_asks_for_the_same_confirmation(
        self, client, volunteer, tournament, auto_approve
    ):
        link = JoinLink.create_for(
            tournament, auto_approve=auto_approve, roles=[referee_role(tournament)]
        )
        url = reverse("core:join_code", args=[link.code])
        names = {"first_name": "Grace", "last_name": "Hopper"}

        refused = client.post(url, names)
        assert refused.context["form"].errors == {"privacy_notice": [REFUSED]}
        assert not Person.objects.exists()

        client.post(url, {**names, **TICK, "retain_data": "on"})
        person = Person.objects.get(user=volunteer)
        assert person.privacy_notice.body == BUILT_IN_NOTICE
        assert person.retain_data_at is not None
        assert person.other_events_at is None


class TestLater:
    """Someone who already has an application here sends the form again."""

    def test_an_earlier_applicant_who_has_not_confirmed_must_tick_to_send_again(
        self, client, volunteer, public_tournament, runner
    ):
        person = make_applicant(tournament=public_tournament, user=volunteer, status="approved")
        assert _form(client, public_tournament).fields["privacy_notice"].required

        refused = _send(client, public_tournament, runner)
        assert refused.context["form"].errors == {"privacy_notice": [REFUSED]}
        person.refresh_from_db()
        assert person.wishes_changed_at is None  # nothing was saved
        assert person.privacy_notice_id is None

        _send(client, public_tournament, runner, **TICK)
        person.refresh_from_db()
        assert person.wishes_changed_at is not None
        assert person.privacy_notice.body == BUILT_IN_NOTICE

    @pytest.mark.parametrize("page", ["volunteer_form", "join_link"])
    def test_someone_an_organizer_entered_must_tick_to_send_the_form(
        self, client, volunteer, public_tournament, runner, page
    ):
        """Found by e-mail, not by account: the tick is required all the same."""
        person = make_applicant(
            tournament=public_tournament,
            user=UserFactory(),
            email=volunteer.email,
            last_name="Entered",
            status="approved",
        )
        Person.objects.filter(pk=person.pk).update(user=None)
        if page == "join_link":
            link = JoinLink.create_for(
                public_tournament, auto_approve=False, roles=[referee_role(public_tournament)]
            )
            url, extra = reverse("core:join_code", args=[link.code]), {}
        else:
            url, extra = volunteer_url(public_tournament), wishes(runner)
        names = {"first_name": "Grace", "last_name": "Hopper", **extra}

        refused = client.post(url, names)
        assert refused.status_code == 200
        assert refused.context["form"].errors == {"privacy_notice": [REFUSED]}
        person.refresh_from_db()
        assert (person.user_id, person.last_name, person.privacy_notice_id) == (
            None,
            "Entered",
            None,
        )

        client.post(url, {**names, **TICK})
        person.refresh_from_db()
        assert person.user_id == volunteer.pk
        assert person.privacy_notice.body == BUILT_IN_NOTICE

    def test_sending_again_keeps_a_ticked_box_and_its_time_and_can_withdraw_it(
        self, client, volunteer, public_tournament, runner
    ):
        since = timezone.now() - datetime.timedelta(days=3)
        person = make_applicant(
            tournament=public_tournament,
            user=volunteer,
            status="approved",
            retain_data_at=since,
            other_events_at=since,
        )
        assert _form(client, public_tournament)["retain_data"].value()

        _send(client, public_tournament, runner, **TICK, retain_data="on")
        person.refresh_from_db()
        assert person.retain_data_at == since
        assert person.other_events_at is None

    def test_a_confirmed_notice_is_not_asked_again_until_its_text_changes(
        self, client, volunteer, public_tournament, runner
    ):
        person = make_applicant(tournament=public_tournament, user=volunteer, status="approved")
        _send(client, public_tournament, runner, **TICK)
        person.refresh_from_db()
        form = _form(client, public_tournament)
        assert "privacy_notice" not in form.fields
        assert form.notice_confirmed_at == person.privacy_notice_at

        save_notice(public_tournament, "We now also print your name on a badge.", by=None)
        form = _form(client, public_tournament)
        assert form.notice.body == "We now also print your name on a badge."
        assert form.fields["privacy_notice"].required

        # The words they confirmed are shown again: nothing to confirm.
        save_notice(public_tournament, "", by=None)
        assert "privacy_notice" not in _form(client, public_tournament).fields


class TestNoticeText:
    def test_the_tournaments_own_text_replaces_the_sites_and_a_blank_one_restores_it(
        self, client, host, volunteer, public_tournament
    ):
        client.force_login(host)
        client.post(_notice_url(public_tournament), {"body": "Line one\r\n<b>Line two</b>"})
        client.force_login(volunteer)
        html = client.get(volunteer_url(public_tournament)).content.decode()
        assert "Line one<br>&lt;b&gt;Line two&lt;/b&gt;" in html
        assert BUILT_IN_NOTICE[:40] not in html

        client.force_login(host)
        client.post(_notice_url(public_tournament), {"body": "  "})
        client.force_login(volunteer)
        assert _form(client, public_tournament).notice.body == BUILT_IN_NOTICE

    def test_the_sites_saved_text_replaces_the_built_in_one(
        self, client, volunteer, public_tournament
    ):
        save_notice(None, "The site's own words.", by=None)
        assert _form(client, public_tournament).notice.body == "The site's own words."

    def test_the_built_in_text_kept_after_an_admins_text_does_not_replace_it(self, tournament):
        # A volunteer's form shows the built-in text; an admin saves the site's text before
        # their confirmation is stored, so the kept built-in row gets the higher id.
        shown = current_notice(tournament)
        save_notice(None, "The site's own words.", by=None)
        person = make_applicant(tournament=tournament)
        record_answers(person, notice=shown)
        assert person.privacy_notice.body == BUILT_IN_NOTICE
        assert current_notice(tournament).body == "The site's own words."

    def test_saving_the_same_text_again_adds_no_version(self, host_client, public_tournament):
        for _ in range(2):
            host_client.post(_notice_url(public_tournament), {"body": "Our words."})
        assert PrivacyNotice.objects.filter(tournament=public_tournament).count() == 1

    def test_a_text_that_is_too_long_is_refused(self, host_client, public_tournament):
        host_client.post(_notice_url(public_tournament), {"body": "x" * 10001})
        assert not PrivacyNotice.objects.exists()

    def test_a_line_break_counts_once_as_the_browser_counts_it(
        self, host_client, public_tournament
    ):
        # 9,999 characters as stored; the browser sends each break as two.
        host_client.post(_notice_url(public_tournament), {"body": "x\r\n" * 5000})
        assert len(PrivacyNotice.objects.get(tournament=public_tournament).body) == 9999

    def test_the_admin_measures_and_compares_the_sites_text_as_it_is_stored(self, admin_client):
        url = reverse("admin:core_privacynotice_add")
        text = "x\r\n" * 5000  # 9,999 characters as stored
        assert admin_client.post(url, {"body": text}).status_code == 302
        assert len(PrivacyNotice.objects.get(tournament=None).body) == 9999

        again = admin_client.post(url, {"body": text})
        assert "This is the site&#x27;s notice already." in again.content.decode()
        assert PrivacyNotice.objects.filter(tournament=None).count() == 1

    def test_two_admins_saving_the_same_text_at_once_keep_one_row(self, admin_client, monkeypatch):
        from core.admin import _PrivacyNoticeAdminForm

        checked = _PrivacyNoticeAdminForm.clean_body

        def other_admin_saves_after_the_check(form):
            body = checked(form)
            save_notice(None, body, by=None)
            return body

        monkeypatch.setattr(
            _PrivacyNoticeAdminForm, "clean_body", other_admin_saves_after_the_check
        )
        url = reverse("admin:core_privacynotice_add")
        assert admin_client.post(url, {"body": "Both wrote this."}).status_code == 302
        assert PrivacyNotice.objects.get(tournament=None).body == "Both wrote this."

    def test_clearing_both_boxes_without_a_notice_supersedes_an_earlier_opt_in(
        self, client, volunteer, public_tournament, runner
    ):
        first = make_applicant(user=volunteer, tournament=TournamentFactory())
        record_answers(first, retain=True, other_events=True)
        save_notice(None, "", by=None)
        _send(client, public_tournament, runner)
        person = public_tournament.people.get(user=volunteer)
        assert person.privacy_notice_id is None
        assert person.answered_at is not None
        form = _form(client, TournamentFactory(is_public=True))
        assert not form["retain_data"].value()
        assert not form["other_events"].value()


def test_a_tournament_whose_notice_was_confirmed_can_be_deleted(tournament):
    save_notice(tournament, "Our words.", by=None)
    record_answers(make_applicant(tournament=tournament), notice=current_notice(tournament))
    tournament.delete()
    assert not PrivacyNotice.objects.exists()


def test_a_withdrawn_box_loses_its_time_and_a_ticked_one_gets_one(tournament):
    since = timezone.now() - datetime.timedelta(days=3)
    person = make_applicant(tournament=tournament, retain_data_at=since)
    changed = record_answers(person, retain=False, other_events=True)
    person.refresh_from_db()
    assert set(changed) == {"retain_data_at", "other_events_at", "answered_at"}
    assert person.retain_data_at is None
    assert person.other_events_at > since
