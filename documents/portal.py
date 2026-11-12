"""Where a team's portal lives."""


def portal_url(team) -> str:
    """The portal home of ``team``: a path from the site root, no token. A team contact opens it
    signed in; staff open it with View as team."""
    return f"/t/{team.league.tournament.slug}/team/{team.pk}/"
