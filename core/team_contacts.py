"""Private contact import helpers shared by CSV preview and confirmation."""

import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.timezone import now

from core.models import Team, TeamContact, normalize_discord, normalize_phone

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


MAX_CONTACTS = 100


_YES = frozenset({"yes", "y", "true", "1", "x"})
_NO = frozenset({"no", "n", "false", "0"})


def parse_flag(value: str, label: str) -> bool | None:
    """A yes/no cell: ``None`` when blank (leave the stored value alone)."""
    value = (value or "").strip().lower()
    if not value:
        return None
    if value in _YES:
        return True
    if value in _NO:
        return False
    raise ValidationError(f"{label}: use yes or no.")


def clean_contact(kind, name, email, discord="", phone="", consent="", keep=""):
    """One imported contact; errors name the field (``email: ...``).

    Discord, phone and the two flags are optional cells. A key is in the result only when
    its cell had a value, so a blank cell can carry the stored value over on re-import.
    A handle or phone needs ``consent`` = yes (#384); ``keep`` = yes needs it too.
    """
    kind = kind.strip().lower()
    if kind not in TeamContact.Kind.values:
        raise ValidationError("choose mentor or member.")
    contact = TeamContact(
        kind=kind,
        name=name.strip(),
        email=email.strip().lower(),
        discord_handle=normalize_discord(discord),
        phone=normalize_phone(phone),
    )
    consent_flag = parse_flag(consent, "contact_consent")
    keep_flag = parse_flag(keep, "contact_keep")
    if (contact.discord_handle or contact.phone) and consent_flag is not True:
        raise ValidationError("a Discord handle or phone needs contact_consent = yes.")
    if keep_flag and consent_flag is not True:
        raise ValidationError("contact_keep = yes needs contact_consent = yes.")
    contact.consent_at = now() if consent_flag else None  # checked above; stored later
    try:
        contact.full_clean(
            exclude=["team", "consent_at"], validate_unique=False, validate_constraints=False
        )
    except ValidationError as exc:
        problems = (f"{key}: {msg}" for key, msgs in exc.message_dict.items() for msg in msgs)
        raise ValidationError("; ".join(problems)) from exc
    result = {"email": contact.email, "name": contact.name, "kind": contact.kind}
    if contact.discord_handle:
        result["discord_handle"] = contact.discord_handle
    if contact.phone:
        result["phone"] = contact.phone
    if consent_flag is not None:
        result["consent"] = consent_flag
    if keep_flag is not None:
        result["keep_after_archive"] = keep_flag
    return result


def contact_fields(contact: dict, old: dict | None, importer) -> dict:
    """The ``TeamContact`` field values to store for imported ``contact``.

    ``old`` is the same address's stored name, messaging and consent fields, snapshotted before
    the team's contacts are replaced; blank cells carry them over, unless the name changed. Consent given in the
    file is recorded as ``csv_import`` by ``importer``, unless the contact already had it.
    """
    old = old or {}
    if "name" in old and old["name"] != contact["name"]:
        # The same address under another name is another person (the form's rule): the old
        # consent, keep flag and details do not carry over. Consent in the file still counts.
        old = {}
    fields = {"email": contact["email"], "name": contact["name"], "kind": contact["kind"]}
    consent = contact.get("consent")
    if consent is False:
        return fields  # consent withdrawn: nothing stays, whatever the old row held
    fields["discord_handle"] = contact.get("discord_handle") or old.get("discord_handle", "")
    fields["phone"] = contact.get("phone") or old.get("phone", "")
    keep = contact.get("keep_after_archive")
    fields["keep_after_archive"] = old.get("keep_after_archive", False) if keep is None else keep
    if old.get("consent_at"):
        for key in ("consent_at", "consent_by_id", "consent_source"):
            fields[key] = old[key]
    elif consent:
        fields.update(
            consent_at=now(),
            consent_by=importer,
            consent_source=TeamContact.ConsentSource.CSV_IMPORT,
        )
    else:  # nothing consented to: nothing to carry over either
        fields.update(discord_handle="", phone="", keep_after_archive=False)
    return fields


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
