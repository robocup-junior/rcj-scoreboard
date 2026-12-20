"""``fetch_enquiry_mail``: an e-mail in the tournament's mailbox becomes an enquiry or joins the
one it answers. The mail server is a fake ``imaplib.IMAP4_SSL``; everything above it is real."""

import datetime
import imaplib
import logging
import ssl
from email.message import EmailMessage
from email.utils import make_msgid
from io import StringIO

import pytest
from auditlog.models import LogEntry
from django.core import mail, serializers
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.enquiries import imap, inbound, service
from core.enquiries.mailboxes import accounts
from core.enquiries.models import Enquiry, EnquiryMailbox, EnquiryMessage
from core.mail.models import OutboundEmail
from core.notifications import outbox
from core.tests.factories import TournamentFactory, make_applicant
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

ADDRESS = "help@example.org"
SECRET = "pa55-w0rd-of-the-mailbox"


class Box:
    """One mailbox on the fake server."""

    def __init__(self, mails):
        self.mails = {str(number): raw for number, raw in enumerate(mails, 1)}
        self.read = set()
        self.flagged = set()
        self.signed_in = 0
        self.error = None
        self.refuse_seen = False
        self.uidvalidity = b"47"

    def unread(self):
        return [uid for uid in self.mails if uid not in self.read]


class Server:
    """Stands in for ``imaplib.IMAP4_SSL``. A mailbox signs in with its address as user name."""

    def __init__(self, settings, tournament):
        self.settings = settings
        self.tournament = tournament
        self.boxes = {}
        settings.ENQUIRY_MAILBOXES = {}

    def box(self, address, *mails, readers=None):
        if readers is None:
            readers = [self.tournament]
        self.settings.ENQUIRY_MAILBOXES = {
            **self.settings.ENQUIRY_MAILBOXES,
            address: {
                "host": "imap.example.org",
                "password": SECRET,
                "tournament_ids": [t.pk for t in readers],
            },
        }
        self.boxes[address] = Box(mails)
        return self.boxes[address]

    def connect(self, host, port, *, ssl_context, timeout=None):
        # The password goes only to a server whose certificate and name were checked.
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
        return _Connection(self)


class _Connection:
    def __init__(self, server):
        self.server = server
        self.box = None

    def login(self, user, password):
        box = self.server.boxes[user]
        if box.error is not None:
            raise box.error
        assert password == SECRET
        box.signed_in += 1
        self.box = box

    def select(self, folder):
        return "OK", [b"1"]

    def response(self, code):
        assert code == "UIDVALIDITY"
        return code, [self.box.uidvalidity]

    def uid(self, command, *args):
        if command == "SEARCH":
            flagged = {("UNSEEN", "UNFLAGGED"): False, ("UNSEEN", "FLAGGED"): True}[args[1:]]
            found = [uid for uid in self.box.unread() if (uid in self.box.flagged) == flagged]
            return "OK", [" ".join(found).encode()]
        uid = args[0].decode() if isinstance(args[0], bytes) else args[0]
        if command == "FETCH":
            assert "BODY.PEEK[]" in args[1]  # reading must not mark the e-mail read
            raw = self.box.mails[uid]
            return "OK", [(f"{uid} (UID {uid} BODY[]<0> {{{len(raw)}}}".encode(), raw), b")"]
        if command == "STORE":
            if args[2] == "(\\Seen)" and self.box.refuse_seen:
                return "NO", [SECRET.encode()]
            {"(\\Seen)": self.box.read, "(\\Flagged)": self.box.flagged}[args[2]].add(uid)
            return "OK", [b""]
        raise AssertionError(command)

    def logout(self):
        return "BYE", [b""]


@pytest.fixture
def server(monkeypatch, settings, tournament):
    fake = Server(settings, tournament)
    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", fake.connect)
    return fake


