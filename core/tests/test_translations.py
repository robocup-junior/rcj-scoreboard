"""Languages: every text on a translated page is marked and translated, and visitors get the
language they chose (core/i18n)."""

import re

import polib
import pytest
from django.urls import reverse
from django.utils import translation

from core.i18n import catalogs, choice, scan
from core.i18n.views import ScriptCatalog
from core.tests.factories import UserFactory
from core.tests.volunteer_form_helpers import volunteer_url
from rcj_scoreboard.settings import LANGUAGES

LOGIN = "/accounts/login/"
GERMAN = {"HTTP_ACCEPT_LANGUAGE": "de-AT,de;q=0.9,en;q=0.5"}


def test_every_text_is_marked_and_translated(settings):
    settings.LANGUAGES = LANGUAGES
    found = scan.unmarked() + catalogs.check()
    assert not found, (
        "Mark the texts, run `manage.py translations update` and fill in locale/ "
        "(docs/TRANSLATING.md):\n" + "\n".join(found)
    )


@pytest.mark.parametrize(
    ("language", "rule"), [("fr", "(n > 1)"), ("pt-br", "(n > 1)"), ("de-formal", "(n != 1)")]
)
def test_a_new_file_gets_the_languages_plural_rule(language, rule):
    found = catalogs._new_file(language).metadata["Plural-Forms"]
    assert found == f"nplurals=2; plural={rule};"


@pytest.mark.parametrize("version, kept", [("new", True), ("old", False)])
def test_a_browser_keeps_only_the_script_texts_of_this_version(rf, monkeypatch, version, kept):
    monkeypatch.setattr(catalogs, "script_version", lambda language: "new")
    response = ScriptCatalog.as_view()(rf.get("/"), language="en", version=version)
    assert ("immutable" in response["Cache-Control"]) is kept
    assert ("no-store" in response["Cache-Control"]) is not kept


@pytest.mark.parametrize(
    "source",
    [
        "<p>Your nights</p>",
        '<input placeholder="Your name">',
        '<button data-confirm="Delete it?">x</button>',
        '{% include "a.html" with label="Save" %}',
        '{{ value|default:"Not given" }}',
        '<div translate="no">RCJ</div>Leftover text',
    ],
)
def test_the_scan_finds_unmarked_texts_in_templates(source):
    assert list(scan.template_texts(source))


@pytest.mark.parametrize(
    "source",
    [
        '<p>{% translate "Your nights" %}</p>',
        "{% blocktranslate %}<b>Your</b> nights{% endblocktranslate %}",
        '{% include "a.html" with label=_("Save") %}',
        '<p translate="no" title="Our name">The <br>Name</p>',
        "{# A comment #}<script>const label = 'Some text';</script>",
        '<a href="/x" class="Big" data-id="x7">&nbsp;&middot; 3</a>',
    ],
)
def test_the_scan_accepts_marked_texts_in_templates(source):
    assert not list(scan.template_texts(source))


def test_the_scan_reads_python_and_scripts():
    python = (
        '"""A docstring here."""\nx = f"Saved {n}"\ny = _("Saved")\nlogger.info("Went well")\n'
        'z = translation.gettext("Not found by collect")\n'
    )
    assert sorted(scan.python_texts(python)) == [(2, "Saved {}"), (5, "Not found by collect")]
    script = "// Some comment\na = 'Saved'; b = gettext('Saved' + ' twice'); c = ' your time';"
    assert [text for _, text in scan.script_texts(script)] == ["Saved", " your time"]
    # The pieces of a class are no text; what follows it on the line is.
    classes = "h('b', { class: 'a ' + (on ? ' sel' : ''), title: 'Your time' });\n"
    classes += "box.innerHTML = '<b class=\"a sel\">' + 'Your score' + '</b>';\n"
    assert [line for line, _ in scan.script_texts(classes)] == [1, 2]


def test_texts_are_collected_with_context_plural_and_note():
    source = '# Translators: a bed\nx = npgettext("bed", "One " "night", "%(n)s nights", n)\n'
    assert list(catalogs.collect(source, "a.py")) == [("bed", "One night", "%(n)s nights", "a bed")]
    assert not list(catalogs.collect("gettext(name)", "a.py"))
    with pytest.raises(catalogs.NotLiteral, match=r"a\.py:1"):
        list(catalogs.collect('gettext(f"Hi {name}")', "a.py"))


