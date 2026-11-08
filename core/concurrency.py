"""Minimum conflict detection: existing match versions, otherwise last-saved timestamps.

Call inside the command's transaction, before any write. No new columns or presence tracking.
"""

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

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
    """Opt in on ModelForms; compare a fresh instance, never the form's cached object."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["token"] = forms.CharField(required=False, widget=forms.HiddenInput)
        if self.instance.pk:
            self.initial["token"] = token_for(self.instance)

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk:
            current = type(self.instance)._default_manager.get(pk=self.instance.pk)
            try:
                check_token(current, cleaned.get("token"))
            except Stale as exc:
                raise forms.ValidationError(FORM_STALE) from exc
        return cleaned
