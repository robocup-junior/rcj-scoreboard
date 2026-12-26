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
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.enquiries import imap, inbound, service
from core.enquiries.mailboxes import accounts
from core.enquiries.models import Enquiry, EnquiryMailbox, EnquiryMessage
from core.mail.models import OutboundEmail
from core.notifications import outbox
from core.tests.factories import TournamentFactory, make_applicant
from tests.audit_guard import unlogged_writes
from tests.helpers import make_caller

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


def test_an_email_becomes_an_enquiry_of_its_text_and_is_stored_once(
    server, tournament, host_client
):
    """One fetch of a mailbox holding every shape of e-mail: an unknown sender (a general
    enquiry that gets no answer), a volunteer's address, an HTML-only e-mail with attachments,
    one with both text and HTML, a very long one, and one without a sender address."""
    row = _reads(tournament)
    person = make_applicant(tournament=tournament, email="ada@example.org")
    earlier = _asked(tournament, person=person)
    box = server.box(
        ADDRESS,
        _mail(),
        _mail("Ada <ADA@example.org>", "Volunteer"),
        _mail(
            subject="Html",
            text=None,
            html="<p>Hello <b>there</b></p><script>alert(1)</script><img src=x onerror=alert(2)>",
            attachments=2,
        ),
        _mail(subject="Both", text="The <i>text</i> part", html="<p>The web part</p>"),
        _mail(subject="Long", text="word " * 10_000),
        _mail(sender="nobody", subject="Nobody"),
    )
    sent = len(mail.outbox)

    out = _fetch()

    assert out == f"{ADDRESS}: 5 stored; 1 set aside\n"
    assert len(mail.outbox) == sent, "the command answers nobody"
    enquiry = Enquiry.objects.get(subject="Parking", source=Enquiry.Source.EMAIL)
    assert (enquiry.tournament, enquiry.source) == (tournament, Enquiry.Source.EMAIL)
    assert (enquiry.from_name, enquiry.from_email) == ("Sam Stranger", "sam@elsewhere.example")
    assert enquiry.category == Enquiry.Category.GENERAL
    assert enquiry.unknown_sender
    assert enquiry.awaits_staff
    assert enquiry.messages.get().body == "Where do I park?"

    new = Enquiry.objects.get(subject="Volunteer")
    assert new.person == person
    assert not new.unknown_sender
    assert earlier.messages.count() == 1

    message = Enquiry.objects.get(subject="Html").messages.get()
    assert (message.body, message.attachments_dropped) == ("Hello there", 2)
    detail = "tournament:mail_enquiry_detail"
    page = host_client.get(
        reverse(detail, kwargs={"slug": tournament.slug, "pk": message.enquiry_id})
    ).content.decode()
    assert "2 attachments not kept" in page
    both = Enquiry.objects.get(subject="Both")
    assert both.messages.get().body == "The <i>text</i> part"
    page = host_client.get(
        reverse(detail, kwargs={"slug": tournament.slug, "pk": both.pk})
    ).content.decode()
    assert "The &lt;i&gt;text&lt;/i&gt; part" in page
    long = Enquiry.objects.get(subject="Long").messages.get().body
    assert len(long) < service.MAX_BODY + 100
    assert long.endswith("[The message was longer. The rest was not kept.]")

    assert not Enquiry.objects.filter(subject="Nobody").exists()
    assert (box.unread(), box.flagged) == (["6"], {"6"})
    row.refresh_from_db()
    assert (row.set_aside, row.set_aside_reason) == (1, "The e-mail names no sender address.")

    box.read.clear()  # a run that stopped before the mail server heard "read"
    assert _fetch().startswith(f"{ADDRESS}: 0 stored")
    assert Enquiry.objects.count() == 6
    assert EnquiryMessage.objects.count() == 6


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


def _forged(enquiry, ours):
    return f"<enquiry.{enquiry.pk}.AAAAAAAAAAAA.{'0' * 40}@example.org>"


def _tampered(enquiry, ours):
    """A real signature of ours, moved to another enquiry's number."""
    return ours.replace(f"<enquiry.{enquiry.pk}.", f"<enquiry.{enquiry.pk - 1}.")