def _entry(msgid, msgstr="", **more):
    return polib.POEntry(msgid=msgid, msgstr=msgstr, occurrences=[("a.py", "")], **more)


def _messages(*entries):
    return {(entry.msgctxt, entry.msgid): entry for entry in entries}


def _catalog(*entries):
    catalog = polib.POFile()
    catalog.metadata = {"Plural-Forms": "nplurals=2; plural=(n != 1);"}
    catalog.extend(entries)
    return catalog


def test_a_changed_text_keeps_its_translation_as_a_proposal():
    old = _catalog(_entry("Save your answers", "Antworten speichern"), _entry("Gone", "Weg"))
    messages = _messages(_entry("Save your answers now"))
    (entry,) = catalogs.merge(old, messages)
    assert (entry.msgstr, entry.previous_msgid) == ("Antworten speichern", "Save your answers")
    assert entry.fuzzy and catalogs.is_agent_made(entry) and not catalogs.shown(entry)
    assert "the English changed" in next(catalogs.problems(_catalog(entry), messages, "de"))
    # Another run leaves the proposal as it is.
    (again,) = catalogs.merge(_catalog(entry), messages)
    assert again.fuzzy and again.previous_msgid == "Save your answers"


@pytest.mark.parametrize(
    ("entry", "wrong"),
    [
        (_entry("Hi %(name)s", "Hallo %(name)s"), False),
        (_entry("Hi %(name)s", "Hallo"), True),
        (_entry("Open ${url}", "Öffne {url}"), True),
        (_entry("%(done)s of 100%%", "%(done)s von 100%"), True),
        (_entry("Hi <b>you</b>", "Hallo <b>Du"), True),
        (
            _entry(
                "%(n)s night", msgid_plural="%(n)s nights", msgstr_plural={0: "Eine", 1: "%(n)s"}
            ),
            True,
        ),
        (
            _entry(
                "One night", msgid_plural="%(n)s nights", msgstr_plural={0: "%(n)s N", 1: "%(n)s N"}
            ),
            False,
        ),
        (
            _entry("One night", msgid_plural="%(n)s nights", msgstr_plural={0: "Eine", 1: "Viele"}),
            True,
        ),
    ],
)
def test_a_translation_keeps_placeholders_and_tags(entry, wrong):
    assert catalogs.lost_placeholders(entry) is wrong
    assert catalogs.shown(entry) is not wrong


def test_a_plural_form_the_file_leaves_out_is_missing(tmp_path):
    file = tmp_path / "django.po"
    texts = {"msgid_plural": "%(n)s nights", "msgstr_plural": {0: "%(n)s Nacht"}}
    file.write_text(str(_catalog(_entry("%(n)s night", **texts))), encoding="utf-8")
    (entry,) = catalogs.load(file)
    assert not catalogs.is_translated(entry)


def test_consent_texts_stay_english_until_a_person_approves_them():
    entry = _entry("I agree", "Ich stimme zu", msgctxt="consent", tcomment="agent-translated")
    assert not catalogs.shown(entry)
    assert not list(catalogs.problems(_catalog(entry), _messages(entry), "de"))
    entry.tcomment = ""
    assert catalogs.shown(entry)


def _write(root, locale, *entries):
    folder = root / locale / "LC_MESSAGES"
    folder.mkdir(parents=True)
    _catalog(*entries).save(str(folder / "django.po"))
    return folder / "django.mo"


FORMAL = catalogs.Variant("de", re.compile(r"\b(?:Du|Dein)\b"))


def test_a_second_form_of_a_language_takes_the_same_texts_from_the_first(tmp_path, monkeypatch):
    monkeypatch.setitem(catalogs.VARIANTS, "de-formal", FORMAL)
    _write(tmp_path, "de", _entry("Night", "Nacht"), _entry("Your bed", "Dein Bett"))
    built = _write(
        tmp_path,
        "de_Formal",
        _entry("Night", tcomment=catalogs.SAME),
        _entry("Your bed", "Ihr Bett"),
        _entry("Day"),
    )
    catalogs.compile_all(tmp_path)
    assert {e.msgid: e.msgstr for e in polib.mofile(str(built))} == {
        "Night": "Nacht",
        "Your bed": "Ihr Bett",
    }


