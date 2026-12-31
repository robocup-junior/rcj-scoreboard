"""Visa invitation letters (``core.people.visa_letters``): Cvent or the organizers send them, the
upload with its e-mail, who may open a letter, how long it is kept, and the checklist step."""

import csv
import io
from pathlib import Path

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from core.activity.audit import REDACTED
from core.forms.application_settings import ApplicationRulesForm
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import ensure_volunteer_texts
from core.people import visa_letters
from core.people.approval_models import ApprovalMode
from core.people.checklist import checklist
from core.people.cvent_export import HEADERS, cvent_file
from core.people.models import Person
from core.people.next_steps import after_acceptance
from core.people.registration import case_rows, confirm_sent, mark_registered
from core.people.retention import blank_unretained_people
from core.people.retract import delete_application
from core.people.service import set_account
from core.people.visa_models import VisaLetter, VisaLettersBy
from core.tests.factories import PersonFactory, UserFactory
from core.tests.migration_helpers import earlier_release
from core.tests.retract_helpers import signed_in
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.4 letter"


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def tour(public_tournament):
    """An international tournament whose organizers send the visa letters."""
    public_tournament.approval_mode = ApprovalMode.INTERNATIONAL
    public_tournament.visa_letters_by = VisaLettersBy.ORGANIZERS
    public_tournament.visa_letters_offered = True
    public_tournament.save(
        update_fields=["approval_mode", "visa_letters_by", "visa_letters_offered"]
    )
    return public_tournament


@pytest.fixture
def cvent(tour):
    tour.visa_letters_by = VisaLettersBy.CVENT
    tour.save(update_fields=["visa_letters_by"])
    return tour


@pytest.fixture
def organizer(host, tour):
    return signed_in(host)


def _asking(tour, **fields):
    fields = {"status": Person.Status.APPROVED, "visa_letter": True, "user": UserFactory()} | fields
    return PersonFactory(tournament=tour, **fields)