def test_an_answer_lands_on_its_enquiry_by_our_signed_message_id_only_and_replies_thread(
    server, tournament, host, host_client, settings
):
    """One mailbox with an answer to our reply (from another address, under another subject: only
    the signed Message-ID counts) and three e-mails that only claim to answer: a forged id, our
    signature moved to another enquiry's number, no id. None of those writes into an enquiry."""
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"
    _reads(tournament)
    server.box(ADDRESS)
    first = _asked(tournament)
    enquiry = _asked(tournament)
    service.deliver_reply(service.queue_reply(enquiry, host, "Behind the hall.", resolve=True))
    ours = mail.outbox[-1].extra_headers["Message-ID"]
    claims = [
        ("Forged.", _forged(enquiry, ours)),
        ("Tampered.", _tampered(enquiry, ours)),
        ("No header.", ""),
    ]
    raws = {
        body: _mail("Ada <ada@example.org>", "Re: Parking", body, answers=answers)
        for body, answers in claims
    }
    server.box(
        ADDRESS,
        _mail("Ada <ada@work.example>", "Thanks!", "And where is the entrance?", answers=ours),
        *raws.values(),
    )

    _fetch()

    enquiry.refresh_from_db()
    assert [m.kind for m in enquiry.messages.all()] == ["in", "out", "in"]
    assert enquiry.messages.last().body == "And where is the entrance?"
    assert enquiry.messages.last().from_email == "ada@work.example"
    assert (enquiry.status, enquiry.awaits_staff) == (Enquiry.Status.OPEN, True)
    assert first.messages.count() == 1
    opened = Enquiry.objects.exclude(pk__in=[first.pk, enquiry.pk])
    assert sorted(e.messages.get().body for e in opened) == sorted(raws)

    # The next reply is threaded below the asker's last e-mail.
    unsigned = opened.get(messages__body="No header.")
    theirs = unsigned.messages.get().message_id
    assert theirs.encode() in raws["No header."]
    service.deliver_reply(service.queue_reply(unsigned, host, "Behind the hall."))
    assert mail.outbox[-1].extra_headers["In-Reply-To"] == theirs

    # A reply sent again from Outgoing keeps its thread id, and the answer joins.
    third = _asked(tournament)
    before = _answered(third, host)
    row = third.messages.last().outbound
    with unlogged_writes("test data: the reply waits in Outgoing messages again"):
        OutboundEmail.objects.filter(pk=row.pk).update(
            status=OutboundEmail.Status.QUEUED,
            send_after=timezone.now() + datetime.timedelta(hours=1),
        )
    sent = len(mail.outbox)
    url = reverse("tournament:mail_outgoing_action", kwargs={"slug": tournament.slug})
    host_client.post(url, {"row": f"mail-{row.pk}", "do": "send_now"})
    outbox.drain()
    assert len(mail.outbox) == sent + 1
    again = mail.outbox[-1].extra_headers
    assert (again["Message-ID"], again["Reply-To"]) == (before, ADDRESS)
    server.box(ADDRESS, _mail(text="And the entrance?", answers=again["Message-ID"]))
    _fetch()
    assert [m.kind for m in third.messages.all()] == ["in", "out", "in"]


