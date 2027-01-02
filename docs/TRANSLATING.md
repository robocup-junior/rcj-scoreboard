# Translating the scoreboard

English is written in the source. Other languages live in `locale/<language>/LC_MESSAGES/`:
`django.po` for pages, `djangojs.po` for scripts. A translation is live once its pull request is
merged and deployed.

## When you add or change a text

1. Mark it: `{% translate %}` or `{% blocktranslate %}` in a template, `gettext()` or
   `gettext_lazy()` in Python, `gettext()` in a script. Mark whole sentences with placeholders,
   never fragments that code joins together.
2. Run `python manage.py translations update`. New texts appear empty. A text whose English
   changed keeps its old translation, marked `fuzzy`, with the earlier English beside it.
3. Fill in the translations. Remove the `fuzzy` flag once a translation fits the new English. Put
   `# agent-translated` above every translation an agent wrote.
4. Run `python manage.py translations check`. `core/tests/test_translations.py` runs the same
   check: it fails for a missing or outdated translation and for a text nobody marked.

## When you write or review translations

Create a page that shows every text beside pictures of the places that use it:

```bash
uv run --group browser python scripts/translation_page
```

It writes `translations.html`, one file that opens without a server. It runs the test
suite without the browser tests and takes pictures of the pages it opens, which takes about half an
hour; the usual test run does nothing of this. A few of these tests fail only here, because they compare a text that
carries the invisible mark for the pictures; the page is still made. `--same-pictures` keeps the
pictures and only reads the translations again. The browser is installed once with
`uv run --group browser playwright install chromium`.

Texts that no test shows on a page, such as those of mails and of many script messages, have no
picture. The page lists them last, with their place in the code.

An agent looks at the pictures before it writes a translation: they are in
`.translation-page/pictures/`, and `index.json` there says where each text stands on them.

Texts with the same English stand together, also when only the case or the mark at the end differs.
One button confirms the whole group, another takes one translation for every text with exactly the
same English. A text that pages and scripts share is one text there and has one translation: `update`
copies it to the other file, and `check` reports a difference.

Mark the same English with the same words again rather than a variant of it. Give it a context only
if its meaning differs, such as "Open" for a state and for a button.

Send `translations.html` to the reviewers. They need only this file and a browser. They confirm
or correct translations, download `translations.json` and send it back to you. A corrected text
is in the download only after they pressed "Use my text". Then put the file on a branch and open
a pull request:

```bash
git switch main
git pull
git switch -c i18n/reviewed
python manage.py translations apply translations.json
python manage.py translations check
git commit -m "docs(i18n): reviewed translations" locale
git push -u origin i18n/reviewed
gh pr create
```

`apply` writes the reviewed texts and removes their `# agent-translated` lines. It refuses a text
that lost a placeholder such as `{date}`, and one whose English or translation changed after the
page was made. It lists each refused text and leaves its translation as it was: create a new page
to have those reviewed again.

Without the page, a person who reviewed a translation removes its `# agent-translated` line.
A text with the context `consent` is shown in English until that line is gone. Give it only to
the privacy notice and what somebody agrees to, to what personal data is kept, deleted or shared,
and to the record of opened mails. Labels, and hints about who reads a field, are ordinary texts.

## What is translated

Every page opens in the browser's language until the visitor chooses one. A new page needs only
marked texts: `check` looks through all templates, Python files and scripts, and names the texts
that nobody marked.

These stay in English for everyone:

- exported files, printed sheets and answers to other programs: `ENGLISH_VIEWS` in
  `core/i18n/pages.py` lists their addresses;
- what is stored: the activity log's field names and values, reasons kept with an entry, the names
  of roles and field types. A page may show a stored name through a translated label, as
  `shown_role_name` in `core/people/names.py` does;
- names that people typed.

End a line whose text is not for a page with `# not translated` (`// not translated` in a script),
and say why when it is not obvious. In a template, `translate="no"` on an element marks a name or a
code, never a label. Files whose texts reach no page are in `UNCHECKED` in `core/i18n/pages.py`.

## When you add a language

1. Add it to `LANGUAGES` in `rcj_scoreboard/settings.py`, named in its own words.
2. Give it date formats in `rcj_scoreboard/formats/<language>/formats.py` (copy `de`). Texts with
   the context `date format` are formats too, for Django's `date` filter: change the order and the
   marks, and keep the month as a name and the zone (`T`).
3. Run `python manage.py translations update` and translate the new files.

## German

"Deutsch (Du)" (`de`) is informal, with a capital: Du, Dir, Dich, Dein. There is no formal form.
Names of stages and leagues stay as they are.

| English | German |
|---|---|
| organizers | Organisationsteam |
| volunteer | Volunteer |
| referee (person, activity) | Schiedsrichter*in, pfeifen |
| judge, committee | Jury, Komitee |
| Document reviewer, Robot inspector, Interviewer | Dokumentenbewertung, Roboterinspektion, Interviews |
| application | Bewerbung |
| request | Anfrage |
| registration (RoboCup, Cvent) | Registrierung; "Anmeldung" is the sign-in |
| join link, join code | Beitrittslink, Beitrittscode |
| proof of travel | Reisenachweis |
| hold (after an approval) | Wartefrist |
| approvers | Genehmigende |
| waiting list | Warteliste |
| stage, knockout | Phase, K.-o.-Runde |
| standings; final ranking | Tabelle; Endplatzierung |
| cut line, qualified | Qualifikationsgrenze, qualifiziert |
| Advance | Weiterkommen; the button: Teams übernehmen |
| scoring graph | Punktegraph |
| fixtures, schedule | Spielplan, Zeitplan |
| run (Rescue) | Lauf |
| Cabinet | Dateiablage |
| display, TV | Anzeige, Fernseher |
| privacy notice | Datenschutzhinweis |
| deadline (documents) | Deadline |
| dashboard | Dashboard |
| Lack of Progress (LoP), Rescue Kits, Linear, Floating | as in the English rulebook |
| unpublish | Veröffentlichung aufheben |
| visa letter | Einladungsschreiben (Visum) |
| staff | Mitwirkende |

## Mails to volunteers

The standard texts are in `VOLUNTEER_DEFAULTS` (`core/mail/texts.py`) and are translated like any
other text; keep the `${…}` placeholders and the HTML tags. A tournament that changed a text
translates it itself, under Messages, Templates. After changing the English of a standard text,
tournaments that saved the earlier wording keep it as their own text and it no longer comes
translated.