def _mail(
    sender="Sam Stranger <sam@elsewhere.example>",
    subject="Parking",
    text="Where do I park?",
    *,
    html=None,
    attachments=0,
    answers="",
):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ADDRESS
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain="elsewhere.example")
    if answers:
        message["In-Reply-To"] = answers
        message["References"] = answers
    if text is not None:
        message.set_content(text)
        if html is not None:
            message.add_alternative(html, subtype="html")
    else:
        message.set_content(html, subtype="html")
    for number in range(attachments):
        message.add_attachment(
            b"%PDF-1.4", maintype="application", subtype="pdf", filename=f"cv{number}.pdf"
        )
    return message.as_bytes()


def _reads(tournament, address=ADDRESS, **fields):
    return EnquiryMailbox.objects.create(tournament=tournament, address=address, **fields)


def _fetch():
    out = StringIO()
    call_command("fetch_enquiry_mail", stdout=out)
    return out.getvalue()


def _asked(tournament, **fields):
    return service.open_enquiry(
        tournament,
        **{
            "source": Enquiry.Source.FORM,
            "from_email": "ada@example.org",
            "subject": "Parking",
            "body": "Where do I park?",
        }
        | fields,
    )


def _answered(enquiry, host):
    """The staff answer ``enquiry``; returns the Message-ID of the e-mail the asker got."""
    service.deliver_reply(service.queue_reply(enquiry, host, "Behind the hall."))
    return mail.outbox[-1].extra_headers["Message-ID"]


def test_an_email_from_an_unknown_sender_opens_a_general_enquiry_and_gets_no_answer(
    server, tournament
):
    _reads(tournament)
    box = server.box(ADDRESS, _mail())

    out = _fetch()

    enquiry = Enquiry.objects.get()
    assert (enquiry.tournament, enquiry.source) == (tournament, Enquiry.Source.EMAIL)
    assert (enquiry.from_name, enquiry.from_email) == ("Sam Stranger", "sam@elsewhere.example")
    assert (enquiry.subject, enquiry.category) == ("Parking", Enquiry.Category.GENERAL)
    assert enquiry.unknown_sender
    assert enquiry.awaits_staff
    assert enquiry.messages.get().body == "Where do I park?"
    assert out == f"{ADDRESS}: 1 stored\n"
    assert box.unread() == []
    assert mail.outbox == []  # the command answers nobody


def test_an_email_is_stored_once_also_when_the_mailbox_still_lists_it(server, tournament):
    _reads(tournament)
    box = server.box(ADDRESS, _mail())

    _fetch()
    box.read.clear()  # the run stopped before the mail server heard "read"
    out = _fetch()

    assert Enquiry.objects.count() == 1
    assert EnquiryMessage.objects.count() == 1
    assert out == f"{ADDRESS}: 0 stored\n"


def test_read_flag_failure_retries_without_duplicating_mail_without_an_id(server, tournament, host):
    row = _reads(tournament)
    raw = b"From: ada@example.org\r\nSubject: Registration\r\n\r\nCan I register?"
    box = server.box(ADDRESS, raw)
    box.refuse_seen = True

    first = _fetch()
    row.refresh_from_db()
    assert row.last_error and row.last_error in first and SECRET not in first
    assert row.last_fetched == 1 and box.unread() == ["1"]
    box.refuse_seen = False
    _fetch()
    assert not box.unread()
    enquiry = Enquiry.objects.get()
    assert enquiry.messages.get().by_email
    _answered(enquiry, host)
    assert "In-Reply-To" not in mail.outbox[-1].extra_headers

    # A new folder generation may reuse a UID. Even identical text can be a new e-mail.
    box.uidvalidity = b"48"
    box.read.clear()
    _fetch()
    assert Enquiry.objects.count() == 2


def test_an_answer_to_our_reply_lands_on_its_enquiry_whatever_it_says(server, tournament, host):
    _reads(tournament)
    server.box(ADDRESS)
    enquiry = _asked(tournament)
    service.deliver_reply(service.queue_reply(enquiry, host, "Behind the hall.", resolve=True))
    ours = mail.outbox[-1].extra_headers["Message-ID"]
    # From another address and under another subject: only the signed Message-ID counts.
    server.box(
        ADDRESS,
        _mail("Ada <ada@work.example>", "Thanks!", "And where is the entrance?", answers=ours),
    )

    _fetch()

    enquiry = Enquiry.objects.get()
    assert [m.kind for m in enquiry.messages.all()] == ["in", "out", "in"]
    assert enquiry.messages.last().body == "And where is the entrance?"
    assert enquiry.messages.last().from_email == "ada@work.example"
    assert (enquiry.status, enquiry.awaits_staff) == (Enquiry.Status.OPEN, True)


