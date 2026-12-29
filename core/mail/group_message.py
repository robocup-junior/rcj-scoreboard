"""A message to a group: its text in the tournament's languages, and what one recipient gets.

The languages follow ``core.mail.language``: a recipient whose language the tournament offers gets
that text once both its subject and its body are up to date, and everyone else the main one, so no
message mixes two languages.
"""

import secrets
from dataclasses import dataclass
from functools import cached_property

from django.utils import translation

from core.i18n import content
from core.mail.html_text import html_to_text
from core.mail.language import FIELDS, languages_by_address
from core.mail.models import OutboundEmail
from core.mail.recipients import open_reviews
from core.mail.views import (
    _append_open_pixel,
    _batch_deadlines,
    _build_variables,
    portal_link,
    render_template,
)


@dataclass(frozen=True)
class Text:
    """One language's text, before the variables are filled in."""

    language: str
    subject: str
    html_body: str
    plain_body: str

    @property
    def parts(self) -> tuple[str, str, str]:
        return self.subject, self.html_body, self.plain_body

    @property
    def uses_portal(self) -> bool:
        return any("${portal_url}" in (part or "") for part in self.parts)


def texts_of(mailing) -> dict[str, Text]:
    """``{language: Text}``: the main language first, then each complete, current translation."""
    main = content.main_language(mailing.tournament)
    texts = {main: Text(main, mailing.subject, mailing.html_body, mailing.plain_body)}
    for language in content.other_languages(mailing.tournament):
        if all(content.is_current(mailing, language, field) for field in FIELDS):
            subject, html = (content.entry(mailing, language, f)["text"] for f in FIELDS)
            texts[language] = Text(language, subject, html, html_to_text(html))
    return texts


class GroupMessage:
    """``recipients``: ``{(team pk or None, address): team or None}``. ``absolute``: see
    ``portal_link``."""

    def __init__(self, mailing, recipients, absolute):
        self.tournament = mailing.tournament
        self.texts = texts_of(mailing)
        self.main = next(iter(self.texts))
        self._languages = languages_by_address(
            self.tournament, [email for _team, email in recipients]
        )
        self._mailing = mailing
        self._teams = [team for team in recipients.values() if team is not None]
        self._deadlines: dict[str, dict] = {}
        self._absolute = absolute

    @cached_property
    def _reviews(self) -> dict:
        return open_reviews(self._mailing.recipient_rule, self.tournament)

    def wanted_language(self, email: str) -> str:
        """The language the reader would get if the message had a text in it."""
        return self._languages.get(email.lower(), self.main)

    def text_for(self, email: str) -> Text:
        return self.text_in(self.wanted_language(email))

    def text_in(self, language: str) -> Text:
        """What a reader of ``language`` gets."""
        codes = content.readable(self.tournament, language)
        return next(self.texts[code] for code in codes if code in self.texts)

    def rendered(self, email, team, *, open_pixel_request=None) -> dict:
        """The fields of the recipient's ``OutboundEmail``. Someone who is no team's contact has
        no team variables, which come out empty."""
        text = self.text_for(email)
        tracking_token = secrets.token_urlsafe(32)
        reviews = self._reviews.get(email.lower(), "")
        variables = {"tournament_name": self.tournament.name, "open_reviews": reviews}
        click_map: dict = {}
        if team is not None:
            with translation.override(text.language):
                variables = _build_variables(
                    team, self.tournament, reviews, text.parts, self._deadlines_in(text)
                )
            variables["portal_url"], click_map = portal_link(
                team, tracking_token, text.parts, self._absolute
            )
        html_body = render_template(text.html_body, variables, html=True)
        if open_pixel_request is not None:
            html_body = _append_open_pixel(html_body, open_pixel_request, tracking_token)
        return {
            "tournament": self.tournament,
            "mailing": self._mailing,
            "team": team,
            "sport": team.league.league_type if team is not None else "",
            "team_name": team.name if team is not None else "",
            "tracking_token": tracking_token,
            "click_map": click_map,
            "to_email": email,
            "subject": render_template(text.subject, variables)[:255],
            "html_body": html_body,
            "plain_body": render_template(text.plain_body, variables),
            "status": OutboundEmail.Status.QUEUED,
            "kind": self._mailing.purpose or OutboundEmail.Kind.COMPOSE,
        }

    def _deadlines_in(self, text: Text) -> dict:
        if text.language not in self._deadlines:
            self._deadlines[text.language] = _batch_deadlines(
                self._teams, self.tournament, text.parts
            )
        return self._deadlines[text.language]