@pytest.mark.sweep
def test_a_shared_mailbox_gives_mail_to_the_tournament_it_belongs_to(server, tournament, host):
    """Tournaments that name one address read it once. An unknown sender goes to the tournament
    that takes them (the later one when both or neither does: an e-mail is never dropped); a
    volunteer and a signed answer to their own; only approved readers receive mail."""

    def pair(address, *flags):
        """Two tournaments, the second later, reading `address`; returns them."""
        first = TournamentFactory(start_date=tournament.start_date)
        later = TournamentFactory(start_date=tournament.start_date + datetime.timedelta(days=90))
        for one, takes in zip((first, later), flags, strict=True):
            _reads(one, address, takes_unknown_senders=takes)
        return first, later

    cases = [((True, False), 0), ((True, True), 1), ((False, False), 1)]
    placed = []
    for number, (takers, goes_to) in enumerate(cases):
        address = f"unknown{number}@example.org"
        readers = pair(address, *takers)
        box = server.box(address, _mail(subject=f"Case {number}"), readers=readers)
        placed.append((number, readers[goes_to], box))

    here, later = pair("own@example.org", False, True)
    volunteer = make_applicant(tournament=here, email="vera@example.org")
    asked_here = _asked(here)
    server.box("own@example.org", readers=(here, later))
    ours = _answered(asked_here, host)
    own = server.box(
        "own@example.org",
        _mail("Vera <vera@example.org>", "Shift", "Can I swap my shift?"),
        _mail("Ada <ada@example.org>", "Re: Parking", "Thanks.", answers=ours),
        readers=(here, later),
    )

    # A signed answer cannot be rerouted when a mailbox changes hands.
    old, new = pair("moved@example.org", True, True)
    server.box("moved@example.org", readers=(old, new))
    asked_old = _asked(old)
    moved_ours = _answered(asked_old, host)
    moved = server.box("moved@example.org", _mail(answers=moved_ours), readers=[new])

    # Only approved readers: this row names a mailbox of which only `reader` is approved.
    reader, stale_reader = pair("approved@example.org", False, True)
    stale = EnquiryMailbox.objects.get(tournament=stale_reader)
    make_applicant(tournament=stale_reader, email="sam@elsewhere.example")
    server.box("approved@example.org", _mail(), _mail("New <new@example.org>"), readers=[reader])

    _fetch()

    for number, wanted, box in placed:
        assert Enquiry.objects.get(subject=f"Case {number}").tournament == wanted, number
        assert box.signed_in == 1, "read once, not once per tournament"
    swap = Enquiry.objects.get(subject="Shift")
    assert (swap.tournament, swap.person) == (here, volunteer)
    assert asked_here.messages.count() == 3
    assert not Enquiry.objects.filter(tournament=later).exists()
    assert own.signed_in == 1
    assert asked_old.messages.count() == 2
    assert not Enquiry.objects.filter(tournament=new).exists()
    assert moved.unread() == ["1"] and moved.flagged == {"1"}
    assert Enquiry.objects.filter(tournament=reader).count() == 2
    stale.refresh_from_db()
    assert stale.last_checked_at is None


@pytest.mark.sweep
def test_a_failing_mailbox_does_not_stop_the_next_and_a_poison_mail_is_set_aside(
    server, tournament, host_client, monkeypatch
):
    """Sign-in and read errors are noted per mailbox without the secret; an e-mail that cannot
    be stored is set aside, counted, not tried again, and the one behind it is stored."""
    errors = [
        (imaplib.IMAP4.error(f"[AUTHENTICATIONFAILED] {SECRET}"), "refused the sign-in"),
        (OSError(f"timed out after sending {SECRET}"), "refused the sign-in"),
        (RuntimeError(f"unexpected: {SECRET}"), "could not be read"),
    ]
    broken = []
    for number, (error, said) in enumerate(errors):
        address = f"broken{number}@example.org"
        row = _reads(TournamentFactory(), address)
        server.box(address, _mail(), readers=[row.tournament]).error = error
        broken.append((row, address, said))
    other = TournamentFactory()
    working = _reads(other, "working@example.org")
    server.box("working@example.org", _mail(), readers=[other])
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

    assert Enquiry.objects.filter(tournament=other).count() == 1
    for row, address, said in broken:
        row.refresh_from_db()
        assert said in row.last_error and SECRET not in row.last_error, address
        assert said in first, address
        assert row.last_checked_at is not None
    working.refresh_from_db()
    assert (working.last_error, working.last_fetched) == ("", 1)
    second = _fetch()
    assert Enquiry.objects.get(tournament=tournament).subject == "Parking"
    assert tried.count(poison) == 1
    assert (box.unread(), box.flagged) == (["1"], {"1"})  # still in the mailbox, unread
    assert f"{ADDRESS}: 1 stored; 1 set aside\n" in first
    assert f"{ADDRESS}: 0 stored; 1 set aside\n" in second
    url = reverse("tournament:mail_enquiry_mailbox", kwargs={"slug": tournament.slug})
    page = host_client.get(url).content.decode()
    assert "1 e-mail could not be processed." in page
    assert "The e-mail could not be stored (ValueError)." in page
    assert SECRET not in page + first + second

    box.flagged.clear()  # a person removes the flag in a mail program
    cannot_store.clear()
    for _, address, _ in broken:
        server.boxes[address].error = None
    assert f"{ADDRESS}: 1 stored\n" in _fetch()
    assert "could not be processed" not in host_client.get(url).content.decode()
    for row, address, _ in broken:
        row.refresh_from_db()
        assert (row.last_error, row.last_fetched) == ("", 1), address  # the next run tried again


