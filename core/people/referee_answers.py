"""The referee card of the volunteer application: what a referee answers about themselves.

The answers are stored on ``Person.referee_answers`` with the application and shown to the
organizers and the Soccer committee (:func:`may_see_answers`). They fill a NEW referee record
(``soccer.Referee``) once (:func:`apply_answers`, called from
``core.people.service.ensure_referee`` when it creates one). From then on the committee owns the
record: later answers never change it. What changed in them since the Soccer committee or an
organizer last saved the person's page is shown on the person's page, one row per field, for the
committee to take over or keep (``core.people.updates.referee_rows``): the answers are compared
with ``Person.referee_answers_decided``, the copy :func:`keep_decided` takes then (and when the
referee record is made from them), so what the committee removed on purpose stays removed.

Keys: ``organizations`` and ``regions`` (as on the referee), ``can`` and ``want`` (league ids,
R32: wanting implies being able to), ``conflict_teams`` (team ids) and ``conflict_note`` (free
text for conflicts the list cannot name: teams not registered yet, clubs, family).
"""

import copy

from django.utils.translation import gettext as _

from core.affiliation import regions_text
from core.people.models import Person
from core.roles import Cap, Sport

#: The heading the free text gets in the person's host-only notes.
NOTE_HEADING = "Conflicts of interest (application)"  # not translated
NOTE_MAX = 500


def normalized_answers(answers) -> dict:
    """``answers`` with list order taken out: an order is no change, but for ``regions``, whose
    first entry is the home region."""
    out = {}
    for key, value in (answers or {}).items():
        if isinstance(value, list):
            head = value[:1] if key == "regions" else []
            value = [*head, *sorted(value[len(head) :], key=str)]
        out[key] = value
    return out


def _leagues(answers) -> tuple[list[int], list[int]]:
    """``(can, want)`` league ids of ``answers`` (R32: what they want, they can)."""
    want = list(answers.get("want") or [])
    return list(dict.fromkeys([*(answers.get("can") or []), *want])), want


def answered_leagues(person) -> tuple[list[int], list[int]] | None:
    """``(can, want)`` league ids they answered, or ``None`` when they named none."""
    can, want = _leagues(person.referee_answers or {})
    return (can, want) if can else None


def apply_answers(referee) -> None:
    """Fill a NEW ``referee`` from its person's stored answers: organizations and regions, the
    leagues they can and want to referee (a league they want is marked so), their team conflicts
    and the free text into the person's notes, which only organizers read. Only for a record
    just made (``ensure_referee``): an existing one is never touched. The answers are also what
    the committee has seen (:func:`keep_decided`)."""
    from core.models import League, Team
    from soccer.models import RefereeLeagueEligibility
    from soccer.referees.assignments import update_conflicts

    person = referee.person
    answers = person.referee_answers or {}
    if not answers:
        return
    changed = [field for field in ("organizations", "regions") if answers.get(field)]
    for field in changed:
        setattr(referee, field, list(answers[field]))
    if changed:
        referee.save(update_fields=changed)
    can, want = answered_leagues(person) or ([], [])
    for league in League.objects.filter(
        tournament=referee.tournament_id, league_type=Sport.SOCCER, pk__in=can
    ):
        RefereeLeagueEligibility.objects.get_or_create(
            referee=referee, league=league, defaults={"wants": league.pk in want}
        )
    teams = set(
        Team.objects.filter(
            league__tournament=referee.tournament_id, pk__in=answers.get("conflict_teams") or []
        ).values_list("pk", flat=True)
    )
    if teams:
        update_conflicts(referee, add=teams)
    note = (answers.get("conflict_note") or "").strip()
    text = f"{NOTE_HEADING}: {note}"
    if note and text not in person.notes:
        # ``Person.notes`` holds 1000 characters and a longer value would block every save of the
        # person and referee forms: the note is cut to fit (the full text stays in the answers,
        # which the application review shows).
        room = Person._meta.get_field("notes").max_length - len(person.notes) - 2
        if room > len(NOTE_HEADING) + 3:
            person.notes = f"{person.notes}\n\n{text[:room]}".strip()
            person.save(update_fields=["notes"])
    keep_decided(person)


def keep_decided(person) -> None:
    """The committee has seen the person's referee answers as they are now: later changes to
    them are what the person's page shows as updated."""
    person.referee_answers_decided = copy.deepcopy(person.referee_answers or {})
    person.save(update_fields=["referee_answers_decided"])


def may_see_answers(staff) -> bool:
    """Only organizers and the Soccer committee read a referee's answers (the card says so):
    another sport's committee or a fellow volunteer who decides the application does not."""
    return Cap.TOURNAMENT_SETTINGS in staff.caps() or (
        Cap.REFEREES_MANAGE in staff.caps(None, Sport.SOCCER)
    )


def answer_names(people) -> tuple[dict, dict]:
    """``(leagues, teams)`` the answers of ``people`` name: ``{league id: name}`` and
    ``{team id: team}``, two queries for the lot (``describe`` reads them for a page of people)."""
    from core.models import League, Team

    league_ids, team_ids, tournaments = set(), set(), set()
    for person in people:
        answers = person.referee_answers or {}
        if answers:
            tournaments.add(person.tournament_id)
            league_ids.update((answered_leagues(person) or ([], []))[0])
            team_ids.update(answers.get("conflict_teams") or ())
    leagues = dict(
        League.objects.filter(tournament__in=tournaments, pk__in=league_ids).values_list(
            "pk", "name"
        )
    )
    teams = Team.objects.filter(league__tournament__in=tournaments, pk__in=team_ids)
    return leagues, {team.pk: team for team in teams.select_related("league")}


def describe(person, names=None) -> list[tuple[str, str]]:
    """``[(label, text)]`` of the answers, for the application review (blank ones left out).
    ``names`` is :func:`answer_names` of a page of people, else of this one."""
    answers = person.referee_answers or {}
    if not answers:
        return []
    can, want = answered_leagues(person) or ([], [])
    league_names, team_by_id = names or answer_names([person])
    teams = [team_by_id[pk] for pk in answers.get("conflict_teams") or [] if pk in team_by_id]
    rows = [
        (_("Organizations"), "; ".join(answers.get("organizations") or [])),
        (_("Regions"), regions_text(answers.get("regions"))),
        (
            _("Can referee"),
            ", ".join(league_names[pk] for pk in can if pk in league_names and pk not in want),
        ),
        (_("Wants to referee"), ", ".join(league_names[pk] for pk in want if pk in league_names)),
        (
            _("Conflicts with teams"),
            ", ".join(f"{team.name} ({team.league.abbrev})" for team in teams),
        ),
        (_("Other conflicts"), (answers.get("conflict_note") or "").strip()),
    ]
    return [(label, text) for label, text in rows if text]
