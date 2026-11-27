"""``{% team_reach team %}``: the "Reach team" details for staff (#384).

Renders nothing unless the page's ``caps`` hold ``teams.reach.view``. List pages call
``core.teams.reach.attach_reach`` first so rows do not query one by one.
"""

from django import template

from core.roles import Cap
from core.teams.reach import reach_contacts

register = template.Library()


@register.inclusion_tag("team/_reach.html", takes_context=True)
def team_reach(context, team):
    if team is None or Cap.TEAMS_REACH_VIEW not in (context.get("caps") or ()):
        return {"team": team, "contacts": []}
    return {"team": team, "contacts": reach_contacts(team)}
