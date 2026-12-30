"""Who appoints the organizers (the execs of an international event): the admins above the
tournament. An international event belongs to the region Global, so its region admins appoint the
execs; a standard event's region admins appoint its organizers; a site admin does both."""

from core.scopes import is_admin_of


def may_appoint(user, tournament) -> bool:
    return is_admin_of(user, tournament.region)
