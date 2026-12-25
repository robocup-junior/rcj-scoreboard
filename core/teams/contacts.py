"""Private contact import helpers shared by CSV preview and confirmation."""

import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models.functions import Upper
from django.utils.timezone import now

from core.affiliation import clean_name, name_key
from core.models import Team, TeamContact, normalize_discord, normalize_phone

# A domain has none of these characters, so the first one after it ends the address
# ("a@x.org/b@x.org", "a@x.org!"); in front of a word the quotes and separators are not part of it.
_ADDRESS_END_RE = re.compile(r"(@[\w.-]+)[!#$%&'*+/=?^`{|}~]+")
_ADDRESS_START_RE = re.compile(r"(?<![\w.!#$%&'*+/=?^`{|}~@-])['*/`{|]+")
# Never validate a substring cut from a longer address (including Unicode);
# a sentence-ending period after the address is fine.
_EMAIL_RE = re.compile(
    r"(?<![\w.!#$%&'*+/=?^`{|}~@-])"
    r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w.-]+\.[a-zA-Z]{2,}"
    r"(?![\w!#$%&'*+/=?^`{|}~@-]|\.[\w.!#$%&'*+/=?^`{|}~@-])"
)


def _addresses(text: str) -> list[str]:
    text = _ADDRESS_START_RE.sub(" ", _ADDRESS_END_RE.sub(r"\1 ", text))
    return _EMAIL_RE.findall(text)


def legacy_contacts(mentor_email, mentor_name="", members=""):
    """Extract addresses only. Keep the original member text for host reference."""
    candidates = [(mentor_email.strip(), mentor_name, TeamContact.Kind.MENTOR)]
    candidates.extend((email, "", TeamContact.Kind.MEMBER) for email in _addresses(members))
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


def _or_list(items) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def _kind_rank(key: str) -> int:
    return 0 if key == "mentor" else 1 if key == "member" else 2


