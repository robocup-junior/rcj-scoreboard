"""The referee card of the volunteer application: what a referee answers about themselves.

The answers are stored on ``Person.referee_answers`` with the application and shown to the
organizers and the Soccer committee (:func:`may_see_answers`). They fill a NEW referee record
(``soccer.Referee``) once (:func:`apply_answers`, called from
``core.people.service.ensure_referee`` when it creates one). From then on the committee owns the
record: later answers never change it. What changed in them since the Soccer committee or an
organizer last decided on the person is shown to the committee instead
(:func:`answer_differences`, :func:`answer_conflict_matches`) to apply by hand on the referee
page: the answers are compared with ``Person.referee_answers_decided``, the copy
:func:`keep_decided` takes then (and when the referee record is made from them), never with the
referee record, so what the committee removed on purpose stays removed.

Keys: ``organizations`` and ``regions`` (as on the referee), ``can`` and ``want`` (league ids,
R32: wanting implies being able to), ``conflict_teams`` (team ids) and ``conflict_note`` (free
text for conflicts the list cannot name: teams not registered yet, clubs, family).
"""

import copy

from core.affiliation import regions_text
from core.people.models import Person
from core.roles import Cap, Sport

#: The heading the free text gets in the person's host-only notes.
NOTE_HEADING = "Conflicts of interest (application)"
NOTE_MAX = 500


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
    them are what :func:`answer_differences` shows."""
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
        ("Organizations", "; ".join(answers.get("organizations") or [])),
        ("Regions", regions_text(answers.get("regions"))),
        (
            "Can referee",
            ", ".join(league_names[pk] for pk in can if pk in league_names and pk not in want),
        ),
        ("Wants to referee", ", ".join(league_names[pk] for pk in want if pk in league_names)),
        (
            "Conflicts with teams",
            ", ".join(f"{team.name} ({team.league.abbrev})" for team in teams),
        ),
        ("Other conflicts", (answers.get("conflict_note") or "").strip()),
    ]
    return [(label, text) for label, text in rows if text]


def answer_differences(referee, names=None) -> list[tuple[str, str]]:
    """``[(label, text)]`` of what the person's referee answers say that the committee has not
    seen: the answers compared with ``Person.referee_answers_decided`` (see the module
    docstring). A league they want shows once, under "Wants to referee". ``names``:
    :func:`answer_names`."""
    person = referee.person
    answers = person.referee_answers or {}
    if not answers:
        return []
    seen = person.referee_answers_decided or {}
    can, want = _leagues(answers)
    seen_can, seen_want = _leagues(seen)
    new_want = [pk for pk in want if pk not in seen_want]
    new_can = [pk for pk in can if pk not in seen_can and pk not in new_want]
    league_names, team_by_id = names or answer_names([person])
    teams = [
        team_by_id[pk]
        for pk in answers.get("conflict_teams") or []
        if pk in team_by_id and pk not in (seen.get("conflict_teams") or [])
    ]
    note = (answers.get("conflict_note") or "").strip()
    rows = [
        ("Leagues to add", ", ".join(league_names[pk] for pk in new_can if pk in league_names)),
        ("Wants to referee", ", ".join(league_names[pk] for pk in new_want if pk in league_names)),
        (
            "Organizations",
            "; ".join(
                o
                for o in answers.get("organizations") or []
                if o not in (seen.get("organizations") or [])
            ),
        ),
        (
            "Regions",
            regions_text(
                [r for r in answers.get("regions") or [] if r not in (seen.get("regions") or [])]
            ),
        ),
        ("Conflicts with teams", ", ".join(f"{t.name} ({t.league.abbrev})" for t in teams)),
        ("Other conflicts", note if note != (seen.get("conflict_note") or "").strip() else ""),
    ]
    return [(label, text) for label, text in rows if text]


def answer_conflict_matches(referee) -> list:
    """The matches still to play where ``referee`` is assigned and a team plays that their
    answers name as a conflict since the committee last decided (and the record does not hold):
    nothing is unassigned for them, the committee decides."""
    from core.models import Team
    from soccer.referees.assignments import scheduled_assignments_against

    person = referee.person
    answered = (person.referee_answers or {}).get("conflict_teams") or []
    seen = (person.referee_answers_decided or {}).get("conflict_teams") or []
    held = set(referee.conflicts.values_list("team_id", flat=True))
    new = set(
        Team.objects.filter(
            league__tournament=referee.tournament_id, pk__in=set(answered) - set(seen) - held
        ).values_list("pk", flat=True)
    )
    return scheduled_assignments_against(referee, new)


def person_updates(person, staff) -> dict:
    """The person page's context for "Updated in their application" (``application_updates``):
    nothing without a referee record, or for anyone but the organizers (who alone open the
    notes)."""
    from soccer.models import Referee

    referee = Referee.objects.filter(person=person).select_related("person").first()
    organizer = Cap.TOURNAMENT_SETTINGS in staff.caps()
    return {"application_updates": answer_differences(referee)} if referee and organizer else {}
