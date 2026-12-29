"""The mails the venue requirements send: to a new editor, and to the editors whose own
numbers a changed line deleted.

A mail is saved with what caused it and goes out once that is stored (``claim`` and
``send_claimed`` of ``core.mail.volunteer_texts``); a failed send leaves its error on the mail
in the organizers' list of outgoing mail.
"""

from functools import partial

from django.db import transaction
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from core.locreq.models import ReqLine, ReqNode
from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose, claim, page_url, send_claimed, volunteer_mail

_PAGE = "tournament:locreq"


def _send(mail: OutboundEmail) -> None:
    if claim(mail):
        transaction.on_commit(partial(send_claimed, mail))


def editor_added(node: ReqNode, user) -> None:
    """Tell a new editor what they edit and where: the tournament's "role assigned" text, as a
    new organizer gets it, in the reader's language. The role's name stays as the pages of the
    venue requirements write it: they are not translated."""
    role = f"{node.editor_title} of {node.name}"
    _send(
        volunteer_mail(
            node.tournament,
            Purpose.ROLE_ASSIGNED,
            reader=user,
            applicant=user,
            role_names=lambda: role,
            page=_PAGE,
        )
    )


def numbers_deleted(line: ReqLine, was: str, told: dict, note: str, actor) -> None:
    """Tell each of ``told`` (``moves.told``) which of their own numbers went when ``actor``
    changed ``line`` from ``was``, with ``note``: why it was done."""
    tournament = line.node.tournament
    who = actor.get_full_name() or actor.email
    for user, lost in told.items():
        body = format_html(
            "<p>{} changed the line {} of {} in the venue requirements of {}.</p>"
            "<p>It was: {}.<br>It is now: {}.</p>"
            "<p>These own numbers no longer count for the line and were deleted:</p><ul>{}</ul>"
            "<p>The note {} wrote for you:</p><blockquote>{}</blockquote>"
            "<p>The venue requirements: {}</p>",
            who,
            line.item.name,
            line.node.name,
            tournament.name,
            was,
            f"{line.reach_label}, {line.counting}",
            format_html_join("", "<li>{}</li>", ((one.text,) for one in lost)),
            who,
            note,
            page_url(tournament, _PAGE),
        )
        _send(
            OutboundEmail(
                tournament=tournament,
                to_email=user.email,
                types=[OutboundEmail.Kind.COMPOSE],
                subject=f"{tournament.name}: own numbers deleted from the venue requirements"[:255],
                html_body=body,
                send_after=timezone.now(),
                status=OutboundEmail.Status.QUEUED,
            )
        )
