"""Conflict detection for versions, timestamps and snapshots of editable fields.

Call inside the command's transaction, before any write. No new columns or presence tracking.
"""

import json

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import NON_FIELD_ERRORS
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone
from django.utils.crypto import salted_hmac

FORM_STALE = (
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
        return "just now"
    return "1 minute ago" if minutes == 1 else f"{minutes} minutes ago"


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
        author = entry.actor.get_full_name() or str(entry.actor) if entry.actor else "someone"
        return f"{label} was changed by {author} {_when(entry.timestamp)}."
    return f"{label} changed since you loaded the page."


class Stale(Exception):
    """One or more items changed since the page was loaded; the message names every one."""

    def __init__(self, obj, *more):
        self.obj = obj
        self.objs = (obj, *more)
        super().__init__(" ".join([*map(_sentence, self.objs), "Nothing was saved."]))


def check_token(obj, token):
    current = token_for(obj)
    if current is not None and (token is None or str(token) != str(current)):
        raise Stale(obj)


class TokenFormMixin:
    """Check under the view's write lock, before ModelForm mutates its instance.

    Models without a version or timestamp supply the values the page can change,
    including related rows. Only keyed digests travel back to the browser.
    """

    @property
    def stale(self):
        return self.has_error(NON_FIELD_ERRORS, "stale")

    def token_values(self, obj):
        """Extend this mapping when the edit also writes related rows."""
        return {
            field.name: field.value_from_object(obj)
            for field in obj._meta.concrete_fields
            if field.name in self.fields
        }

    def _parts(self, obj):
        version = token_for(obj)
        if version is not None:
            return {"record": str(version)}
        return {
            key: salted_hmac(
                f"form.{obj._meta.label}.{obj.pk}.{key}",
                json.dumps(value, cls=DjangoJSONEncoder, sort_keys=True),
                algorithm="sha256",
            ).hexdigest()
            for key, value in self.token_values(obj).items()
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["token"] = forms.CharField(required=False, widget=forms.HiddenInput)
            # Never refresh the token on a failed submission, even for an unrelated error.
            if not self.is_bound:
                self.initial["token"] = "|".join(self._parts(self.instance).values())

    def clean(self):
        cleaned = super().clean()
        if not self.instance.pk:
            return cleaned
        current = type(self.instance)._default_manager.get(pk=self.instance.pk)
        parts = self._parts(current)
        posted = cleaned.get("token", "").split("|")
        if len(posted) != len(parts) or not all(posted):
            raise forms.ValidationError("Reload the page before saving this edit.", code="stale")
        changed = [key for key, seen in zip(parts, posted, strict=True) if parts[key] != seen]
        if changed:
            message = (
                FORM_STALE
                if token_for(current) is not None
                else self.conflict_message(current, changed)
            )
            raise forms.ValidationError(message, code="stale")
        return cleaned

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
        message = f"Fields changed since you opened this page: {', '.join(labels)}."
        entry = self.last_edit(obj, changed)
        if entry and entry.actor:
            author = entry.actor.get_full_name() or str(entry.actor)
            message += f" Last recorded edit by {author} {_when(entry.timestamp)}."
        return message
