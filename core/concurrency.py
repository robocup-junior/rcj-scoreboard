"""Conflict detection for versions, timestamps and snapshots of editable fields.

Call inside the command's transaction, before any write. No new columns or presence tracking.
"""

import json

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import NON_FIELD_ERRORS
from django.db import connection
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

FORM_STALE = gettext_lazy(
    "Someone saved this page since you opened it. Reload to see their change, then make yours."
)


def token_for(obj):
    if hasattr(obj, "version"):
        return obj.version
    value = getattr(obj, "updated_at", None)
    return value.isoformat() if value else None


def _when(timestamp):
    minutes = max(0, int((timezone.now() - timestamp).total_seconds() // 60))
    if minutes == 0:
        return _("just now")
    return ngettext("%(count)s minute ago", "%(count)s minutes ago", minutes) % {"count": minutes}


def _sentence(obj):
    from auditlog.models import LogEntry

    entry = (
        LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(obj, for_concrete_model=False),
            object_pk=str(obj.pk),
        )
        .select_related("actor")
        .order_by("-timestamp", "-pk")
        .first()
    )
    label = getattr(obj, "name", None) or getattr(obj, "code", None) or str(obj)
    if entry:
        when = _when(entry.timestamp)
        if not entry.actor:
            return _("%(name)s was changed by someone %(when)s.") % {"name": label, "when": when}
        author = entry.actor.get_full_name() or str(entry.actor)
        return _("%(name)s was changed by %(author)s %(when)s.") % {
            "name": label,
            "author": author,
            "when": when,
        }
    return _("%(name)s changed since you loaded the page.") % {"name": label}


class Stale(Exception):
    """One or more items changed since the page was loaded; the message names every one."""

    def __init__(self, obj, *more):
        self.obj = obj
        self.objs = (obj, *more)
        super().__init__(" ".join([*map(_sentence, self.objs), _("Nothing was saved.")]))


def token_matches(current, posted):
    """HTML submits strings, JSON submits integers. Neither can omit a known token."""
    return current is None or (posted is not None and str(posted) == str(current))


def check_token(obj, token):
    if not token_matches(token_for(obj), token):
        raise Stale(obj)


def check_tokens(items):
    """Report all changed rows together, before writing any of them."""
    changed = [obj for obj, seen in items if not token_matches(token_for(obj), seen)]
    if changed:
        raise Stale(*changed)


def field_tokens(obj, values):
    """Key each digest to a field on this row. Never expose private values."""
    return {
        key: salted_hmac(
            f"form.{obj._meta.label}.{obj.pk}.{key}",
            json.dumps(value, sort_keys=True, default=str),
            algorithm="sha256",
        ).hexdigest()
        for key, value in values.items()
    }


def snapshot_token(obj, values):
    """One opaque token for an editor that saves a single combined payload."""
    return field_tokens(obj, {"snapshot": values})["snapshot"]


def page_submitted(data, name="token"):
    # Programmatic commands without a rendered page have no baseline. HTML
    # forms carry CSRF even on tabs opened before the guard was deployed.
    return name in data or "csrfmiddlewaretoken" in data


def posted_token_matches(current, data, name="token"):
    return not page_submitted(data, name) or token_matches(current, data.get(name))


class _TokenField(forms.CharField):
    def has_changed(self, initial, data):
        # A formset must not write an unchanged row just because it has a token.
        return False


class TokenFormMixin:
    """Check under the view's write lock, before ModelForm mutates its instance.

    Models without a version or timestamp supply the values the page can change,
    including related rows. Only keyed digests travel back to the browser.
    """

    token_field = "token"
    token_extra_fields = ()
    token_required = True
    use_version = True
    # Off for a form whose view compares single parts under its own lock (``posted_parts``).
    check_in_clean = True

    @property
    def stale(self):
        return self.has_error(NON_FIELD_ERRORS, "stale")

    def token_values(self, obj):
        """Extend this mapping when the edit also writes related rows."""
        values = {
            field.name: field.value_from_object(obj)
            for field in obj._meta.concrete_fields
            if field.name in self.fields or field.name in self.token_extra_fields
        }
        for field in obj._meta.many_to_many:
            if field.name in self.fields:
                values[field.name] = sorted(row.pk for row in field.value_from_object(obj))
        return values

    def _parts(self, obj):
        version = token_for(obj) if self.use_version else None
        if version is not None:
            return {"record": str(version)}
        return field_tokens(obj, self.token_values(obj))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None and not self.instance._state.adding:
            self.fields[self.token_field] = _TokenField(required=False, widget=forms.HiddenInput)
            # Wait for the subclass to finish setting up dynamic and permission-scoped fields.
            if not self.is_bound:
                self.fields[self.token_field].initial = self.initial_token

    def initial_token(self):
        return "|".join(self._parts(self.instance).values())

    def clean(self):
        cleaned = super().clean()
        if self.token_field not in self.fields or not self.check_in_clean:
            return cleaned
        if not self.token_required and not page_submitted(
            self.data, self.add_prefix(self.token_field)
        ):
            return cleaned
        rows = type(self.instance)._default_manager
        if connection.in_atomic_block:
            rows = rows.select_for_update(of=("self",))
        current = rows.filter(pk=self.instance.pk).first()
        if current is None:
            raise forms.ValidationError(FORM_STALE, code="stale")
        parts = self._parts(current)
        posted = self.posted_parts(parts)
        if posted is None:
            raise forms.ValidationError(_("Reload the page before saving this edit."), code="stale")
        changed = [key for key in parts if not token_matches(parts[key], posted[key])]
        if changed:
            message = (
                self.version_conflict(current)
                if self.use_version and token_for(current) is not None
                else self.conflict_message(current, changed)
            )
            raise forms.ValidationError(message, code="stale")
        return cleaned

    def posted_parts(self, parts):
        """The posted token keyed like ``parts`` (from ``_parts``); None when the page posted
        none it could have rendered."""
        posted = (self.cleaned_data.get(self.token_field) or "").split("|")
        if len(posted) != len(parts) or not all(posted):
            return None
        return dict(zip(parts, posted, strict=True))

    def version_conflict(self, current):
        return FORM_STALE

    @property
    def invalid_status(self):
        return 409 if self.stale else 400

    def last_edit(self, obj, changed):
        from auditlog.models import LogEntry

        entry = (
            LogEntry.objects.get_for_object(obj)
            .filter(action=LogEntry.Action.UPDATE)
            .select_related("actor")
            .first()
        )
        if entry and set(entry.changes).intersection(changed):
            return entry
        return None

    def conflict_message(self, obj, changed):
        labels = [key.replace("_", " ") for key in changed]
        message = _("Fields changed since you opened this page: %(fields)s.") % {
            "fields": ", ".join(labels)
        }
        entry = self.last_edit(obj, changed)
        if entry and entry.actor:
            author = entry.actor.get_full_name() or str(entry.actor)
            edit = _("Last recorded edit by %(author)s %(when)s.")
            message += " " + edit % {"author": author, "when": _when(entry.timestamp)}
        return message


class ModelForm(TokenFormMixin, forms.ModelForm):
    """The project default for user-editable records.

    Use field snapshots even on timestamped rows: queryset.update() bypasses auto_now,
    and a related row may change without touching the parent. Versioned commands
    (e.g. live score entry) use check_token under their existing write lock.
    """

    token_required = False
    use_version = False