def test_the_next_reply_is_threaded_below_the_askers_last_email(server, tournament, host):
    _reads(tournament)
    raw = _mail()
    server.box(ADDRESS, raw)
    _fetch()
    theirs = Enquiry.objects.get().messages.get().message_id

    service.deliver_reply(service.queue_reply(Enquiry.objects.get(), host, "Behind the hall."))

    assert theirs
    assert theirs.encode() in raw
    assert mail.outbox[-1].extra_headers["In-Reply-To"] == theirs


def test_a_reply_sent_again_from_outgoing_keeps_its_thread_id_and_the_answer_joins(
    server, tournament, host, host_client, settings
):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"
    _reads(tournament)
    server.box(ADDRESS)
    enquiry = _asked(tournament)
    first = _answered(enquiry, host)
    row = enquiry.messages.last().outbound
    with unlogged_writes("test data: the reply waits in Outgoing messages again"):
        OutboundEmail.objects.filter(pk=row.pk).update(
            status=OutboundEmail.Status.QUEUED,
            send_after=timezone.now() + datetime.timedelta(hours=1),
        )

    url = reverse("tournament:mail_outgoing_action", kwargs={"slug": tournament.slug})
    host_client.post(url, {"row": f"mail-{row.pk}", "do": "send_now"})
    outbox.drain()

    assert len(mail.outbox) == 2
    again = mail.outbox[-1].extra_headers
    assert (again["Message-ID"], again["Reply-To"]) == (first, ADDRESS)
    server.box(ADDRESS, _mail(text="And the entrance?", answers=again["Message-ID"]))
    _fetch()
    assert [m.kind for m in enquiry.messages.all()] == ["in", "out", "in"]


def _forged(enquiry, ours):
    return f"<enquiry.{enquiry.pk}.AAAAAAAAAAAA.{'0' * 40}@example.org>"


def _tampered(enquiry, ours):
    """A real signature of ours, moved to another enquiry's number."""
    return ours.replace(f"<enquiry.{enquiry.pk}.", f"<enquiry.{enquiry.pk - 1}.")


@pytest.mark.parametrize("answers", [_forged, _tampered, lambda enquiry, ours: ""])
def test_an_email_that_only_claims_to_answer_opens_a_new_enquiry(server, tournament, host, answers):
    """The subject and the sender of the first enquiry, and a Message-ID we never signed: none
    of it writes into an enquiry."""
    _reads(tournament)
    server.box(ADDRESS)
    first = _asked(tournament)
    enquiry = _asked(tournament)
    ours = _answered(enquiry, host)
    server.box(
        ADDRESS,
        _mail(
            "Ada <ada@example.org>",
            "Re: Parking",
            "Tell me who else asked.",
            answers=answers(enquiry, ours),
        ),
    )

    _fetch()

    assert Enquiry.objects.count() == 3
    assert first.messages.count() == 1
    assert enquiry.messages.count() == 2
    new = Enquiry.objects.order_by("pk").last()
    assert new.messages.get().body == "Tell me who else asked."


def test_an_email_from_a_volunteers_address_opens_a_new_enquiry_for_them(server, tournament):
    _reads(tournament)
    person = make_applicant(tournament=tournament, email="ada@example.org")
    earlier = _asked(tournament, person=person)
    server.box(ADDRESS, _mail("Ada <ADA@example.org>", "Parking"))

    _fetch()

    new = Enquiry.objects.exclude(pk=earlier.pk).get()
    assert new.person == person
    assert not new.unknown_sender
    assert earlier.messages.count() == 1


@pytest.fixture
def sharing(tournament):
    """Two tournaments read one mailbox: ``tournament`` and a later one."""
    later = TournamentFactory(start_date=tournament.start_date + datetime.timedelta(days=90))
    return tournament, later


