"""The one draft a region's bylaws may have, and proposing it to the board."""

from django.utils import timezone

from regional.ballot import service
from regional.bylaws import template
from regional.models import BylawsVersion, Election, Region

OPEN_PROPOSAL = (
    "Another change to the bylaws is still waiting for the Board's vote. "
    "Propose yours once that motion is closed."
)
NOTHING_CHANGES = "Nothing changes compared with the bylaws in force."


def draft_of(region: Region, lock: bool = False) -> BylawsVersion | None:
    """The region's draft; with ``lock``, locked for the transaction that writes it."""
    rows = region.bylaws.filter(state=BylawsVersion.State.DRAFT)
    return (rows.select_for_update() if lock else rows).first()


def new_draft(region: Region, user) -> BylawsVersion:
    """A draft copied from the version in force, not saved yet."""
    settings, version = template.in_force(region)
    last = region.bylaws.order_by("-number").values_list("number", flat=True).first()
    return BylawsVersion(
        region=region,
        number=(last or 0) + 1,
        state=BylawsVersion.State.DRAFT,
        proposed_by=user,
        settings=settings,
        items=version.items if version else [],
        rules=version.rules if version else {},
        custom_text=version.custom_text if version else "",
        changed_clauses=version.changed_clauses if version else [],
    )


def changes(draft: BylawsVersion) -> list[str]:
    """What the draft changes compared with the bylaws in force."""
    _settings, version = template.in_force(draft.region)
    return template.changes(draft.region, version, draft)


def bar(draft: BylawsVersion) -> tuple[str, str] | None:
    """Why the draft cannot be proposed now, as ``(code, sentence)``; None when it can."""
    if draft.region.bylaws.filter(state=BylawsVersion.State.PROPOSED).exists():
        return "open", OPEN_PROPOSAL
    if not changes(draft):
        return "unchanged", NOTHING_CHANGES
    return None


def propose(draft: BylawsVersion, user) -> Election:
    """Turn the saved, locked draft into a proposal and call the motion that decides it.
    Raises ``service.Refused``; call it inside a transaction."""
    refused = bar(draft)
    if refused:
        raise service.Refused(refused[1])
    lines = "\n".join(f"- {line}" for line in changes(draft))
    text = "\n\n".join(part for part in (draft.reason, f"What changes:\n{lines}") if part)
    draft.state = BylawsVersion.State.PROPOSED
    draft.proposed_by = user
    # The history shows when a version was proposed, not when its draft was started.
    draft.created_at = timezone.now()
    draft.text = template.render(draft.region, draft.settings, items=draft.items)
    # The region's leagues and name may have changed since the draft was saved.
    draft.changed_clauses = (
        template.changed_clauses(draft.region, draft.settings, draft.custom_text)
        if draft.custom_text
        else []
    )
    draft.save()
    return service.call_motion(
        draft.region,
        title=f"Adopt bylaws version {draft.number}",
        text=text,
        user=user,
        bylaws=draft,
    )