def test_a_second_form_needs_its_own_text_where_the_first_does_not_fit():
    parent = _catalog(_entry("Night", "Nacht"), _entry("Your bed", "Dein Bett")), FORMAL.differs
    messages = _messages(_entry("Night"), _entry("Your bed"))

    def found(*entries):
        lines = catalogs.problems(_catalog(*entries), messages, "de-formal", parent)
        return [line.split(": ", 1)[1] for line in lines]

    night = _entry("Night", tcomment=catalogs.SAME)
    needed = ["needs its own wording: 'Your bed' (a.py)"]
    assert found(night, _entry("Your bed", tcomment=catalogs.SAME)) == needed
    assert found(night, _entry("Your bed", "Dein Bett")) == needed
    assert found(night, _entry("Your bed", "Ihr Bett")) == []
    assert found(_entry("Night"), _entry("Your bed", "Ihr Bett")) == [
        "not translated: 'Night' (a.py)"
    ]


@pytest.mark.django_db
def test_formal_german_on_a_page(client):
    client.post(reverse("core:set_language"), {"language": "de-formal", "next": LOGIN})
    page = client.get(LOGIN).content.decode()
    assert "Geben Sie Ihre E-Mail-Adresse ein." in page
    assert "Anmelden" in page  # the same in both forms
    assert "DE-FORMAL" not in page


@pytest.mark.django_db
def test_the_browser_language_is_offered_but_not_applied(client):
    html = client.get(LOGIN, **GERMAN).content.decode()
    assert '<html lang="en">' in html
    assert "Du kannst diese Seite auch auf Deutsch lesen." in html
    assert "language-offer" not in client.get(LOGIN).content.decode()


@pytest.mark.django_db
def test_a_visitor_chooses_a_language_and_the_account_remembers_it(client):
    response = client.post(reverse("core:set_language"), {"language": "de", "next": LOGIN})
    assert response.url == LOGIN
    page = client.get(LOGIN, **GERMAN)
    html = page.content.decode()
    assert '<html lang="de">' in html and "Anmeldelink schicken" in html
    assert "language-offer" not in html
    assert "Cookie" in page["Vary"]
    # A page that is not translated yet stays English as a whole.
    assert (
        '<html lang="en">' in client.get(reverse("referee_app_link", args=["x"])).content.decode()
    )
    assert translation.get_language() == "en"


@pytest.mark.django_db
def test_the_account_language_wins_over_the_cookie(client):
    user = UserFactory()
    client.force_login(user)
    client.post(reverse("core:set_language"), {"language": "de"})
    user.refresh_from_db()
    assert user.language == "de"
    client.cookies["django_language"] = "en"
    assert '<html lang="de">' in client.get(reverse("accounts:login_sent")).content.decode()


@pytest.mark.django_db
def test_with_one_language_nobody_is_asked_to_choose(client, settings, public_tournament):
    settings.LANGUAGES = [("en", "English")]
    client.force_login(UserFactory(language="de"))
    page = client.get(volunteer_url(public_tournament), **GERMAN).content.decode()
    assert '<html lang="en">' in page
    assert "language-menu" not in page and "language-offer" not in page


@pytest.mark.django_db
def test_staying_in_english_ends_the_offer(client):
    client.post(reverse("core:set_language"), {"language": "en"})
    assert "language-offer" not in client.get(LOGIN, **GERMAN).content.decode()


@pytest.mark.django_db
def test_signing_in_keeps_the_chosen_language_unless_the_account_has_one(rf):
    request = rf.get("/")
    request.COOKIES["django_language"] = "de"
    new, settled = UserFactory(), UserFactory(language="en")
    for user in (new, settled):
        choice.keep_on_account(request, user)
        user.refresh_from_db()
    assert (new.language, settled.language) == ("de", "en")


@pytest.mark.django_db
def test_unknown_languages_and_foreign_addresses_are_refused(client):
    url = reverse("core:set_language")
    assert client.post(url, {"language": "xx"}).status_code == 400
    assert client.post(url, {"language": "de", "next": "https://evil.example/"}).url == "/"


@pytest.mark.parametrize("language", ["de", "de-formal"])
def test_scripts_get_their_texts_in_the_chosen_language(client, language):
    version = catalogs.script_version(language)
    url = reverse("core:script_catalog", kwargs={"language": language, "version": version})
    response = client.get(url)
    assert "Navigationsmen" in response.content.decode()
    assert "immutable" in response["Cache-Control"]
    unknown = reverse("core:script_catalog", kwargs={"language": "xx", "version": version})
    assert client.get(unknown).status_code == 404