@pytest.mark.parametrize(
    ("takers", "goes_to"),
    [
        ((True, False), 0),
        ((False, True), 1),
        ((True, True), 1),  # both take them: the later tournament
        ((False, False), 1),  # none does: an e-mail is never dropped
    ],
)
def test_a_shared_mailbox_gives_an_unknown_sender_to_the_tournament_that_takes_them(
    server, sharing, takers, goes_to
):
    for one, takes in zip(sharing, takers, strict=True):
        _reads(one, takes_unknown_senders=takes)
    box = server.box(ADDRESS, _mail(), readers=sharing)

    _fetch()

    assert Enquiry.objects.get().tournament == sharing[goes_to]
    assert box.signed_in == 1  # read once, not once per tournament


def test_a_shared_mailbox_gives_a_volunteer_and_an_answer_to_their_own_tournament(
    server, sharing, host
):
    here, later = sharing
    _reads(here, takes_unknown_senders=False)
    _reads(later, takes_unknown_senders=True)
    volunteer = make_applicant(tournament=here, email="vera@example.org")
    asked_here = _asked(here)
    server.box(ADDRESS, readers=sharing)
    ours = _answered(asked_here, host)
    server.box(
        ADDRESS,
        _mail("Vera <vera@example.org>", "Shift", "Can I swap my shift?"),
        _mail("Ada <ada@example.org>", "Re: Parking", "Thanks.", answers=ours),
        readers=sharing,
    )

    _fetch()

    swap = Enquiry.objects.get(subject="Shift")
    assert (swap.tournament, swap.person) == (here, volunteer)
    assert asked_here.messages.count() == 3
    assert not Enquiry.objects.filter(tournament=later).exists()


def test_a_signed_answer_cannot_be_rerouted_when_a_mailbox_changes_hands(server, sharing, host):
    here, other = sharing
    _reads(here)
    _reads(other)
    server.box(ADDRESS)
    enquiry = _asked(here)
    ours = _answered(enquiry, host)
    box = server.box(ADDRESS, _mail(answers=ours), readers=[other])

    _fetch()

    assert enquiry.messages.count() == 2
    assert not Enquiry.objects.filter(tournament=other).exists()
    assert box.unread() == ["1"] and box.flagged == {"1"}


def test_only_approved_readers_can_receive_new_mail_or_see_fetch_results(server, sharing):
    here, later = sharing
    _reads(here, takes_unknown_senders=False)
    stale = _reads(later)
    make_applicant(tournament=later, email="sam@elsewhere.example")
    server.box(ADDRESS, _mail(), _mail("New <new@example.org>"))

    _fetch()

    assert list(Enquiry.objects.values_list("tournament_id", flat=True)) == [here.pk, here.pk]
    stale.refresh_from_db()
    assert stale.last_checked_at is None


def test_only_the_text_of_an_email_is_kept_and_shown_as_text(server, tournament, host_client):
    _reads(tournament)
    server.box(
        ADDRESS,
        _mail(
            text=None,
            html="<p>Hello <b>there</b></p><script>alert(1)</script><img src=x onerror=alert(2)>",
            attachments=2,
        ),
        _mail(subject="Both", text="The <i>text</i> part", html="<p>The web part</p>"),
        _mail(subject="Long", text="word " * 10_000),
    )

    _fetch()

    first = Enquiry.objects.get(subject="Parking")
    message = first.messages.get()
    assert message.body == "Hello there"
    assert message.attachments_dropped == 2
    page = host_client.get(
        reverse("tournament:mail_enquiry_detail", kwargs={"slug": tournament.slug, "pk": first.pk})
    ).content.decode()
    assert "2 attachments not kept" in page
    both = Enquiry.objects.get(subject="Both")
    assert both.messages.get().body == "The <i>text</i> part"
    page = host_client.get(
        reverse("tournament:mail_enquiry_detail", kwargs={"slug": tournament.slug, "pk": both.pk})
    ).content.decode()
    assert "The &lt;i&gt;text&lt;/i&gt; part" in page
    long = Enquiry.objects.get(subject="Long").messages.get().body
    assert len(long) < service.MAX_BODY + 100
    assert long.endswith("[The message was longer. The rest was not kept.]")


