"""Private contact import helpers shared by CSV preview and confirmation."""

import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from core.models import Team, TeamContact

_EMAIL_RE = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w.-]+\.[a-zA-Z]{2,}")


def legacy_contacts(mentor_email, mentor_name="", members=""):
    """Extract addresses only. Keep the original member text for host reference."""
    candidates = [(mentor_email.strip(), mentor_name, TeamContact.Kind.MENTOR)]
    candidates.extend((email, "", TeamContact.Kind.MEMBER) for email in _EMAIL_RE.findall(members))
    seen = set()
    contacts = []
    max_length = TeamContact._meta.get_field("email").max_length
    for email, name, kind in candidates:
        email = email.lower()
        if not email or len(email) > max_length or email in seen:
            continue
        try:
            validate_email(email)
        except ValidationError:
            continue
        contacts.append({"email": email, "name": name, "kind": kind})
        seen.add(email)
    return contacts


def parse_contact_lines(text):
    """CSV contacts cell: one ``kind | optional name | email`` row per line."""
    contacts = []
    seen = set()
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 3:
            raise ValidationError(f"Contact line {number}: use kind | name | email.")
        kind, name, email = parts
        if kind.lower() not in TeamContact.Kind.values:
            raise ValidationError(f"Contact line {number}: choose mentor or member.")
        contact = TeamContact(kind=kind.lower(), name=name, email=email.lower())
        try:
            contact.full_clean(exclude=["team"], validate_unique=False, validate_constraints=False)
        except ValidationError as exc:
            problems = (f"{key}: {msg}" for key, msgs in exc.message_dict.items() for msg in msgs)
            raise ValidationError(f"Contact line {number}: {'; '.join(problems)}") from exc
        if contact.email in seen:
            raise ValidationError(f"Contact line {number}: duplicate email {contact.email}.")
        contacts.append({"email": contact.email, "name": name, "kind": contact.kind})
        seen.add(contact.email)
    if len(contacts) > 100:
        raise ValidationError("At most 100 contacts per team.")
    return contacts


def linked_teams(user):
    """Re-query on each request so removing an address revokes access immediately."""
    if not user.is_authenticated or not user.is_active:
        return Team.objects.none()
    return (
        Team.objects.filter(contacts__email__iexact=user.email)
        .select_related("league__tournament")
        .distinct()
    )
