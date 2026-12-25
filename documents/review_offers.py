"""How many of each document a Document reviewer can review (Ruling AX).

A person wishing a Document reviewer role says, on the volunteer form, how many teams' hand-ins
of each document of the wished leagues they can review (``ReviewOffer``), at least
:data:`MIN_TOTAL` in total. Organizers see and edit the numbers on the person form; auto-assign
(``documents.auto_assign``) never gives anyone more of a document than they offered, and none of
one they gave no number for.

The documents listed are those open for hand-ins (not Off) that have a rubric: written work a
reviewer scores. Which leagues a role covers: a sport's Document reviewer role covers every
league of the sport; a league role named like one ("Rescue Line document reviewer", as the slot
manager names them) its league.
"""

from django import forms
from django.db.models import Exists, F, OuterRef
from django.utils.translation import gettext_noop

from core.roles import REVIEWER_ROLE_KEYS, ROLES
from documents.models import (
    MAX_REVIEW_COUNT,
    Document,
    ReviewBlock,
    ReviewOffer,
    reviewer_league_ids,
)

#: The least a person wishing a Document reviewer role offers to review, over all documents
#: (:data:`TOO_FEW` tells them).
MIN_TOTAL = 5

#: A role name holding this (case aside) is a Document reviewer role of its league.
REVIEWER_WISH = "document reviewer"

#: The error when the numbers add up to less than :data:`MIN_TOTAL`.
TOO_FEW = gettext_noop(
    "As a Document reviewer, enter how many documents you can review: "
    "at least %(minimum)s in total."
)


def reviewable_documents(tournament, league_ids=None) -> list[Document]:
    """The tournament's documents open for hand-ins that have a rubric, of ``league_ids`` when
    given, in the leagues' order."""
    documents = (
        Document.objects.on()
        .filter(tournament=tournament, review_blocks__isnull=False)
        .select_related("league")
        .distinct()
        .order_by(F("league__order").asc(), "league__name", "order", "id")
    )
    if league_ids is not None:
        documents = documents.filter(league_id__in=league_ids)
    return list(documents)


def role_league_ids(role, leagues) -> set[int]:
    """The leagues of ``leagues`` (the tournament's) that ``role`` reviews documents of: every
    league of its sport for a sport's Document reviewer role, its league for a league role
    named like one, else none."""
    if role.permission in REVIEWER_ROLE_KEYS:
        sport = ROLES[role.permission].sport
        return {league.pk for league in leagues if league.league_type == sport}
    if role.league_id and REVIEWER_WISH in role.name.casefold():
        return {role.league_id}
    return set()


def reviewer_role_sports(tournament) -> dict[str, str]:
    """``{role name (case-folded): sport}`` of the tournament's Document reviewer roles."""
    return {
        role.name.casefold(): ROLES[role.permission].sport
        for role in tournament.roles.filter(permission__in=REVIEWER_ROLE_KEYS)
    }


def wished_league_ids(person, reviewer_sports=None) -> set[int]:
    """The leagues ``person``'s stored wishes ask to review documents of (``role_league_ids``,
    read from the wishes: a wish for a sport's Document reviewer role by its name, or a league
    wish whose role name holds "document reviewer"). ``reviewer_sports``: what
    :func:`reviewer_role_sports` answers, when a caller asks for many people."""
    if reviewer_sports is None:
        reviewer_sports = reviewer_role_sports(person.tournament)
    leagues = person.leagues_by_name
    found = set()
    for wish in person.preferred_roles or []:
        name = wish["role_name"].strip().casefold()
        if wish["league"]:
            league = leagues.get(wish["league"].strip().casefold())
            if league is not None and REVIEWER_WISH in name:
                found.add(league.pk)
        elif name in reviewer_sports:
            sport = reviewer_sports[name]
            found |= {league.pk for league in leagues.values() if league.league_type == sport}
    return found