def test_an_email_without_a_sender_address_is_set_aside_not_stored(server, tournament):
    row = _reads(tournament)
    box = server.box(ADDRESS, _mail(sender="nobody"))

    out = _fetch()

    assert not Enquiry.objects.exists()
    assert out == f"{ADDRESS}: 0 stored; 1 set aside\n"
    assert (box.unread(), box.flagged) == (["1"], {"1"})
    row.refresh_from_db()
    assert (row.set_aside, row.set_aside_reason) == (1, "The e-mail names no sender address.")


def test_an_email_that_cannot_be_stored_is_set_aside_counted_and_not_tried_again(
    server, tournament, host_client, monkeypatch
):
    _reads(tournament)
    poison = _mail(subject="Poison")
    box = server.box(ADDRESS, poison, _mail(subject="Parking"))
    tried, cannot_store = [], {poison}

    def receive(address, raw, *, uid_key):
        tried.append(raw)
        if raw in cannot_store:
            raise ValueError(f"cannot store {SECRET}")
        return inbound.receive(address, raw, uid_key=uid_key)

    monkeypatch.setattr("core.management.commands.fetch_enquiry_mail.receive", receive)

    first = _fetch()
    second = _fetch()

    assert Enquiry.objects.get().subject == "Parking"  # the e-mail behind it is stored
    assert tried.count(poison) == 1
    assert (box.unread(), box.flagged) == (["1"], {"1"})  # still in the mailbox, unread
    assert first == f"{ADDRESS}: 1 stored; 1 set aside\n"
    assert second == f"{ADDRESS}: 0 stored; 1 set aside\n"
    url = reverse("tournament:mail_enquiry_mailbox", kwargs={"slug": tournament.slug})
    page = host_client.get(url).content.decode()
    assert "1 e-mail could not be processed." in page
    assert "The e-mail could not be stored (ValueError)." in page
    assert SECRET not in page + first + second

    box.flagged.clear()  # a person removes the flag in a mail program
    cannot_store.clear()
    assert _fetch() == f"{ADDRESS}: 1 stored\n"
    assert "could not be processed" not in host_client.get(url).content.decode()


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (imaplib.IMAP4.error(f"[AUTHENTICATIONFAILED] {SECRET}"), "refused the sign-in"),
        (OSError(f"timed out after sending {SECRET}"), "refused the sign-in"),
        (RuntimeError(f"unexpected: {SECRET}"), "could not be read"),
    ],
)
def test_a_mailbox_that_fails_does_not_stop_the_next_one_and_is_noted(
    server, tournament, error, said
):
    other = TournamentFactory()
    broken = _reads(tournament, "broken@example.org")
    working = _reads(other, "working@example.org")
    server.box("broken@example.org", _mail()).error = error
    server.box("working@example.org", _mail(), readers=[other])

    out = _fetch()

    assert Enquiry.objects.get().tournament == other
    broken.refresh_from_db()
    working.refresh_from_db()
    assert said in broken.last_error
    assert said in out
    assert (working.last_error, working.last_fetched) == ("", 1)
    assert broken.last_checked_at is not None

    server.boxes["broken@example.org"].error = None
    _fetch()

    broken.refresh_from_db()
    assert (broken.last_error, broken.last_fetched) == ("", 1)  # the next run tried again


def test_an_archived_tournaments_mailbox_is_not_read(server, tournament):
    _reads(tournament)
    box = server.box(ADDRESS, _mail())
    with unlogged_writes("test data: archive the tournament"):
        type(tournament).objects.filter(pk=tournament.pk).update(
            is_archived=True, archived_at=timezone.now()
        )

    out = _fetch()

    assert out == ""
    assert box.signed_in == 0
    assert not Enquiry.objects.exists()


def test_an_empty_address_cannot_turn_a_disabled_mailbox_on(server, tournament):
    _reads(tournament, "")
    box = server.box("", _mail())

    _fetch()

    assert box.signed_in == 0 and not Enquiry.objects.exists()


