"""Private contact import helpers shared by CSV preview and confirmation."""

import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from core.models import Team, TeamContact

# Never validate a substring cut from a longer address (including Unicode);
# a sentence-ending period after the address is fine.
_EMAIL_RE = re.compile(
    r"(?<![\w.!#$%&'*+/=?^`{|}~@-])"
    r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w.-]+\.[a-zA-Z]{2,}"
    r"(?![\w!#$%&'*+/=?^`{|}~@-]|\.[\w.!#$%&'*+/=?^`{|}~@-])"
)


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


MAX_CONTACTS = 100


def clean_contact(kind, name, email):
    """One imported contact; errors name the field (``email: ...``)."""
    kind = kind.strip().lower()
    if kind not in TeamContact.Kind.values:
        raise ValidationError("choose mentor or member.")
    contact = TeamContact(kind=kind, name=name.strip(), email=email.strip().lower())
    try:
        contact.full_clean(exclude=["team"], validate_unique=False, validate_constraints=False)
    except ValidationError as exc:
        problems = (f"{key}: {msg}" for key, msgs in exc.message_dict.items() for msg in msgs)
        raise ValidationError("; ".join(problems)) from exc
    return {"email": contact.email, "name": contact.name, "kind": contact.kind}


def parse_contact_lines(text):
    """CSV contacts cell: one ``kind | optional name | email`` row per line."""
    contacts = []
    seen = set()
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("|")
        if len(parts) != 3:
            raise ValidationError(f"Contact line {number}: use kind | name | email.")
        try:
            contact = clean_contact(*parts)
        except ValidationError as exc:
            raise ValidationError(f"Contact line {number}: {exc.messages[0]}") from exc
        if contact["email"] in seen:
            raise ValidationError(f"Contact line {number}: duplicate email {contact['email']}.")
        contacts.append(contact)
        seen.add(contact["email"])
    if len(contacts) > MAX_CONTACTS:
        raise ValidationError(f"At most {MAX_CONTACTS} contacts per team.")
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
