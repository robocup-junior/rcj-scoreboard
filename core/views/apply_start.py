"""Where a signed-out visitor starts to volunteer. Either way they get an account and a profile.

The page leads to signing in first: they get a sign-in link, fill in their profile once
(``core.views.profile``) and then a short application. The other way (``?form=1``) is the whole
form at once: the link they get afterwards confirms their address, makes the account and sends the
application (``core.views.apply_confirm``).
"""

from django.shortcuts import render

from core.i18n import content
from core.people.applications import applications_closed
from core.views.apply_confirm import form_url


def start_page(request, tournament, *, join_link=None):
    page = form_url(tournament, join_link)
    introduction = tournament.form_texts.filter(key="introduction").first()
    return render(
        request,
        "accounts/apply_start.html",
        {
            # Not ``tournament``: a join code may open a private one (``JoinView``).
            "join_tournament": tournament,
            "next_url": page,
            "form_first_url": f"{page}?form=1",
            "introduction": content.shown(introduction, "text", tournament) if introduction else "",
            "past_closing": applications_closed(tournament),
        },
    )
