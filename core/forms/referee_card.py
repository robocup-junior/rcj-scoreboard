"""The referee card of the volunteer form: what a referee tells the organizers about themselves.

Shown while the Soccer referee wish is picked or the join link enlists referees (the page hides
it with ``static/js/referee_card.js``; the server decides on the posted wishes, so it also works
without the script): organizations, a home region and up to four others, the soccer leagues they
can and want to referee (R32: wanting implies being able), conflicts of interest as teams of a
pick list plus free text. Stored with the application (``core.people.referee_answers``).
"""

from django import forms
from django.utils.translation import gettext as _

from core.affiliation import (
    MAX_REGIONS,
    OrganizationsField,
    add_regions_fields,
    clean_regions_fields,
)
from core.forms.referee import (
    conflict_team_choices,
    conflict_teams_field,
    fold_wanted,
    league_name,
)
from core.people.referee_answers import NOTE_MAX
from core.regions import GLOBAL, home_region_choices, regions_with_countries
from core.roles import Sport
from core.web.widgets import PickList

#: Every field of the card, in the order the card draws them (the error summary follows it).
CARD_FIELDS = (
    "leagues",
    "wanted_leagues",
    "organizations",
    "home_region",
    "other_regions",
    "conflict_teams",
    "conflict_note",
)


class RefereeCardMixin:
    """Adds the card's fields (``add_referee_card``) and reads them (``referee_answers``):
    ``people/_referee_card.html`` lays them out."""

    #: The card is on for everyone: the join link enlists referees.
    card_always = False
    #: The ids of the roles whose wish turns the card on (the referee role).
    card_role_ids: list = []
    #: The leagues only offer to referee, nobody needs them now (a link that approves at once
    #: without the referee role).
    offer_only = False
    #: Whether the posted wishes turn the card on, set by ``clean``.
    card_on = False

    def add_referee_card(self, tournament, roles, join_link) -> None:
        self.card_always = bool(join_link is not None and join_link.enlists_referee)
        self.card_role_ids = [role.pk for role in roles if role.is_referee]
        self.has_card = self.card_always or bool(self.card_role_ids)
        if not self.has_card:
            return
        self.offer_only = bool(
            self.card_always and join_link.approves_at_once and not join_link.gives_referee
        )
        leagues = tournament.leagues.filter(league_type=Sport.SOCCER).order_by("order", "abbrev")
        self.soccer_leagues = list(leagues)
        self.fields["organizations"] = OrganizationsField(
            label=_("Your school or club"),
            help_text=_(
                "Separate several with semicolons. We use it so you don't referee your own teams."
            ),
        )
        add_regions_fields(self, [])
        home, others = self.fields["home_region"], self.fields["other_regions"]
        home.choices = home_region_choices(home.choices)
        others.choices = regions_with_countries(others.choices)
        self.fields["home_region"].help_text = _(
            "The RoboCupJunior region you belong to. Only the organizers and the Soccer "
            "committee see this.",
        )
        self.fields["other_regions"].help_text = _(
            "Any other regions you belong to, up to %(count)s."
        ) % {"count": MAX_REGIONS - 1}
        for name, label, help_text in (
            (
                "leagues",
                _("Leagues you can referee"),
                _("You'll only get matches in these leagues."),
            ),
            (
                "wanted_leagues",
                _("Leagues you'd most like to referee"),
                _("You get matches here first. Picking one also adds it above."),
            ),
        ):
            self.fields[name] = forms.ModelMultipleChoiceField(
                queryset=leagues,
                widget=PickList,
                required=False,  # ``clean`` asks for one when the card is on
                label=label,
                help_text=help_text,
            )
            self.fields[name].label_from_instance = league_name
        if self.offer_only:
            self.fields["leagues"].help_text = _(
                "Tick the leagues you offer to referee. The organizers decide on it; "
                "you join as a volunteer now either way."
            )
        self.fields["conflict_teams"] = conflict_teams_field(
            schools=False,
            required=False,
            label=_("Teams you must not referee"),
            help_text=_(
                "For example your own school's or a relative's team. You won't get their matches."
            ),
        )
        self.fields["conflict_teams"].choices = conflict_team_choices(tournament, schools=False)
        self.fields["conflict_note"] = forms.CharField(
            required=False,
            max_length=NOTE_MAX,
            label=_("Other conflicts"),
            widget=forms.Textarea(attrs={"rows": 3}),
            help_text=_(
                "Teams not registered yet, clubs, family: anything the list above cannot name. "
                "Only the organizers and the Soccer committee read it.",
            ),
        )

    def clean_wanted_leagues(self):
        return fold_wanted(self.cleaned_data)

    def clean_conflict_teams(self):
        return sorted(set(self.cleaned_data.get("conflict_teams") or ()))

    def clean_referee_card(self, cleaned, wished) -> None:
        """Keep the card's answers while it is on (the join link's, or a wish of ``wished``, the
        picked roles) and require a league then; clear them, errors and all, while it is off."""
        if not self.has_card:
            return
        self.card_on = self.card_always or any(role.pk in self.card_role_ids for role in wished)
        if not self.card_on:
            for name in CARD_FIELDS:
                self._errors.pop(name, None)
            cleaned["leagues"] = cleaned["wanted_leagues"] = []
            return
        self.card_regions = clean_regions_fields(self)
        if (
            self.soccer_leagues
            and not self.offer_only
            and "leagues" not in self._errors
            and not cleaned.get("leagues")
        ):
            self.add_error("leagues", _("Pick at least one league you can or want to referee."))

    def referee_answers(self) -> dict | None:
        """The card as ``Person.referee_answers`` stores it, None while the card is off."""
        if not self.card_on:
            return None
        data = self.cleaned_data
        return {
            "organizations": list(data.get("organizations") or []),
            "regions": list(self.card_regions),
            "can": [league.pk for league in data.get("leagues") or []],
            "want": [league.pk for league in data.get("wanted_leagues") or []],
            "conflict_teams": list(data.get("conflict_teams") or []),
            "conflict_note": (data.get("conflict_note") or "").strip(),
        }


def card_initial(person) -> dict:
    """The card as ``person`` answered it before, for a form that starts from their last
    application."""
    answers = person.referee_answers or {}
    regions = answers.get("regions") or []
    want = answers.get("want") or []
    return {
        "organizations": answers.get("organizations") or [],
        "home_region": regions[0] if regions else "",
        "other_regions": [slug for slug in regions[1:] if slug != GLOBAL],
        "leagues": [pk for pk in answers.get("can") or [] if pk not in want],
        "wanted_leagues": want,
        "conflict_teams": answers.get("conflict_teams") or [],
        "conflict_note": answers.get("conflict_note") or "",
    }