def test_the_mailbox_page_names_only_the_other_readers_the_caller_may_see(server, tournament, host):
    """A shared mailbox: a public tournament is named, a private one the caller has no link to
    is only counted."""
    public = TournamentFactory(name="Open Cup", is_public=True)
    hidden = TournamentFactory(name="Secret Cup", is_public=False)
    for one in (tournament, public, hidden):
        _reads(one, ADDRESS)
    server.box(ADDRESS, readers=(tournament, public, hidden))
    client = Client()
    client.force_login(host)

    page = client.get(reverse("tournament:mail_enquiry_mailbox", args=[tournament.slug]))

    html = page.content.decode()
    assert "Open Cup" in html and "Secret Cup" not in html
    assert [row.tournament for row in page.context["shared"]] == [public]
    assert page.context["shared_hidden"] == 1


def _with_allowlist(server, settings, address, ids):
    """A mailbox of ``address`` that one tournament reads, whose allowlist is made ``ids`` (None:
    absent); returns the fake box and that tournament's settings page."""
    reader = TournamentFactory()
    _reads(reader, address)
    box = server.box(address, _mail(), readers=[reader])
    config = settings.ENQUIRY_MAILBOXES[address]
    if ids is None:
        del config["tournament_ids"]
    else:
        config["tournament_ids"] = ids
    client = Client()
    client.force_login(make_caller("host", reader))
    return box, client.get(reverse("tournament:mail_enquiry_mailbox", args=[reader.slug]))


@pytest.mark.sweep
@pytest.mark.parametrize("ids", [[], "1", [True], ["1"]])
def test_an_invalid_allowlist_never_enables_a_saved_address(server, settings, ids):
    box, page = _with_allowlist(server, settings, ADDRESS, ids)

    _fetch()

    assert box.signed_in == 0
    assert not Enquiry.objects.exists()
    assert page.context["revoked"] and ADDRESS not in page.content.decode()


def test_a_mailbox_the_deployment_does_not_offer_this_tournament_is_never_read(
    server, tournament, host_client, host, settings
):
    """Archived tournaments, an empty address, a missing or invalid allowlist, another
    tournament's mailbox, and a selection made before the deployment changed its list: none is
    signed in to, none stores mail, none is offered on the settings page."""
    boxes = {}
    archived = TournamentFactory()
    _reads(archived, "archived@example.org")
    boxes["archived"] = server.box("archived@example.org", _mail(), readers=[archived])
    with unlogged_writes("test data: archive the tournament"):
        type(archived).objects.filter(pk=archived.pk).update(
            is_archived=True, archived_at=timezone.now()
        )
    _reads(TournamentFactory(), "")
    boxes["empty"] = server.box("", _mail())

    url = reverse("tournament:mail_enquiry_mailbox", kwargs={"slug": tournament.slug})
    revoked_pages = []
    for number, ids in enumerate([None, ["*"]]):  # the other shapes are in the sweep test below
        address = f"list{number}@example.org"
        box, page = _with_allowlist(server, settings, address, ids)
        boxes[address] = box
        revoked_pages.append((address, page))

    # This tournament cannot choose, test or use another tournament's address.
    boxes["foreign"] = server.box(ADDRESS, _mail(), readers=[TournamentFactory()])
    assert ADDRESS not in host_client.get(url).content.decode()
    host_client.post(url, {"address": ADDRESS, "takes_unknown_senders": "on"})
    host_client.post(url, {"address": "someone@else.example", "takes_unknown_senders": "on"})
    assert not EnquiryMailbox.objects.filter(tournament=tournament).exists()
    # Revocation also applies to a selection made before the deployment changed.
    row = _reads(tournament, takes_unknown_senders=False)
    assert ADDRESS not in host_client.get(url).content.decode()
    host_client.post(url, {"address": ADDRESS, "takes_unknown_senders": "on"})
    row.refresh_from_db()
    assert not row.takes_unknown_senders
    host_client.post(url, {"action": "test"})

    out = _fetch()

    assert out == ""
    assert all(box.signed_in == 0 for box in boxes.values()), boxes
    assert not Enquiry.objects.exists()
    for address, page in revoked_pages:
        assert page.context["revoked"] and address not in page.content.decode(), address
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
