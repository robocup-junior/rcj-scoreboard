"""Where a signed-out visitor starts to volunteer: with an account, or without one.

An account is the way the page leads to: they get a sign-in link, fill in their profile once
(``core.views.profile``) and then a short application. The other way (``?guest=1``) is the whole
form, for one tournament, with no account behind it (``core.views.apply_confirm``).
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
            "guest_url": None if join_link and join_link.approves_at_once else f"{page}?guest=1",
            "introduction": content.shown(introduction, "text", tournament) if introduction else "",
            "past_closing": applications_closed(tournament),
        },
    )
