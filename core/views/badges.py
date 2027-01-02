"""Printed name badges, built from the same authorized rows as Teams and Everyone, plus the
tournament's other badges; rendered to one PDF on the server (``core.badges.pdf``)."""

from dataclasses import dataclass

from django.db.models import Q
from django.http import HttpResponse, HttpResponseBadRequest
from django.utils.translation import gettext as _

from core.badges import kinds as badge_kinds
from core.badges.pdf import Sheet, render
from core.forms.badges import BadgeLayoutForm
from core.models import BadgeLayout, League, TeamContact
from core.roles import ROLES
from core.teams import contact_kinds


@dataclass(frozen=True)
class Badge:
    name: str
    role: str
    group: str
    #: A ``BadgeKind.key``.
    kind: str
    #: What the badge belongs to, so a pick survives a change in the list: ``c<pk>`` a team
    #: contact, ``t<pk>`` a team without contacts, ``p<pk>`` a person, ``x<pk>`` an other badge.
    key: str


def layout_of(tournament) -> BadgeLayout:
    """The stored layout, or the defaults (unsaved) when the host never set one."""
    return BadgeLayout.objects.filter(tournament=tournament).first() or BadgeLayout(
        tournament=tournament
    )


def badge_context(view, badges, back_label, pdf_route, query):
    """The preview of ``badges`` on the list ``view``; its PDF (``pdf_route``) gets ``query``,
    so it prints from the same rows."""
    tournament = view.tournament
    badges = list(badges)
    names = {key: kind.name for key, kind in badge_kinds.by_key(tournament).items()}
    choices = [
        (
            badge.key,
            " · ".join(
                filter(
                    None,
                    (
                        badge.name or _("Blank name"),
                        badge.group,
                        badge.role or names.get(badge.kind),
                    ),
                )
            ),
        )
        for badge in badges
    ]
    return {
        "badges": badges,
        "badge_choices": choices,
        "badge_ids": [badge.key for badge in badges],
        "back_label": back_label,
        "pdf_url": view.url(pdf_route) + (f"?{query.urlencode()}" if query else ""),
        "sheet_form": BadgeLayoutForm(instance=layout_of(tournament)),
    }


def badge_pdf(request, tournament, badges):
    """The PDF of the badges the POST picks, at the size it gives (not saved)."""
    picks = set(request.POST.get("picks", "").split(","))
    chosen = [badge for badge in badges if badge.key in picks]
    if not chosen:
        return HttpResponseBadRequest(_("Pick at least one badge."), content_type="text/plain")
    form = BadgeLayoutForm(request.POST)
    if not form.is_valid():
        errors = " ".join(e for errs in form.errors.values() for e in errs)
        return HttpResponseBadRequest(errors, content_type="text/plain")
    try:
        pdf = render(
            chosen,
            badge_kinds.by_key(tournament),
            Sheet.of(form.cleaned_data),
            tournament.name,
        )
    except ValueError as exc:  # a kind's artwork file is missing (core.artwork_files.read)
        return HttpResponseBadRequest(str(exc), content_type="text/plain")
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="badges.pdf"'
    response["X-Frame-Options"] = "SAMEORIGIN"  # the preview page embeds it
    return response


def team_badges(teams, tournament):
    """One badge per roster contact: a team member is a Participant, any other contact a Mentor.

    Old imports can have a mentor but no contacts: a Mentor badge for that name, else a
    Participant badge with room to write a name by hand. Never put addresses or the free-text
    members field on the printout.
    """
    mentor = None
    for team in teams:
        group = f"{team.name} · {team.league.abbrev}"
        contacts = team.contacts.all()
        if not contacts:
            if mentor is None:
                mentor = contact_kinds.name_map(tournament).get(
                    "mentor", TeamContact.Kind.MENTOR.label
                )
            named = bool(team.mentor_name.strip())
            yield Badge(
                team.mentor_name.strip(),
                mentor if named else "Team",  # not translated: printed on the badge
                group,
                badge_kinds.MENTOR if named else badge_kinds.PARTICIPANT,
                f"t{team.pk}",
            )
        for contact in contacts:
            yield Badge(
                contact.name.strip(),
                contact.get_kind_display(),
                group,
                badge_kinds.PARTICIPANT
                if contact.kind == TeamContact.Kind.MEMBER
                else badge_kinds.MENTOR,
                f"c{contact.pk}",
            )


def _committee(tokens, sport) -> bool:
    return any(
        token in ROLES
        and ROLES[token].committee
        and (not sport or ROLES[token].sport.value == sport)
        for token in tokens
    )


def people_badges(people, sport):
    """Use only the roles shown on this list, including on a sport committee's page. Someone on a
    committee of the page's sport (of any sport, tournament-wide) is a Committee member."""
    for person in people:
        sports = [sport] if sport else person.discipline_list
        group = " · ".join(League.Type(key).label for key in sports)
        yield Badge(
            person.full_name.strip(),
            " · ".join(person.role_summary),
            group,
            badge_kinds.COMMITTEE
            if _committee(person.assigned_tokens, sport)
            else badge_kinds.VOLUNTEER,
            f"p{person.pk}",
        )


def custom_badges(tournament, query=""):
    """The other badges, those ``query`` matches by name or line when given."""
    rows = tournament.custom_badges.all()
    if query:
        rows = rows.filter(
            Q(name__icontains=query) | Q(line1__icontains=query) | Q(line2__icontains=query)
        )
    for row in rows:
        yield Badge(row.name.strip(), row.line2.strip(), row.line1.strip(), row.kind, f"x{row.pk}")


def people_list_badges(view, people) -> list[Badge]:
    """The badges of a People list: its ``people`` and, on the whole list, the other badges
    (they have no sport, league or role, so a narrower list leaves them out)."""
    badges = list(people_badges(people, view.sport))
    if not (view.sport or set(view.filter_state.values) - {"q"}):
        badges += custom_badges(view.tournament, view.filters["q"])
    return badges


def people_badge_context(view, people) -> dict:
    query = view.request.GET.copy()
    if view.sport:
        query["sport"] = view.sport
    badges = people_list_badges(view, people)
    return badge_context(view, badges, _("People"), "tournament:people_badges_pdf", query)