def _url(tour, name="visa_letters", **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _pdf(content=PDF, name="letter.pdf"):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


@pytest.fixture
def post(organizer, tour, django_capture_on_commit_callbacks):
    """Post to the page as the organizer; returns the messages shown."""

    def send(action, person, **data):
        with django_capture_on_commit_callbacks(execute=True):
            response = organizer.post(_url(tour), {"action": action, "person": person.pk, **data})
        return [str(message) for message in get_messages(response.wsgi_request)]

    return send


def _stored(person, **fields):
    return VisaLetter.objects.create(
        tournament=person.tournament,
        person=person,
        name=person.full_name,
        file=_pdf(),
        original_name="letter.pdf",
        **fields,
    )


def _step(person):
    person = Person.objects.get(pk=person.pk)
    rows = {row["step"].key: row for row in checklist(person.tournament, person.user)}
    return rows.get("visa_letter")


# --- who sends them ---------------------------------------------------------------------------


def test_cvent_hears_about_everyone_who_asked(cvent):
    letter_only = _asking(cvent, last_name="A")
    _asking(cvent, last_name="B", visa_letter=False)

    assert [r.person.last_name for r in case_rows(cvent)] == ["A", "B"]

    content = cvent_file(cvent)[1]
    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    assert HEADERS[-1] == "Visa Invitation Letter"
    assert [(row[0], row[-1]) for row in rows[1:]] == [("A", "Yes"), ("B", "No")]
    assert _step(letter_only)["state"] == "waiting"
    assert "after the organizers have registered you" in str(_step(letter_only)["detail"])

    # Registered by hand: Cvent hears of the letter from the next file, and only once.
    mark_registered(letter_only, None, lambda went: None)
    assert "still pass your request on" in str(_step(letter_only)["detail"])
    ids, letters = cvent_file(cvent)[2:]
    assert (len(ids), letters) == (2, [letter_only.pk])
    assert confirm_sent(cvent, ids, letters, None) == 2
    assert "Requested" in str(_step(letter_only)["detail"])
    assert letter_only.pk not in cvent_file(cvent)[2]


def test_who_comes_with_a_team_asks_for_the_letter_there(cvent, organizer):
    person = _asking(cvent, travelling_with_team=True)
    assert cvent_file(cvent)[2] == []
    assert "through your team's registration" in str(_step(person)["detail"])
    assert "through your team's registration" in after_acceptance(person)
    page = organizer.get(_url(cvent, "registration"))
    assert [row.asks_team_for_letter for row in page.context["rows"]] == [True]
    assert "Through their team" in page.content.decode()


def test_a_letter_asked_for_after_the_registration_is_in_the_next_file(cvent):
    person = _asking(cvent, visa_letter=False)
    confirm_sent(cvent, *cvent_file(cvent)[2:], None)
    mark_registered(person, None, lambda went: None)
    assert cvent_file(cvent)[2] == []

    person = Person.objects.get(pk=person.pk)
    person.visa_letter = True
    person.save()
    content, ids, letters = cvent_file(cvent)[1:]
    assert ids == letters == [person.pk]
    assert '"Registered","Yes"' in content.decode()
    confirm_sent(cvent, ids, letters, None)
    case = Person.objects.get(pk=person.pk).registration
    assert case.state == "registered"
    # The activity log does not say who asked for a letter.
    logged = LogEntry.objects.get_for_object(case).order_by("-pk").first()
    assert logged.changes["letter_passed_on"] == [REDACTED, REDACTED]
    assert cvent_file(cvent)[2] == []


def test_a_letter_asked_for_again_after_a_file_that_said_no_is_in_the_next_file(cvent):
    person = _asking(cvent)
    for wanted in (True, False):
        person = Person.objects.get(pk=person.pk)
        person.visa_letter = wanted
        person.save()
        confirm_sent(cvent, *cvent_file(cvent)[2:], None)
    mark_registered(person, None, lambda went: None)
    assert cvent_file(cvent)[2] == []
    person = Person.objects.get(pk=person.pk)
    person.visa_letter = True
    person.save()
    assert cvent_file(cvent)[2:] == ([person.pk], [person.pk])


def test_a_letter_the_organizers_send_is_no_matter_of_cvent(tour):
    mark_registered(_asking(tour), None, lambda went: None)
    waiting = _asking(tour)

    assert cvent_file(tour)[2:] == ([waiting.pk], [])


def test_an_admin_offers_letters_and_only_an_international_tournament_has_cvent_send_them(tour):
    offered = "visa_letters_offered"
    assert {offered, "visa_letters_by"} <= set(
        ApplicationRulesForm(instance=tour, admin=True).fields
    )
    tour.approval_mode = ApprovalMode.REGULAR
    assert "visa_letters_by" not in ApplicationRulesForm(instance=tour, admin=True).fields
    assert offered not in ApplicationRulesForm(instance=tour, admin=False).fields


def test_the_page_is_in_the_sidebar_while_the_organizers_send_or_letters_are_left(organizer, tour):
    person = _asking(tour)
    link = f'href="{_url(tour)}"'
    home = reverse("tournament:people", kwargs={"slug": tour.slug})

    page = organizer.get(home).content.decode()
    assert link in page
    assert "Visa letters to send (1)" in page

    tour.visa_letters_by = VisaLettersBy.CVENT
    tour.save(update_fields=["visa_letters_by"])
    assert link not in organizer.get(home).content.decode()
    _stored(person)
    assert link in organizer.get(home).content.decode()


# --- the upload -------------------------------------------------------------------------------


def test_an_uploaded_letter_is_announced_and_on_the_volunteers_checklist(organizer, tour, post):
    person = _asking(tour, first_name="Ada", email="contact@example.org")
    PersonFactory(tournament=tour, status=Person.Status.APPLIED, visa_letter=True)
    assert [r.person for r in organizer.get(_url(tour)).context["rows"]] == [person]
    assert _step(person)["state"] == "waiting"
    # The dialog names the address the e-mail goes to: the account's, not the contact address.
    assert person.user.email in organizer.get(_url(tour)).content.decode()

    post("upload", person, letter=_pdf())

    (sent,) = mail.outbox
    assert sent.to == [person.user.email]
    assert reverse("tournament:volunteer_form", kwargs={"slug": tour.slug}) in sent.body
    assert not sent.attachments
    letter = VisaLetter.objects.get(person=person)
    (row,) = visa_letters.letter_rows(tour)
    assert row.mail.sent_at and not row.mail_failed
    step = _step(person)
    assert step["state"] == "done"
    assert step["action"][0] == _url(tour, "visa_letter_file", file_pk=letter.pk)
    assert visa_letters.to_send_count(tour.slug) == 0

    # A new letter replaces the old one and its file; removing it leaves nothing to open.
    old = Path(letter.file.path)
    post("upload", person, letter=_pdf(PDF + b" two"))
    new = VisaLetter.objects.get(person=person)
    assert not old.exists() and len(mail.outbox) == 2
    post("remove", person)
    assert not VisaLetter.objects.exists() and not Path(new.file.path).exists()
    assert _step(person)["state"] == "waiting"


def test_the_email_names_the_letter_whatever_the_organizers_wrote(tour, post):
    """The text is also the one for "Registered"; theirs may lack the places about the letter."""
    text = ensure_volunteer_texts(tour)[MailTemplate.Purpose.CVENT_REGISTERED]
    text.subject, text.html_body = "In Cvent now", "<p>Hi ${first_name},</p><p>See you!</p>"
    text.save()
    post("upload", _asking(tour, first_name="Ada"), letter=_pdf())
    (sent,) = mail.outbox
    assert "visa letter is ready" in sent.subject
    lines = [line for line in sent.body.split("\n") if line.strip()]
    assert [line[:28] for line in lines[:3]] == [
        "Hi Ada,",
        "Your visa invitation letter ",
        "See you!",
    ]


def test_a_volunteer_without_an_account_gets_one_with_the_letter(tour, post):
    person = _asking(tour, user=None, email="new@example.org")
    post("upload", person, letter=_pdf())
    letter = VisaLetter.objects.get(person=person)
    assert letter.account == Person.objects.get(pk=person.pk).user
    assert mail.outbox[0].to == [letter.account.email] == ["new@example.org"]

    # Nobody could open the letter: no address, or the account of another volunteer here.
    for email in ("", _asking(tour).user.email):
        refused = _asking(tour, user=None, email=email)
        post("upload", refused, letter=_pdf())
        assert not VisaLetter.objects.filter(person=refused).exists()
    assert len(mail.outbox) == 1


@pytest.mark.parametrize(
    ("file", "error"),
    [
        (_pdf(name="letter.docx"), "must be a PDF"),
        (_pdf(b"PK word file"), "must be a PDF"),
        (_pdf(PDF * 100), "too large"),
        (None, "Choose the letter"),
    ],
)
def test_a_file_that_is_no_letter_is_refused(tour, post, monkeypatch, file, error):
    monkeypatch.setattr("core.forms.visa_letter.MAX_FILE_MB", 0.001)
    person = _asking(tour)

    (message,) = post("upload", person, **({"letter": file} if file else {}))

    assert error in message
    assert not VisaLetter.objects.exists() and not mail.outbox


def test_a_failed_email_can_be_sent_again(organizer, tour, post, monkeypatch):
    def down(self, messages):
        raise OSError("server down")

    person = _asking(tour)
    with monkeypatch.context() as broken:
        broken.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", down)
        (message,) = post("upload", person, letter=_pdf())
    assert "could not be sent" in message
    page = organizer.get(_url(tour)).content.decode()
    assert "Email not sent" in page and 'value="resend"' in page

    # A second click while the first one's e-mail is on its way sends nothing.
    sends = []
    assert visa_letters.resend(person, sends.append)
    assert not visa_letters.resend(person, sends.append)
    page = organizer.get(_url(tour)).content.decode()
    assert "Sending email" in page and 'value="resend"' not in page

    # The notifier finishes an e-mail whose first send was cut off: the page says so.
    sending = OutboundEmail.objects.get(status=OutboundEmail.Status.SENDING)
    visa_letters.send_claimed(sending)
    assert len(mail.outbox) == 1
    assert '<span class="pill ok">Sent ' in organizer.get(_url(tour)).content.decode()
    post("resend", person)
    assert len(mail.outbox) == 1


def test_a_stale_page_changes_no_letter(organizer, tour, post):
    """A page opened before another organizer uploaded, replaced or removed the letter, or before
    the volunteer stopped asking for one."""
    person = _asking(tour)

    def token():
        return visa_letters.letter_token(Person.objects.get(pk=person.pk))

    def refused(action, seen, **data):
        data = {"action": action, "person": person.pk, "token": seen, **data}
        response = organizer.post(_url(tour), data)
        assert response.status_code == 409
        assert person.full_name in response.content.decode()

    none = token()
    assert none in organizer.get(_url(tour)).content.decode()
    post("upload", person, letter=_pdf(), token=none)
    refused("upload", none, letter=_pdf())

    first = token()
    post("upload", person, letter=_pdf(), token=first)
    for action in ("upload", "resend", "remove"):
        refused(action, first, letter=_pdf())
    assert VisaLetter.objects.count() == 1 and len(mail.outbox) == 2

    second = token()
    post("remove", person, token=second)
    refused("upload", second, letter=_pdf())
    assert not VisaLetter.objects.exists()

    asking = token()
    person = Person.objects.get(pk=person.pk)
    person.visa_letter = False
    person.save()
    refused("upload", asking, letter=_pdf())
    assert not VisaLetter.objects.exists() and len(mail.outbox) == 2


def test_once_the_organizers_no_longer_send_a_letter_can_only_be_removed(tour, organizer, post):
    person, other = _asking(tour), _asking(tour)
    _stored(person)
    tour.visa_letters_by = VisaLettersBy.CVENT
    tour.save(update_fields=["visa_letters_by"])

    page = organizer.get(_url(tour))
    assert [r.person for r in page.context["rows"]] == [person]
    home = organizer.get(reverse("tournament:people", kwargs={"slug": tour.slug}))
    assert f'href="{_url(tour)}"' in home.content.decode()
    post("upload", other, letter=_pdf())
    assert not VisaLetter.objects.filter(person=other).exists()
    data = {"action": "remove", "person": person.pk}
    assert organizer.post(_url(tour), data, follow=True).status_code == 200
    assert not VisaLetter.objects.exists()


def test_only_accepted_volunteers_of_this_tournament_get_a_letter(tour, post):
    waiting = _asking(tour, status=Person.Status.APPLIED)
    elsewhere = PersonFactory(status=Person.Status.APPROVED, visa_letter=True)

    for person in (waiting, elsewhere):
        post("upload", person, letter=_pdf())

    assert not VisaLetter.objects.exists()


# --- who opens it, and when it goes -----------------------------------------------------------


def test_only_the_volunteer_and_the_organizers_open_a_letter(tour, host):
    owner, other = _asking(tour), _asking(tour)
    letter = _stored(owner, account=owner.user)
    url = _url(tour, "visa_letter_file", file_pk=letter.pk)

    for user, status in (
        (owner.user, 200),
        (host, 200),
        (other.user, 404),
        (make_caller("soccer.committee", tour), 404),
    ):
        response = signed_in(user).get(url)
        assert response.status_code == status, user
        if status == 200:
            assert b"".join(response.streaming_content) == PDF


def test_a_letter_stays_with_the_account_it_was_sent_to(organizer, tour, host, post):
    """A committee can link a volunteer to another account: that one gets no letter by it."""
    person = _asking(tour)
    post("upload", person, letter=_pdf())
    before, after = person.user, UserFactory()
    person = Person.objects.get(pk=person.pk)
    set_account(person, None)
    set_account(person, after)

    def opens(user):
        url = _url(tour, "visa_letter_file", file_pk=VisaLetter.objects.get(person=person).pk)
        response = signed_in(user).get(url)
        content = b"".join(response.streaming_content) if response.streaming else None
        return response.status_code == 200 and content == PDF

    assert [opens(user) for user in (before, after, host)] == [False, False, True]
    assert _step(person)["state"] == "waiting"
    # The organizers see that it is to be uploaded again; sending the e-mail again is no help.
    assert visa_letters.to_send_count(tour.slug) == 1
    assert organizer.get(_url(tour)).context["to_send"] == 1
    assert not visa_letters.resend(person, lambda went: None)

    post("upload", person, letter=_pdf())
    assert [opens(user) for user in (before, after)] == [False, True]
    assert mail.outbox[-1].to == [after.email]
    assert visa_letters.to_send_count(tour.slug) == 0


def test_a_letter_outlives_the_archive_and_its_application(
    organizer, tour, host, post, django_capture_on_commit_callbacks
):
    person = _asking(tour, first_name="Ada", last_name="Lovelace", applied_at=timezone.now())
    user = person.user
    post("upload", person, letter=_pdf())
    letter = VisaLetter.objects.get()
    path, url = Path(letter.file.path), _url(tour, "visa_letter_file", file_pk=letter.pk)
    page = signed_in(user).get(reverse("tournament:volunteer_form", kwargs={"slug": tour.slug}))
    assert "visa letter the organizers uploaded for you stays" in page.content.decode()

    with django_capture_on_commit_callbacks(execute=True):
        blank_unretained_people(tour)
        delete_application(Person.objects.get(), kind="retracted", reason="", by=host)

    assert not Person.objects.exists() and path.exists()
    [kept] = organizer.get(_url(tour)).context["kept"]
    assert (kept, kept.person, kept.name) == (letter, None, "Ada Lovelace")
    applied_again = _asking(tour, user=user)
    committee = make_caller("soccer.committee", tour)
    for reader, status in ((user, 404), (committee, 404), (host, 200)):
        response = signed_in(reader).get(url)
        assert response.status_code == status
        assert status == 404 or b"".join(response.streaming_content) == PDF
    assert visa_letters.letter_of(applied_again) is None

    # Whatever the setting says now, the organizers find it, and only they remove it.
    tour.approval_mode = ApprovalMode.REGULAR
    tour.save(update_fields=["approval_mode"])
    assert _url(tour) in organizer.get(_url(tour, "dashboard")).content.decode()
    with django_capture_on_commit_callbacks(execute=True):
        organizer.post(_url(tour), {"action": "remove_kept", "letter": letter.pk})
    assert not VisaLetter.objects.exists() and not path.exists()


def test_the_letter_of_someone_added_by_hand_stays_when_they_are_deleted(organizer, tour, post):
    person = _asking(tour)
    post("upload", person, letter=_pdf())
    url = _url(tour, "person_delete", pk=person.pk)
    assert "visa letter stays" in organizer.get(url).content.decode()
    organizer.post(url)
    assert not Person.objects.exists() and VisaLetter.objects.get().person is None


def test_only_a_letter_without_an_application_is_removed_as_a_kept_one(organizer, tour, post):
    person = _asking(tour)
    post("upload", person, letter=_pdf())
    letter = VisaLetter.objects.get()
    organizer.post(_url(tour), {"action": "remove_kept", "letter": letter.pk})
    assert VisaLetter.objects.get() == letter


@pytest.mark.sweep  # a migration test: it replays the schema before visa letters
@pytest.mark.skipif(connection.vendor != "postgresql", reason="Production PostgreSQL constraints")
def test_previous_release_deletes_volunteers_with_letters(tour):
    old = earlier_release("0027_unconfirmed_application")
    leaving, staying = _asking(tour), _asking(tour)
    for person in (leaving, staying):
        _stored(person, account=person.user)

    old.get_model("core", "Person").objects.filter(pk=leaving.pk).delete()
    old.get_model("core", "User").objects.filter(pk=staying.user_id).delete()

    left, letter = VisaLetter.objects.order_by("pk")
    assert (left.person, left.name) == (None, leaving.full_name)
    assert (letter.person, letter.account) == (staying, None)
    old.get_model("core", "Tournament").objects.filter(pk=tour.pk).delete()
    assert not VisaLetter.objects.exists()
