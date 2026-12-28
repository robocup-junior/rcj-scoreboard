"""The translations of a form's texts: one field for each text in each of the tournament's other
languages (``core.i18n.content``), drawn by ``templates/_translations.html``."""

import copy
from dataclasses import dataclass

from django import forms
from django.conf import settings
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.forms.utils import pretty_name

from core.concurrency import FORM_STALE
from core.i18n import content
from core.richtext import sanitize_host_html

#: What a translation's box takes over from the box of the main text.
_KEPT_ATTRS = {"rows", "data-rich-text"}


@dataclass(frozen=True)
class Text:
    """One text a form can translate: its ``field`` in ``core.i18n.content`` and how it is
    edited. ``slug`` names it in the posted data."""

    slug: str
    field: str
    label: str
    max_length: int | None
    widget: forms.Widget


class TranslationsMixin:
    """For a form that edits texts of one object. The form calls :meth:`add_translations` once its
    own fields are final; a model form then saves them with the object, any other form reads them
    from :meth:`merged_translations`.
    """

    #: The model fields that can be translated; one the form does not have is left out.
    translated_fields = ("name", "description")
    token_extra_fields = ("translations",)
    _languages: list[str] | tuple = ()  # none before add_translations

    def add_translations(self, tournament, obj=None) -> None:
        """``obj``: what the texts belong to; default: the model form's instance."""
        self._translated = obj if obj is not None else self.instance
        self._languages = content.other_languages(tournament)
        self._main_language = content.main_language(tournament)
        self._texts = self.texts_to_translate()
        for language in self._languages:
            for text in self._texts:
                self._add_translation(language, text)

    def texts_to_translate(self) -> list[Text]:
        return [
            Text(
                slug=name,
                field=name,
                label=str(self.fields[name].label or pretty_name(name)),
                max_length=self.fields[name].max_length,
                widget=self.fields[name].widget,
            )
            for name in self.translated_fields
            if name in self.fields
        ]

    def built_in_translation(self, _field: str, _language: str) -> str:
        """What the app itself shows for a text nobody translated, or ""."""
        return ""

    def _add_translation(self, language: str, text: Text) -> None:
        stored = content.entry(self._translated, language, text.field)
        widget = copy.deepcopy(text.widget)
        widget.attrs = {
            **{key: value for key, value in widget.attrs.items() if key in _KEPT_ATTRS},
            "lang": language,
            "placeholder": self.built_in_translation(text.field, language),
        }
        field = forms.CharField(
            label=text.label,
            required=False,
            max_length=text.max_length,
            initial=stored.get("text", ""),
            widget=widget,
        )
        self._add(f"tr_{language}_{text.slug}", field)
        if stored and not content.is_current(self._translated, language, text.field):
            still_fits = forms.BooleanField(label="This translation still fits", required=False)
            self._add(f"fits_{language}_{text.slug}", still_fits)

    def _add(self, name: str, field: forms.Field) -> None:
        field.is_translation = True  # the form's page draws these apart from the rest
        self.fields[name] = field

    def clean(self):
        cleaned = super().clean()
        # A page from before a language left the tournament's settings: its text would be lost.
        start = self.add_prefix("tr_")
        posted = {key[len(start) :].split("_")[0] for key in self.data if key.startswith(start)}
        dropped = [
            code
            for code, _name in settings.LANGUAGES
            if code in posted and code not in self._languages
        ]
        if dropped:
            self.add_error(None, ValidationError(FORM_STALE, code="stale"))
        for language in dropped:  # the page that refuses the save shows what they typed
            for text in self._texts:
                self._add_translation(language, text)
        self._languages = [*self._languages, *dropped]
        return cleaned

    def merged_translations(self, obj=None) -> dict:
        """The translations to store with ``obj``, whose own texts are already the new ones.

        A translation nobody touched keeps the main text it was made from, so it is out of date
        once that changes. A language the page did not have (added since) keeps its texts."""
        obj = obj if obj is not None else self._translated
        merged = copy.deepcopy(obj.translations)
        for language in self._languages:
            for text in self._texts:
                name = f"tr_{language}_{text.slug}"
                field = self.stored_field(text.field)
                if field is None or self.add_prefix(name) not in self.data:
                    continue
                stored, new = content.entry(obj, language, field), self.cleaned_data[name]
                source = content.main_text(obj, field)
                fits = self.cleaned_data.get(f"fits_{language}_{text.slug}")
                if stored and not fits and content.same_text(stored["text"], new):
                    source = stored["source"]
                content.put(merged, language, field, new, source)
        return merged

    def stored_field(self, field: str) -> str | None:
        """Where a text is stored after the save, or None when it is gone."""
        return field

    def save(self, *args, **kwargs):
        if self._languages:
            self.instance.translations = self.merged_translations()
        return super().save(*args, **kwargs)

    def clean_translated_html(self, cleaned: dict, field: str) -> None:
        """Clean the translations of ``field`` as the main text is cleaned."""
        for language in self._languages:
            name = f"tr_{language}_{field}"
            if name in cleaned:
                cleaned[name] = sanitize_host_html(cleaned[name])

    def translation_errors(self) -> list[str]:
        """What is wrong with the translations, for a view that shows errors as messages."""
        names = dict(settings.LANGUAGES)
        stale = [FORM_STALE] if self.has_error(NON_FIELD_ERRORS, "stale") else []
        return stale + [
            f"{names[language]}, {text.label}: {error}"
            for language in self._languages
            for text in self._texts
            for error in self.errors.get(f"tr_{language}_{text.slug}", ())
        ]

    @property
    def main_language_name(self) -> str:
        return dict(settings.LANGUAGES)[self._main_language]

    @property
    def translation_languages(self) -> list[dict]:
        """What ``_translations.html`` shows: per language its fields and whether any text is
        missing or out of date. A new object has no missing translations yet."""
        names = dict(settings.LANGUAGES)
        out = []
        for language in self._languages:
            rows = [self._row(language, text) for text in self._texts]
            out.append(
                {
                    "code": language,
                    "name": names[language],
                    "rows": rows,
                    "missing": any(row["missing"] for row in rows),
                    "outdated": any(row["outdated"] for row in rows),
                    "errors": any(row["field"].errors for row in rows),
                }
            )
        return out

    def _row(self, language: str, text: Text) -> dict:
        stored = content.entry(self._translated, language, text.field)
        outdated = f"fits_{language}_{text.slug}"
        return {
            "field": self[f"tr_{language}_{text.slug}"],
            "missing": bool(self._translated.pk)
            and not stored
            and bool(content.main_text(self._translated, text.field))
            and not self.built_in_translation(text.field, language),
            "outdated": self[outdated] if outdated in self.fields else None,
            "source": stored.get("source", ""),
        }
