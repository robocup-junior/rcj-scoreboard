"""Create a tournament from the create form: the one path of a region admin's own create and of an
approved organizer request."""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import NotificationSettings, Tournament, TournamentMembership
from core.scopes import tournaments_editable_by
from core.setup import wizard
from core.setup.apply_template import apply_template
from core.setup.copy_tournament import CopyReport, copy_setup


def create_tournament(form, host) -> tuple[Tournament | None, CopyReport | None]:
    """Save the valid ``form`` (``TournamentCreateForm``), make ``host`` (unless None) its Host,
    set it up from the template or the tournament it copies, and start the setup wizard.

    Returns the tournament and, for a copy, what was copied. The tournament is ``None``, with
    nothing written and an error on the form's slug, when a concurrent create took the slug:
    validate_unique catches the usual duplicate, but two creates can both pass it and race at
    the UNIQUE constraint.
    """
    try:
        with transaction.atomic():
            return _create(form, host)
    except IntegrityError:
        form.add_error(
            "slug", "A tournament with this slug was just created. Try a different slug."
        )
        return None, None


def _create(form, host) -> tuple[Tournament, CopyReport | None]:
    # Its built-in roles come with the row (``core.models``); the form stores its ticks.
    tournament = form.save()
    if host is not None:
        TournamentMembership.objects.create(
            user=host, tournament=tournament, role=TournamentMembership.Role.HOST
        )
    # Notifications and public follow are on for a new tournament. They only ever concern
    # published items, and the welcome mail waits for the first publish.
    NotificationSettings.objects.get_or_create(
        tournament=tournament,
        defaults={
            "enabled": True,
            "public_follow_enabled": True,
            "enabled_at": timezone.now(),
            "enabled_by": host,
        },
    )
    data, report = form.cleaned_data, None
    if data["copy_from"]:
        # A copy replaces the template.
        source = tournaments_editable_by(form._user).get(slug=data["copy_from"])
        report = copy_setup(source, tournament)
    elif data["start_from"]:
        apply_template(tournament, keep_hours=bool(data["day_starts_at"]))
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    wizard.go(tournament, wizard.Position("leagues"))
    return tournament, report