def person_documents(person, sport="") -> list[Document]:
    """The documents the person form lists for ``person``: those of the leagues their reviewer
    roles and wishes cover, plus any they already gave a number for; only ``sport``'s if given."""
    league_ids = reviewer_league_ids(person) | wished_league_ids(person)
    league_ids |= set(
        ReviewOffer.objects.filter(person=person).values_list("document__league_id", flat=True)
    )
    documents = reviewable_documents(person.tournament, league_ids)
    return [doc for doc in documents if not sport or doc.league.league_type == sport]


def offer_counts(person) -> dict[int, int]:
    """``{document pk: count}`` of ``person``'s offers."""
    return dict(ReviewOffer.objects.filter(person=person).values_list("document_id", "count"))


def save_offers(person, counts, *, replace=False) -> None:
    """Store ``counts`` (``{document: count or None}``) as ``person``'s offers: a number sets
    the row, None removes it. ``replace`` also removes their offers for other documents (a new
    application replaces what they sent before)."""
    if replace:
        kept = [doc.pk for doc, count in counts.items() if count is not None]
        for offer in ReviewOffer.objects.filter(person=person).exclude(document_id__in=kept):
            offer.delete()  # one by one: each removal is logged
    for doc, count in counts.items():
        if count is None:
            for offer in ReviewOffer.objects.filter(person=person, document=doc):
                offer.delete()
        else:
            ReviewOffer.objects.update_or_create(
                person=person, document=doc, defaults={"count": count}
            )


def live_offers():
    """The offers that count: of documents still open for hand-ins that have a rubric. An
    offer for a document set Off or stripped of its rubric is kept but ignored."""
    rubric = ReviewBlock.objects.filter(document=OuterRef("document"))
    return ReviewOffer.objects.exclude(document__requirement=Document.Requirement.OFF).filter(
        Exists(rubric)
    )


def offer_labels(people, sports=None) -> dict[int, list[str]]:
    """``{person pk: ["RL TDP: 5", ...]}``: the live offers of ``people`` (of the leagues of
    ``sports`` only, when given), in one query."""
    labels: dict[int, list[str]] = {}
    offers = (
        live_offers()
        .filter(person__in=list(people))
        .select_related("document__league")
        .order_by(F("document__league__order").asc(), "document__league__name", "document__order")
    )
    if sports is not None:
        offers = offers.filter(document__league__league_type__in=sports)
    for offer in offers:
        doc = offer.document
        labels.setdefault(offer.person_id, []).append(
            f"{doc.league.abbrev} {doc.name}: {offer.count}"
        )
    return labels


class ReviewCountsMixin:
    """One number field per document (``review_<pk>``) on a form: how many of it the person can
    review. ``add_review_fields`` adds them; ``review_rows`` lists them for
    ``people/_review_counts.html`` and the person form."""

    review_documents: list = []

    def add_review_fields(self, documents, initial=None) -> None:
        self.review_documents = list(documents)
        for doc in self.review_documents:
            self.fields[self.review_name(doc)] = forms.IntegerField(
                required=False,
                min_value=0,
                max_value=MAX_REVIEW_COUNT,
                label=f"{doc.league.name}: {doc.name}",
                initial=(initial or {}).get(doc.pk),
                widget=forms.NumberInput(
                    attrs={"class": "form-control form-control-sm", "inputmode": "numeric"}
                ),
            )

    @staticmethod
    def review_name(doc) -> str:
        return f"review_{doc.pk}"

    @property
    def review_names(self) -> set[str]:
        return {self.review_name(doc) for doc in self.review_documents}

    def review_rows(self) -> list:
        """``(document, bound field)`` per listed document."""
        return [(doc, self[self.review_name(doc)]) for doc in self.review_documents]

    def review_values(self, documents) -> dict:
        """``{document: count or None}`` as cleaned, for ``documents``."""
        return {doc: self.cleaned_data.get(self.review_name(doc)) for doc in documents}
