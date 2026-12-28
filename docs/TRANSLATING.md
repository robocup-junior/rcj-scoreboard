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

It writes `translations.html`, one file that opens without a server. It runs the tests that open
the translated pages and takes the pictures from them, which takes some minutes; the usual test
run does nothing of this. A few of these tests fail only here, because they compare a text that
carries the invisible mark for the pictures; the page is still made. `--same-pictures` keeps the
pictures and only reads the translations again. The browser is installed once with
`uv run --group browser playwright install chromium`.

Texts that no test shows on a page, such as those of mails and of many script messages, have no
picture. The page lists them last, with their place in the code.

An agent looks at the pictures before it writes a translation: they are in
`.translation-page/pictures/`, and `index.json` there says where each text stands on them.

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
Privacy and consent texts (context `consent`) are shown in English until that line is gone.

## When you translate another page

Mark its texts, then add its view, template, Python and script files to `core/i18n/pages.py`.
Pages that are not listed there are shown in English as a whole, dates included.

A view in `FOLLOW_BROWSER` opens in the browser's language until the visitor chooses one. Put views
there that people mostly read. Pages whose form is an application, such as the sign-up, only offer
the browser's language.

## When you add a language

1. Add it to `LANGUAGES` in `rcj_scoreboard/settings.py`, named in its own words.
2. Give it date formats in `rcj_scoreboard/formats/<language>/formats.py` (copy `de`). Texts with
   the context `date format` are formats too, for Django's `date` filter: change the order and the
   marks, and keep the month as a name and the zone (`T`).
3. Run `python manage.py translations update` and translate the new files.

A second form of a language, such as a formal one, also goes into `VARIANTS` in
`core/i18n/catalogs.py`, with the words it never uses. Its files hold only the texts that read
differently. Leave a text that reads the same empty and write `# same-as-parent` above it: it is
taken from the first form, and follows its corrections. The check finds a text that uses a word of
the other form, but not every one: an imperative like "Wähl" has no such word.

Readers of one form get the texts an organizer wrote in the other, before those in the
tournament's main language.

## German

"Deutsch (Du)" (`de`) is informal, with a capital: Du, Dir, Dich, Dein. "Deutsch (Sie)"
(`de-formal`) is its formal form. Names of stages and leagues stay as they are.

| English | German |
|---|---|
| organizers | Organisationsteam |
| volunteer | Volunteer |
| referee (person, activity) | Schiedsrichter*in, pfeifen |
| judge, committee | Jury, Komitee |
| Document reviewer, Robot inspector, Interviewer | Dokumentenprüfung, Roboterinspektion, Interviews |
| application | Bewerbung |
| request | Anfrage |
| registration (RoboCup, Cvent) | Registrierung; "Anmeldung" is the sign-in |
| join link, join code | Beitrittslink, Beitrittscode |
| proof of travel | Reisenachweis |
| privacy notice | Datenschutzhinweis |

## Mails to volunteers

The standard texts are in `VOLUNTEER_DEFAULTS` (`core/mail/texts.py`) and are translated like any
other text; keep the `${…}` placeholders and the HTML tags. A tournament that changed a text
translates it itself, under Messages, Templates. After changing the English of a standard text,
tournaments that saved the earlier wording keep it as their own text and it no longer comes
translated.