def clean_contact(kind, name, email, discord="", phone="", consent="", keep="", kinds=None):
    """One imported contact; errors name the field (``email: ...``).

    Discord, phone and the two flags are optional cells. A key is in the result only when
    its cell had a value, so a blank cell can carry the stored value over on re-import.
    A handle or phone needs ``consent`` = yes; ``keep`` = yes needs it too.
    ``kinds`` are the keys of the tournament's contact kinds (default: mentor and member).
    """
    kind = kind.strip().lower()
    kinds = tuple(kinds or TeamContact.Kind.values)
    if kind not in kinds:
        raise ValidationError(f"choose {_or_list(sorted(kinds, key=_kind_rank))}.")
    contact = TeamContact(
        kind=kind,
        name=clean_name(name),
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
    the team's contacts are replaced; blank cells carry them over, unless the name changed.
    Consent given in the file is recorded as ``csv_import`` by ``importer``, unless the contact already had it.
    """
    old = old or {}
    if "name" in old and clean_name(old["name"]) != contact["name"]:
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


REPLACE, ADD, CHANGE, SKIP = "replace", "add", "change", "skip"


def import_decisions(stored: list[dict], contacts: list[dict]) -> list[dict]:
    """The stored contacts whose consent the import would drop, each with the host's options.

    ``stored`` holds a team's contacts (``email``, ``name``, ``consent_at``); ``contacts`` is
    the file's list for the team. The compare is exact, so every entry here is a contact that loses its consent and details unless the host picks another way:

    * ``name``: the same address under another name. Replace (the default), change (it is the
      same person: keep the record and its consent, take the new name) or skip (leave the
      stored record, ignore the line).
    * ``email``: the file has a contact with the stored name under another address. Replace,
      add as new (keep the stored record and add the line), change (keep the record and its
      consent, take the new address) or skip.
    * ``removed``: nothing in the file matches. Replace (the default: the record goes) or
      skip (keep it).

    Every entry's default is ``replace``.
    """
    by_email = {c["email"]: c for c in contacts}
    stored_emails = {s["email"] for s in stored}
    claimed: set[str] = set()
    found = []
    for old in stored:
        if not old.get("consent_at"):
            continue
        entry = {"stored_email": old["email"], "stored_name": old["name"]}
        incoming = by_email.get(old["email"])
        if incoming is not None:
            if incoming["name"] == clean_name(old["name"]) or incoming.get("consent") is False:
                continue  # unchanged, or consent withdrawn in the file itself
            entry |= {
                "kind": "name",
                "incoming_email": incoming["email"],
                "incoming_name": incoming["name"],
                "choices": [REPLACE, CHANGE, SKIP],
            }
        else:
            twin = next(
                (
                    c
                    for c in contacts
                    if name_key(c["name"])
                    and name_key(c["name"]) == name_key(old["name"])
                    and c["email"] not in stored_emails
                    and c["email"] not in claimed
                ),
                None,
            )
            if twin is None:
                entry |= {"kind": "removed", "choices": [REPLACE, SKIP]}
            else:
                claimed.add(twin["email"])
                entry |= {
                    "kind": "email",
                    "incoming_email": twin["email"],
                    "incoming_name": twin["name"],
                    "choices": [REPLACE, ADD, CHANGE, SKIP],
                }
        found.append(entry)
    return found


def decision_labels(decision: dict) -> dict[str, str]:
    """Each option's effect, in words, so no choice replaces data without saying what."""
    old = f"{decision['stored_name'] or decision['stored_email']} <{decision['stored_email']}>"
    new = (
        f"{decision.get('incoming_name') or decision.get('incoming_email', '')} "
        f"<{decision.get('incoming_email', '')}>"
    )
    lost = "its consent, Discord handle and phone are deleted"
    if decision["kind"] == "removed":
        return {
            REPLACE: f"Remove {old}: {lost}",
            SKIP: f"Keep {old} unchanged",
        }
    labels = {
        REPLACE: f"Replace {old} with {new}: {lost}; {new} starts with no consent",
        CHANGE: f"Change {old} into {new}: consent and details are kept",
        SKIP: f"Skip {new}: keep {old} unchanged",
    }
    if decision["kind"] == "email":
        labels[ADD] = f"Add {new} as a new record: {old} stays as it is"
    return labels


def apply_decisions(contacts: list[dict], carried: dict, decisions: list[dict], chosen: list[str]):
    """Resolve ``decisions`` (with the host's ``chosen`` option for each) against the file.

    Returns ``(contacts, olds, keep)``: the contacts to write, the stored record each one
    carries over from (by email), and the stored emails that stay untouched. Every other stored
    contact is deleted.
    """
    contacts = [dict(c) for c in contacts]
    olds = dict(carried)
    keep: set[str] = set()
    for decision, choice in zip(decisions, chosen, strict=True):
        if choice not in decision["choices"]:
            continue
        stored_email = decision["stored_email"]
        current = carried.get(stored_email)
        if current is None or current["name"] != decision["stored_name"]:
            raise ValidationError("A contact changed after preview; please re-upload your CSV.")
        incoming_email = decision.get("incoming_email")
        if choice == SKIP:
            keep.add(stored_email)
            contacts = [c for c in contacts if c["email"] != incoming_email]
        elif choice == ADD:
            keep.add(stored_email)
            olds.pop(incoming_email, None)
        elif choice == CHANGE:
            record = dict(carried[stored_email])
            record["name"] = decision["incoming_name"]
            olds[incoming_email] = record
    return contacts, olds, keep


def parse_contact_lines(text, kinds=None):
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
            contact = clean_contact(*parts, kinds=kinds)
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


def linked_team_ids(users, team_ids) -> dict[int, set[int]]:
    """``{user pk: {team pk}}``: the teams of ``team_ids`` each of ``users`` is a contact of, by
    the rule of ``linked_teams``, in one query."""
    user_of = {u.email.upper(): u.pk for u in users if u.is_authenticated and u.is_active}
    linked: dict[int, set[int]] = {}
    for email, team_id in (
        TeamContact.objects.annotate(key=Upper("email"))
        .filter(key__in=user_of, team_id__in=team_ids)
        .values_list("key", "team_id")
    ):
        linked.setdefault(user_of[email], set()).add(team_id)
    return linked
