"""Joining a tournament: join codes, join links and volunteer requests."""

import re
import secrets

from django.db import IntegrityError, models, transaction
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from core.models.league import League
from core.models.tournament import Tournament
from core.models.users import User

# No 0/O, 1/I/L: the code is read off a screen or a printed QR caption and typed in.
JOIN_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
JOIN_CODE_LENGTH = 8
_JOIN_CODE_RE = re.compile(rf"[{JOIN_CODE_ALPHABET}]{{{JOIN_CODE_LENGTH}}}")
_JOIN_CODE_ATTEMPTS = 5


def generate_join_code() -> str:
    return "".join(secrets.choice(JOIN_CODE_ALPHABET) for _i in range(JOIN_CODE_LENGTH))


def normalize_join_code(raw) -> str | None:
    """Uppercase ``raw`` and drop spaces and dashes; None unless it is then a well-formed code."""
    code = re.sub(r"[\s-]", "", raw or "").upper()
    return code if _JOIN_CODE_RE.fullmatch(code) else None


class JoinLink(models.Model):
    """One of a tournament's join links (R16): a code for ``/join/<code>/``, a label, preset roles.

    Joining through a link makes a volunteer request that people who may decide requests approve
    (the approver's grant cap applies, Q11a). ``roles`` only pre-ticks the roles on that
    request. Only a link a host marked ``auto_approve`` skips the approval: the joiner becomes a
    referee and gets the preset roles at once, which is why it is off by default.
    """

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="join_links")
    label = models.CharField(
        max_length=100,
        help_text='Tells the links apart, e.g. "Referees" or "Volunteers Saturday".',  # not translated
    )
    #: The texts in the tournament's other languages (core.i18n.content).
    translations = models.JSONField(default=dict, db_default={}, blank=True)
    code = models.CharField(max_length=JOIN_CODE_LENGTH, unique=True, editable=False)
    roles = models.ManyToManyField(
        "core.Role",
        blank=True,
        related_name="join_links",
        help_text="The roles pre-ticked when the request is approved. "  # not translated
        "Never includes host.",
    )
    seed_discipline = models.CharField(max_length=16, blank=True, default="", editable=False)
    auto_approve = models.BooleanField(
        _("Auto-approve"),
        default=False,
        help_text=(
            "Risky: anyone who opens this link is added at once, "  # not translated
            "with the roles above and no "
            "approval, so anyone the link reaches gets them. Leave it off unless the link is "
            "only shared with people you already trust."
        ),
    )
    active = models.BooleanField(
        default=True,
        help_text="Off: the link and its QR code stop working.",  # not translated
    )
    revoked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Set when the code was deactivated for good; "  # not translated
        "the code is kept for the audit.",
    )
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.label} ({self.tournament})"

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def approves_at_once(self) -> bool:
        """Auto-approve counts only for a link that gives roles: one with no roles always waits."""
        return bool(self.auto_approve and self.roles.all())

    @property
    def gives_referee(self) -> bool:
        """The organizer ticked the Referee role on this link: approving at
        once makes the joiner a referee (Ruling AT). Without it they are approved without it."""
        return any(role.is_referee for role in self.roles.all())

    @property
    def join_disciplines(self) -> list[str]:
        """Disciplines represented by preset roles or a roleless default link."""
        from core.people.join_links import discipline_label

        roles = self.roles.all()
        sports = {role.sport for role in roles if role.sport}
        if not roles:
            if self.seed_discipline:
                sports = {self.seed_discipline}
            else:
                sports = {
                    value
                    for value, _label in League.Type.choices
                    if self.label == discipline_label(value)
                }
        return [value for value, _label in League.Type.choices if value in sports]

    @property
    def enlists_referee(self) -> bool:
        """Whether joining through this link makes a Referee row (VA-04). Referees are a Soccer
        model, so a link for another kind of league does not: one whose roles are all Rescue or
        OnStage roles, or a roleless Rescue or OnStage default link. Roles take precedence;
        otherwise use the saved default discipline, then the legacy label fallback."""
        from core.people.join_links import discipline_label

        roles = self.roles.all()
        if roles:
            return any(role.sport == League.Type.SOCCER for role in roles)
        if self.seed_discipline:
            return self.seed_discipline == League.Type.SOCCER
        others = (v for v, _label in League.Type.choices if v != League.Type.SOCCER)
        return self.label not in {discipline_label(v) for v in others}

    @classmethod
    def create_for(cls, tournament, *, roles=(), **fields) -> JoinLink:
        """A new link with a fresh unused code, presetting ``roles``."""
        fields.setdefault("label", "Referees")  # not translated
        for _attempt in range(_JOIN_CODE_ATTEMPTS):
            try:
                # Savepoint: a clash must not break a caller's surrounding transaction.
                with transaction.atomic():
                    link = cls.objects.create(
                        tournament=tournament, code=generate_join_code(), **fields
                    )
            except IntegrityError:
                continue
            link.roles.set(roles)
            return link
        raise IntegrityError("Could not draw an unused join code.")  # not translated

    def deactivate(self) -> None:
        """Stop the link and its QR code for good (the code is kept for the audit). Only
        :meth:`recreate` makes a link of this label work again, under a fresh code."""
        self.active = False
        self.revoked_at = now()
        self.save(update_fields=["active", "revoked_at"])

    def recreate(self) -> str:
        """A fresh code on a deactivated link; the link is on again."""
        for _attempt in range(_JOIN_CODE_ATTEMPTS):
            self.code = generate_join_code()
            self.active = True
            self.revoked_at = None
            try:
                with transaction.atomic():
                    self.save(update_fields=["code", "active", "revoked_at"])
            except IntegrityError:
                continue
            return self.code
        raise IntegrityError("Could not draw an unused join code.")  # not translated