@pytest.mark.parametrize("language", ["de", "de-formal"])
def test_german_dates(language):
    from datetime import UTC, datetime

    from django.utils import formats

    moment = datetime(2026, 5, 3, 14, 5, tzinfo=UTC)
    with translation.override(language):
        assert formats.date_format(moment, "DATE_FORMAT") == "3. Mai 2026"
        assert formats.date_format(moment, "DATETIME_FORMAT") == "3. Mai 2026 14:05 UTC"
        assert formats.time_format(moment, "TIME_FORMAT") == "14:05 UTC"
        assert formats.get_format("DATE_INPUT_FORMATS")[0] == "%Y-%m-%d"


def _reviewed(english, was, forms, context=None, state="agent"):
    return {
        "domain": "django",
        "context": context,
        "english": english,
        "was": was,
        "state": state,
        "forms": forms,
    }


def test_a_second_form_gets_its_own_wording_in_a_review(tmp_path, monkeypatch):
    monkeypatch.setattr(catalogs, "folder", lambda language: tmp_path)
    _catalog(_entry("Send", tcomment=catalogs.SAME)).save(str(tmp_path / "django.po"))
    _catalog().save(str(tmp_path / "djangojs.po"))
    own = _reviewed(["Send"], [""], ["Abschicken"], state="same")
    assert catalogs.apply({"de": [own]}) == (1, [])


def test_reviewed_translations_are_taken_over(tmp_path, monkeypatch):
    monkeypatch.setattr(catalogs, "folder", lambda language: tmp_path)
    nights = _entry(
        "One night",
        msgid_plural="%(n)s nights",
        msgstr_plural={0: "", 1: ""},
        msgctxt="bed",
        tcomment=catalogs.AGENT_MARK,
    )
    saved = _entry("Saved {date}", "Alt {date}", flags=["fuzzy"], previous_msgid="Saved")
    saved.tcomment = f"Checked twice\n{catalogs.AGENT_MARK} on Monday"
    kept = _entry("Hello %(name)s", "Hallo %(name)s", tcomment=catalogs.AGENT_MARK)
    newer = _entry("Send", "Abschicken")
    again = _entry("Close", "Zumachen", flags=["fuzzy"], previous_msgid="Shut")
    done = _entry("Done", "Geschafft")
    _catalog(nights, saved, kept, newer, again, done).save(str(tmp_path / "django.po"))
    _catalog().save(str(tmp_path / "djangojs.po"))

    taken, refused = catalogs.apply(
        {
            "de": [
                _reviewed(
                    ["One night", "%(n)s nights"],
                    ["", ""],
                    ["Eine Nacht", "%(n)s Nächte"],
                    "bed",
                    "missing",
                ),
                _reviewed(
                    ["Saved {date}"], ["Alt {date}"], ["Gespeichert {date}"], state="changed"
                ),
                _reviewed(["Hello %(name)s"], ["Hallo %(name)s"], ["Hallo"]),
                _reviewed(["Hello there"], [""], ["Hallo Du"]),
                _reviewed(["One night"], [""], ["Nacht"], "bed"),
                _reviewed(["Send"], ["Senden"], ["Losschicken"]),
                _reviewed(["Send"], ["Abschicken"], [" "], state="reviewed"),
                # Reviewed while it was still a translation of the English before.
                _reviewed(["Close"], ["Zumachen"], ["Zumachen"]),
                # The same file a second time.
                _reviewed(["Done"], ["Fertig"], ["Geschafft"]),
            ],
            "xx": [],
        }
    )

    nights, saved, kept, newer, again, _done = catalogs.load(tmp_path / "django.po")
    assert nights.msgstr_plural == {0: "Eine Nacht", 1: "%(n)s Nächte"}
    assert (saved.msgstr, saved.fuzzy, saved.previous_msgid) == ("Gespeichert {date}", False, None)
    assert (nights.tcomment, saved.tcomment) == ("", "Checked twice")
    assert kept.msgstr == "Hallo %(name)s" and catalogs.is_agent_made(kept)
    assert newer.msgstr == "Abschicken" and again.fuzzy
    assert taken == 3
    assert [line.split(": ")[1] for line in refused] == [
        "placeholders or tags differ",
        "the English changed since",
        "the English changed since",
        "the translation changed since",
        "a form is missing",
        "the translation changed since",
        "not a language of the scoreboard",
    ]