@pytest.mark.parametrize("ids", [None, [], "1", [True], ["1"], ["*"]])
def test_an_absent_or_invalid_allowlist_cannot_enable_a_saved_address(
    server, tournament, settings, ids, host_client
):
    box = server.box(ADDRESS, _mail())
    _reads(tournament)
    config = settings.ENQUIRY_MAILBOXES[ADDRESS]
    if ids is None:
        del config["tournament_ids"]
    else:
        config["tournament_ids"] = ids

    _fetch()

    assert box.signed_in == 0
    assert not Enquiry.objects.exists()
    url = reverse("tournament:mail_enquiry_mailbox", kwargs={"slug": tournament.slug})
    page = host_client.get(url)
    assert page.context["revoked"] and ADDRESS not in page.content.decode()


def test_a_different_tournament_cannot_choose_test_or_use_a_revoked_address(
    server, tournament, host_client, host
):
    box = server.box(ADDRESS, _mail(), readers=[TournamentFactory()])
    url = reverse("tournament:mail_enquiry_mailbox", kwargs={"slug": tournament.slug})
    assert ADDRESS not in host_client.get(url).content.decode()
    host_client.post(url, {"address": ADDRESS, "takes_unknown_senders": "on"})
    assert not EnquiryMailbox.objects.filter(tournament=tournament).exists()

    # Revocation must also apply to a selection made before the deployment changed.
    row = _reads(tournament, takes_unknown_senders=False)
    assert ADDRESS not in host_client.get(url).content.decode()
    host_client.post(url, {"address": ADDRESS, "takes_unknown_senders": "on"})
    row.refresh_from_db()
    assert not row.takes_unknown_senders
    host_client.post(url, {"action": "test"})
    _fetch()
    assert box.signed_in == 0 and not Enquiry.objects.exists()
    _answered(_asked(tournament), host)
    assert "Reply-To" not in mail.outbox[-1].extra_headers


def _everything_stored() -> str:
    rows = [*EnquiryMailbox.objects.all(), *Enquiry.objects.all(), *EnquiryMessage.objects.all()]
    return serializers.serialize("json", [*rows, *LogEntry.objects.all()])


def test_the_mailbox_password_is_nowhere_a_person_or_a_log_could_read_it(
    server, tournament, host_client, caplog
):
    """Not in the database, the activity log, the settings page and its form, the command's
    output or a log line: also when the mail server quotes it back in an error."""
    caplog.set_level(logging.DEBUG)
    url = reverse("tournament:mail_enquiry_mailbox", kwargs={"slug": tournament.slug})
    server.box(ADDRESS, _mail())
    for address, error in (
        ("second@example.org", imaplib.IMAP4.error),
        ("third@example.org", RuntimeError),
    ):
        other = TournamentFactory()
        _reads(other, address)
        server.box(address, readers=[other]).error = error(f"LOGIN {SECRET} failed")

    seen = [host_client.get(url).content.decode()]
    saved = host_client.post(url, {"address": ADDRESS, "takes_unknown_senders": "on"}, follow=True)
    seen.append(saved.content.decode())
    seen.append(host_client.post(url, {"action": "test"}, follow=True).content.decode())
    seen.append(_fetch())
    server.boxes[ADDRESS].error = imaplib.IMAP4.error(f"LOGIN {SECRET} failed")
    seen.append(host_client.post(url, {"action": "test"}, follow=True).content.decode())
    seen.append(_fetch())
    seen.append(host_client.get(url).content.decode())

    assert EnquiryMailbox.objects.get(tournament=tournament).address == ADDRESS
    assert "It holds 1 unread" in seen[2]
    assert "The test failed. The e-mail server refused the sign-in." in seen[4]
    assert "The e-mail server refused the sign-in." in seen[6]
    for text in (*seen, caplog.text, _everything_stored(), repr(accounts())):
        assert SECRET not in text
    assert "imap.example.org" not in seen[0]  # the page names the address only


def test_the_settings_page_offers_only_the_deployments_mailboxes(server, tournament, host_client):
    url = reverse("tournament:mail_enquiry_mailbox", kwargs={"slug": tournament.slug})
    server.box(ADDRESS)

    host_client.post(url, {"address": "someone@else.example", "takes_unknown_senders": "on"})

    assert not EnquiryMailbox.objects.filter(tournament=tournament).exists()
