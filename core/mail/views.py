"""Mail: admin compose/send to teams, delivery/sent log, template manager,
click/open tracking. Models live in ``core/mail/models.py`` — see that
module's docstring for the app-boundary/synchronous-send rationale
(migration plan Phase 4/5 §E).

Permission tightening (plan Decision D-Mail-6): every mail-admin action
below is gated by a ``Cap`` (``mail.send`` / ``mail.templates.manage``), scoped to
*this* tournament — not the source's global CMS-admin flag.

Click/open tracking (``MailClickTrackingView`` / ``MailOpenTrackingView``)
is the one pair of views here that is deliberately public/unauthenticated
— ``tracking_token`` is the entire security boundary, a bearer
capability. Neither view ever raises or
differentiates its response on an unknown token (visibility-safe, same
pattern as ``core.auth_views``'s enumeration-safe login flow).

**Click tracking scope, deliberately narrower than the source**: the
source CMS rewrites every ``<a href>`` in the composed HTML at send time.
That is fragile HTML surgery this port does not attempt. Instead, the
one variable substitution that is itself a link — ``${portal_url}`` — is
wrapped in a per-recipient click-tracking redirect when (and only when)
a template actually references it; the wrapped URL is what is
substituted into the stored ``html_body``/``plain_body``, so clicking it
(from the email or from the plain-text URL) is tracked by construction.
``click_map`` keys are short per-link tokens (NOT the row's
``tracking_token``), one per tracked link — currently at most one entry
("the portal link"). The click-tracking route therefore always carries
an explicit ``<link_key>`` path segment
(``/mail/click/<token>/<link_key>/``) rather than a query param or a
"first entry wins" fallback — simpler to implement correctly than
resolving ambiguity, and it generalises cleanly if a second trackable
link is ever added.
"""

import logging
import re
import secrets
import smtplib
import time

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives, get_connection
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import escape
from django.views.generic import DetailView, TemplateView, View

from core.forms.mail import MailComposeForm, MailTemplateForm
from core.ids import parse_pk
from core.mail.html_text import html_to_text
from core.mail.models import TEST_MODE_REASON
from core.mail.richtext import sanitize_host_html
from core.mail.texts import ensure_mail_texts, render_preview
from core.mixins import CapabilityRequiredMixin, NotGrantableDenied
from core.models import League, Mailing, MailTemplate, OutboundEmail, Team
from core.roles import Cap

logger = logging.getLogger(__name__)

# 1x1 transparent GIF — the standard minimal tracking-pixel byte literal
# (GIF89a, global colour table, transparency extension). No file needed.
_TRACKING_PIXEL_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
    b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x01L\x00;"
)

# Fallback destination for a click-tracking redirect on a garbage/expired
# token or link key — never 404/500, never distinguishes "unknown token"
# from "unknown link" in the response.
_CLICK_FALLBACK_REDIRECT = "/"

_VAR_RE = re.compile(r"\$\{(\w+)\}")


def render_template(text: str, variables: dict, *, html: bool = False) -> str:
    """``${key}`` -> ``variables.get(key, "")``. Deliberately trivial
    string substitution, no templating engine — matches the source's own
    regex-based helper (migration plan §E).

    ``html=True`` escapes each value: team, league and tournament names are
    typed by people other than the sender and must not become markup in the
    ``html_body``. Subjects and plain-text bodies stay unescaped."""
    if not text:
        return ""
    if html:
        return _VAR_RE.sub(lambda m: escape(str(variables.get(m.group(1), ""))), text)
    return _VAR_RE.sub(lambda m: str(variables.get(m.group(1), "")), text)


_SEND_ERRORS = (ValueError, smtplib.SMTPException, OSError)


def send_outbound_email(
    outbound_email: OutboundEmail, connection=None, *, headers: dict | None = None
) -> None:
    """Synchronous send via ``EmailMultiAlternatives`` (HTML + plain-text
    alternative — an improvement on ``core.auth_views``'s ``send_mail``,
    which is plain-text only; fine for a one-line magic link, not for a
    template-authored HTML email). Wrapped in try/except exactly like
    ``core.auth_views.login_view``'s ``send_mail`` call: catch, log, never
    crash the request — one recipient's SMTP failure must not abort the
    rest of a bulk compose.

    Caller creates the row (status QUEUED) and appends the "queued"
    event before calling this; this function appends exactly one more
    event ("sent" or "error") and advances status to match.

    ``connection`` lets a bulk send reuse one open backend connection; on a
    send error it is reset so the next message starts on a fresh one. ``headers`` adds
    extra message headers (notification mail sets ``List-Unsubscribe``).
    """
    if settings.MAIL_TEST_MODE:
        # Test mode: nothing is delivered. The row ends as sent, with the reason in words.
        outbound_email.reason = TEST_MODE_REASON
        outbound_email.save(update_fields=["reason"])
        outbound_email.record_event("sent", status=OutboundEmail.Status.SENT)
        return
    # Every outgoing HTML mail carries a text part: derive one when the row has none.
    plain_body = outbound_email.plain_body or html_to_text(outbound_email.html_body)
    message = EmailMultiAlternatives(
        subject=outbound_email.subject,
        body=plain_body,
        to=[outbound_email.to_email],
        connection=connection,
        headers=headers,
    )
    message.attach_alternative(outbound_email.html_body, "text/html")
    try:
        message.send(fail_silently=False)
    except _SEND_ERRORS as exc:
        # ValueError: header-injection guard (see auth_views for the same
        # belt-and-braces note). SMTPException/OSError: backend down, DNS
        # failure, connection refused, etc.
        logger.warning("send_outbound_email failed for %s: %s", outbound_email.to_email, exc)
        outbound_email.record_event("error", status=OutboundEmail.Status.ERROR)
        if connection is not None:
            connection.close()
            _open_connection(connection)
    else:
        outbound_email.record_event("sent", status=OutboundEmail.Status.SENT)


def _open_connection(connection) -> None:
    """Open ``connection`` for reuse; a failure here is left for the next send
    to surface (and record) per message."""
    try:
        connection.open()
    except _SEND_ERRORS as exc:
        logger.warning("Opening mail connection failed: %s", exc)


def _batch_deadlines(teams, tournament, texts) -> dict:
    """``team_deadline_texts`` for ``teams`` when one of ``texts`` uses ``${deadline}``."""
    from documents.deadlines import team_deadline_texts

    if not any("${deadline}" in (t or "") for t in texts):
        return {}
    return team_deadline_texts({t.pk: t for t in teams if t is not None}.values(), tournament)


def _build_variables(team, tournament, open_reviews="", texts=None, deadlines=None) -> dict:
    """Standard variable bag available to every template, independent of
    whether a click-tracked link is used. ``open_reviews`` is the recipient's own
    unfinished-review text ("Remind reviewers"), empty for everyone else. ``texts``: the raw
    template pieces; ``${deadline}`` costs queries, so it is worked out only when one uses it
    (None: always). ``deadlines``: ``team_deadline_texts`` of the whole batch, so a send does not
    look them up team by team."""
    from documents.deadlines import team_deadline_text

    return {
        "team_name": team.name,
        "team_id": str(team.pk),
        "tournament_name": tournament.name,
        "league_name": team.league.name,
        "deadline": (
            (deadlines or {}).get(team.pk) or team_deadline_text(team, tournament)
            if texts is None or any("${deadline}" in (t or "") for t in texts)
            else ""
        ),
        "open_reviews": open_reviews,
    }


def portal_link(team, tracking_token, texts, absolute) -> tuple[str, dict]:
    """If any of ``texts`` (the raw, not-yet-substituted template pieces) references
    ``${portal_url}``, mint a click-tracked redirect URL for the team's portal link and
    return ``(value, click_map)``. Otherwise return ``("", {})``. ``absolute`` makes a path
    absolute (``request.build_absolute_uri`` while composing, ``absolute_url`` from a worker)."""
    if not any("${portal_url}" in (text or "") for text in texts):
        return "", {}
    from documents.portal import portal_url

    raw_url = absolute(portal_url(team))
    link_key = secrets.token_urlsafe(8)
    click_url = absolute(
        reverse("core:mail_click", kwargs={"token": tracking_token, "link_key": link_key})
    )
    return click_url, {link_key: raw_url}


def _append_open_pixel(html_body: str, request, tracking_token: str) -> str:
    pixel_url = request.build_absolute_uri(
        reverse("core:mail_open", kwargs={"token": tracking_token})
    )
    return html_body + f'\n<img src="{pixel_url}" width="1" height="1" alt="" style="display:none">'


def _template_pool(tournament):
    """Every template usable by ``tournament``: its own rows plus every
    system (``tournament=None``) row."""
    return MailTemplate.objects.filter(Q(tournament=tournament) | Q(tournament__isnull=True))


def template_groups(tournament) -> list[dict]:
    """The three groups of the compose picker and the template list (MAIL-F note): the saved
    texts by purpose, the tournament's own templates, the system templates. Each group is
    ``{"key", "label", "templates"}``; empty groups are left out, so a picker never shows a
    heading with nothing under it."""
    pool = _template_pool(tournament)
    order = {purpose: i for i, purpose in enumerate(MailTemplate.Purpose.values)}
    saved = sorted(
        pool.filter(tournament=tournament).exclude(purpose=""),
        key=lambda t: order.get(t.purpose, len(order)),
    )
    groups = [
        {"key": "saved", "label": "Saved texts", "templates": saved},
        {
            "key": "own",
            "label": "Your templates",
            "templates": list(
                pool.filter(tournament=tournament, purpose="").select_related("created_by")
            ),
        },
        {
            "key": "system",
            "label": "System templates",
            "templates": list(pool.filter(tournament__isnull=True)),
        },
    ]
    return [g for g in groups if g["templates"]]


def _report_compose_result(request, *, sent, errors, skipped, unsent) -> None:
    if sent:
        messages.success(request, f"Sent {sent} email(s).")
    if errors:
        messages.error(
            request, f"{errors} email(s) failed to send — see the outgoing messages for details."
        )
    if skipped:
        messages.warning(
            request, f"Skipped {skipped} team(s) with no matching contact email on file."
        )
    if unsent:
        messages.error(
            request,
            f"Stopped after {settings.MAIL_BATCH_SECONDS} s: {unsent} recipient(s) were not emailed. "
            "Check the outgoing messages and send again to the remaining teams.",
        )
    if not (sent or errors or skipped or unsent):
        messages.warning(request, "No recipients selected.")


class _MailScopeMixin(CapabilityRequiredMixin):
    """Mail reaches only the teams of leagues whose sport the caller holds ``mail.send`` in
    (hosts: every team). Compose, the sent log and the email detail all read through
    ``mail_teams`` / ``mail_emails``, so scoping is enforced server-side."""

    required_caps = Cap.MAIL_SEND

    def mail_leagues(self):
        leagues = League.objects.filter(tournament=self.tournament)
        if self.staff.everything:
            return leagues
        ids = [lg.pk for lg in leagues if Cap.MAIL_SEND in self.staff.caps(lg)]
        return leagues.filter(pk__in=ids)

    def mail_teams(self):
        return Team.objects.filter(league__in=self.mail_leagues())

    def mail_sports(self) -> list[str]:
        """Sports (``League.Type`` values) in which the caller holds ``mail.send``."""
        return [
            sport for sport in League.Type.values if Cap.MAIL_SEND in self.staff.caps(sport=sport)
        ]

    def mail_emails(self):
        """Keep ordinary recipient grants on sent history; follows grant hosts access only."""
        emails = OutboundEmail.objects.filter(tournament=self.tournament)
        if self.staff.everything:
            return emails
        sports = self.mail_sports()
        recipient = Q(pk__in=[])
        for sport in sports:
            recipient |= Q(**{f"payload__recipient_sports__{sport}": True})
        if self.sees_referees():
            recipient |= Q(for_referee=True)
        notification = (
            Q(kind__in=OutboundEmail.NOTIFICATION_KINDS)
            & ~Q(kind=OutboundEmail.Kind.FOLLOW_CONFIRM)
            & recipient
        )
        ordinary = ~Q(kind__in=OutboundEmail.NOTIFICATION_KINDS) & Q(sport__in=sports)
        return emails.filter(ordinary | notification)

    def sees_referees(self) -> bool:
        """Referee notifications are read by those who manage soccer referees."""
        from core.roles import Sport

        return self.staff.everything or Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER)

    def detail_emails(self):
        """Use the same recipient boundary for the table, details and row actions."""
        return self.mail_emails()


# ---------------------------------------------------------------------------
# Compose
# ---------------------------------------------------------------------------


CONFIRM_FIELD = "confirm_recipients"


def _recipients(teams, *, mentors_only) -> tuple[dict, int]:
    """``({(team pk, lower-cased address): team}, teams without a matching contact)``.

    Preserves each team's variables and portal link. Shared contacts receive one
    message for each selected team, never duplicate copies for one.
    """
    recipients = {}
    skipped = 0
    for team in teams:
        contacts = [c for c in team.contacts.all() if not mentors_only or c.kind == "mentor"]
        if not contacts:
            skipped += 1
        for contact in contacts:
            recipients[(team.pk, contact.email.lower())] = team
    return recipients, skipped


def _limit_reviews(view, rule):
    """ "Remind reviewers" names open reviews of the caller's own mail leagues only."""
    reviews = rule.get("reviews")
    if reviews:
        mine = set(view.mail_leagues().values_list("pk", flat=True))
        # No league named means all of the caller's own, never the whole tournament.
        reviews["leagues"] = [pk for pk in (reviews["leagues"] or mine) if pk in mine]


class MailComposeView(_MailScopeMixin, View):
    """GET: team picker (plain multi-select checkboxes — Teams' filter-chip
    UI has not landed in ``templates/team/list_all.html`` yet, so there is
    no chip markup to reuse; this is the documented fallback) + template
    picker (``?template=<pk>`` prefills subject/body) + subject/body
    fields. POST sends one email per unique selected contact address. Each
    selected team keeps its own variables and portal link. A send to
    more than one team first shows a confirm page with the recipient count; the
    server re-checks that count (``CONFIRM_FIELD``) before sending. A send to
    one team's contacts needs no confirm.

    Each SMTP operation is bounded by ``EMAIL_TIMEOUT``; the whole batch by
    ``MAIL_BATCH_SECONDS`` (kept below the gunicorn worker timeout). Teams
    not reached before the deadline get no OutboundEmail row and are
    reported, so the host can resend to exactly those.
    """

    template_name = "mail/compose.html"
    confirm_template_name = "mail/compose_confirm.html"

    ACTIONS = {
        "send_now": "Send now",
        "send_fixed": "Send to these recipients at",
        "send_rule": "Send to everyone who matches at",
        "save_draft": "Save as draft",
    }

    # --- who may be mailed ------------------------------------------------------------------

    def _scope(self) -> dict:
        """What the caller may mail, stored in the rule so a scheduled send keeps to it."""
        everything = self.staff.everything
        return {
            "leagues": list(self.mail_leagues().values_list("pk", flat=True)),
            "referees": everything or "soccer" in self.mail_sports(),
            "people": everything,
        }

    def _evaluate(self, rule):
        from core.mail.recipients import evaluate

        return evaluate({"scope": self._scope(), **rule}, tournament=self.tournament)

    # --- the form's starting point ----------------------------------------------------------

    def _draft(self, request):
        draft_id = request.POST.get("draft") or request.GET.get("draft")
        if parse_pk(draft_id) is None:
            return None
        drafts = Mailing.objects.filter(
            pk=parse_pk(draft_id), tournament=self.tournament, status=Mailing.Status.DRAFT
        )
        if not self.staff.everything:
            drafts = drafts.filter(created_by=request.user)
        return drafts.first()

    def _team_audience(self, team_ids=(), league=None) -> dict:
        """The audience of these teams (and of a league's whole team list): one teams section per
        discipline, so the shared tree can tick them."""
        from core.models import Team

        team_ids = list(team_ids)
        by_discipline: dict[str, dict] = {}
        if league is not None and not team_ids:
            by_discipline[league.league_type] = {"leagues": [league.pk], "teams": []}
        for team in Team.objects.filter(
            pk__in=team_ids, league__tournament=self.tournament
        ).select_related("league"):
            section = by_discipline.setdefault(
                team.league.league_type, {"leagues": [], "teams": []}
            )
            section["teams"].append(team.pk)
        return {
            "sections": [
                {
                    "kind": "teams",
                    "discipline": discipline,
                    "all": False,
                    "leagues": sorted(part["leagues"]),
                    "teams": sorted(part["teams"]),
                    "contacts": ["member", "mentor"],
                }
                for discipline, part in sorted(by_discipline.items())
            ]
        }

    def _purpose_initial(self, request, purpose):
        """``?purpose=handin_reminder&league=<pk>[&teams=<pk>...]``: the tournament's saved text
        of that purpose, to the league's teams (or only the listed ones). A reminder to a whole
        league starts on "still has to hand in"; one to listed teams reaches exactly those."""
        text = ensure_mail_texts(self.tournament)[purpose]
        league = self.tournament.leagues.filter(pk=parse_pk(request.GET.get("league")) or 0).first()
        wanted = {pk for v in request.GET.getlist("teams") if (pk := parse_pk(v)) is not None}
        reminder = purpose == MailTemplate.Purpose.HANDIN_REMINDER and not wanted
        return {
            "subject": text.subject,
            "html_body": text.html_body,
            "purpose": purpose,
            "audience": self._team_audience(sorted(wanted), league),
            "handin": "missing" if reminder else "any",
        }

    def _reviewers_initial(self, request):
        """``?reviewers=<user pk,...>[&league=<pk>...][&item=<document name>]``: the reminder to
        reviewers with unfinished reviews. Only a listed user who still owes a review in the
        league/document scope is addressed; the text lists each one's own open reviews."""
        from core import audience as aud
        from core.mail.texts import REVIEWER_REMINDER
        from documents.submissions import pending_reviewers

        listed = {
            pk
            for raw in request.GET.getlist("reviewers")
            for v in raw.split(",")
            if (pk := parse_pk(v)) is not None
        }
        leagues = self.mail_leagues()
        league_ids = [pk for v in request.GET.getlist("league") if (pk := parse_pk(v)) is not None]
        if league_ids:
            leagues = leagues.filter(pk__in=league_ids)
        scope_ids = list(leagues.values_list("pk", flat=True))
        item = request.GET.get("item") or ""
        owing = {
            user.pk
            for user in pending_reviewers(self.tournament, list(leagues), item=item or None)
            if user.pk in listed
        }
        audience = aud.empty()
        audience["people"] = sorted(owing)
        subject, html_body = REVIEWER_REMINDER
        return {
            "subject": subject,
            "html_body": html_body,
            "audience": audience,
            "handin": "any",
            "reviews": {"leagues": scope_ids, "item": item},
        }

    def _initial(self, request):
        draft = self._draft(request)
        if draft is not None:  # Drafts -> Open: the editor, filled in from the saved row
            rule = dict(draft.recipient_rule or {})
            team_ids = sorted({r["team_id"] for r in draft.fixed_recipients if r.get("team_id")})
            if rule.get("audience") is None:
                rule = {"audience": self._team_audience(team_ids), "handin": "any", "items": []}
            return {
                "subject": draft.subject,
                "html_body": draft.html_body,
                "plain_body": draft.plain_body,
                "teams": list(
                    self.mail_teams().filter(pk__in=team_ids).values_list("pk", flat=True)
                ),
                "purpose": draft.purpose,
                "audience": rule.get("audience") or {},
                "handin": rule.get("handin") or "any",
                "items": rule.get("items") or [],
                "excluded": rule.get("excluded") or [],
                "reviews": rule.get("reviews"),
            }
        if request.GET.getlist("reviewers"):
            return self._reviewers_initial(request)
        if request.GET.get("purpose") in MailTemplate.Purpose.values:
            return self._purpose_initial(request, request.GET["purpose"])
        if request.GET.getlist("teams"):
            # ``?teams=``: the hand-in filter page's "Mail the selected teams".
            wanted = sorted(
                pk for v in request.GET.getlist("teams") if (pk := parse_pk(v)) is not None
            )
            return {"audience": self._team_audience(wanted), "handin": "any"}
        template_id = request.GET.get("template")
        if not template_id:
            return {}
        template = _template_pool(self.tournament).filter(pk=template_id).first()
        if template is None:
            return {}
        return {
            "subject": template.subject,
            "html_body": template.html_body,
            "purpose": template.purpose,
        }

    def _context(self, form, *, initial=None, draft=None):
        import json

        from documents.submissions import document_names

        initial = initial if initial is not None else {}
        if not self.tournament.is_archived:
            ensure_mail_texts(self.tournament)  # the saved texts are always in the picker
        groups = template_groups(self.tournament)
        rule = {
            "audience": initial.get("audience") or {},
            "handin": initial.get("handin") or "any",
            "items": initial.get("items") or [],
            "excluded": initial.get("excluded") or [],
        }
        return {
            "tournament": self.tournament,
            "form": form,
            "template_groups": groups,
            "templates_json": json.dumps(
                {
                    str(t.pk): {
                        "subject": t.subject,
                        "html_body": t.html_body,
                        "purpose": t.purpose,
                        "name": t.name,
                    }
                    for g in groups
                    for t in g["templates"]
                }
            ),
            "rule_json": json.dumps(rule),
            "review_scope": initial.get("reviews"),
            "handin_items": document_names(self.tournament),
            "handin": rule["handin"],
            "handin_checked": rule["items"],
            "draft": draft,
            "draft_saved_by": (
                draft.created_by.get_full_name() or draft.created_by.email
                if draft is not None and draft.created_by
                else ""
            ),
            "tz_name": self.tournament.timezone,
            "actions": self.ACTIONS,
        }

    def get(self, request, *args, **kwargs):
        initial = self._initial(request)
        form = MailComposeForm(
            teams=self.mail_teams(),
            tournament=self.tournament,
            scope=self._scope(),
            initial={
                k: v
                for k, v in initial.items()
                if k in ("subject", "html_body", "plain_body", "teams", "purpose", "audience")
            },
        )
        return render(
            request,
            self.template_name,
            self._context(form, initial=initial, draft=self._draft(request)),
        )

    # --- sending ----------------------------------------------------------------------------

    def _confirm_context(self, form, action, count, result, text):
        resent = [
            (key, values)
            for key, values in self.request.POST.lists()
            if key not in ("csrfmiddlewaretoken", CONFIRM_FIELD)
        ]
        first_team = result["teams"][0] if result["teams"] else None
        return {
            "tournament": self.tournament,
            "form": form,
            "action_label": self.ACTIONS[action],
            "action_text": text,
            "teams": result["teams"],
            "others": result["others"],
            "recipient_count": count,
            "address_count": len({e["email"].lower() for e in result["rows"]}),
            "sample": render_preview(
                self.tournament,
                form.cleaned_data["subject"],
                form.cleaned_data["html_body"],
                form.cleaned_data["plain_body"],
                team=first_team,
            ),
            "skipped": result["skipped"],
            "confirm_field": CONFIRM_FIELD,
            "hidden_fields": [(key, value) for key, values in resent for value in values],
        }

    def _resolve(self, request, form):
        """``(rule, result)``: the people the posted form reaches. ``result`` has ``rows``
        (``{"email", "team_id"}``), ``teams`` (the teams reached), ``others`` (how many addresses
        are not a team's), ``skipped`` (teams without a contact) and ``recipients``
        (``{(team pk, address): team}`` for the teams)."""
        from core.mail.recipients import rule_from_post

        if "audience" in request.POST or "teams_shown" in request.POST:
            rule = rule_from_post(request.POST, self.tournament)
            _limit_reviews(self, rule)
            rule["scope"] = self._scope()
            shown = request.POST.get("teams_shown") and True
            if shown:
                ticked = {t.pk for t in form.cleaned_data["teams"]}
                matching = self._evaluate(rule)
                rule["excluded"] = [h.team.pk for h in matching.teams if h.team.pk not in ticked]
            found = self._evaluate(rule)
            teams = {h.team.pk: h.team for h in found.teams}
            recipients = {}
            for hit in found.teams:
                for kind, email in hit.contacts:
                    if kind == "mentor" or not form.cleaned_data["mentors_only"]:
                        recipients[(hit.team.pk, email)] = hit.team
            rows = [{"email": email, "team_id": pk} for (pk, email) in recipients] + [
                row for row in found.addresses() if row["team_id"] is None
            ]
            return rule, {
                "rows": rows,
                "teams": list(teams.values()),
                "others": sum(1 for r in rows if r["team_id"] is None),
                "skipped": len(found.skipped_teams),
                "recipients": recipients,
                "other_emails": [r["email"] for r in rows if r["team_id"] is None],
            }
        teams = list(form.cleaned_data["teams"])
        recipients, skipped = _recipients(teams, mentors_only=form.cleaned_data["mentors_only"])
        return None, {
            "rows": [{"email": e, "team_id": pk} for (pk, e) in recipients],
            "teams": teams,
            "others": 0,
            "skipped": skipped,
            "recipients": recipients,
            "other_emails": [],
        }

    def _send_at(self, request, action):
        """The aware time of a "send at" button, or ``None`` when it is missing or not ahead."""
        from datetime import datetime

        from django.utils import timezone

        from core.models import tournament_tz

        raw = (
            request.POST.get("send_at_fixed" if action == "send_fixed" else "send_at_rule") or ""
        ).strip()
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
            try:
                when = datetime.strptime(raw, fmt).replace(tzinfo=tournament_tz(self.tournament))
            except ValueError:
                continue
            return when if when > timezone.now() else None
        return None

    def _rerender(self, request, form, status=400):
        from core.mail.recipients import rule_from_post

        return render(
            request,
            self.template_name,
            self._context(
                form,
                initial={
                    "audience": rule_from_post(request.POST, self.tournament)["audience"],
                    "handin": request.POST.get("handin") or "any",
                    "items": request.POST.getlist("items"),
                    "reviews": rule_from_post(request.POST).get("reviews"),
                },
                draft=self._draft(request),
            ),
            status=status,
        )

    def post(self, request, *args, **kwargs):
        form = MailComposeForm(
            request.POST,
            teams=self.mail_teams(),
            tournament=self.tournament,
            scope=self._scope(),
        )
        if not form.is_valid():
            return self._rerender(request, form)
        action = request.POST.get("action") or "send_now"
        if action not in self.ACTIONS:
            action = "send_now"

        subject_raw = form.cleaned_data["subject"]
        html_raw = sanitize_host_html(form.cleaned_data["html_body"])
        plain_raw = form.cleaned_data["plain_body"] or html_to_text(html_raw)
        rule, found = self._resolve(request, form)
        draft = self._draft(request)
        user = request.user if request.user.is_authenticated else None

        if action == "save_draft":
            return self._save_draft(
                request, draft, rule, found, subject_raw, html_raw, plain_raw, form
            )

        if not found["rows"]:
            form.add_error(None, "Nobody would get this message: pick who it is for first.")
            return self._rerender(request, form)
        when = None
        if action in ("send_fixed", "send_rule"):
            when = self._send_at(request, action)
            if when is None:
                form.add_error(None, "Give a time in the future for the scheduled send.")
                return self._rerender(request, form)

        # Mass mail: more than one team's worth of recipients, any scheduled send, or anyone
        # who is not a team needs an explicit confirm. The count is recomputed here and must
        # match what the confirm page showed, so a stale confirmation is shown again.
        count = len(found["rows"])
        needs_confirm = len(found["teams"]) > 1 or found["others"] or when is not None
        if needs_confirm and request.POST.get(CONFIRM_FIELD) != str(count):
            from core.mail.recipients import describe

            if when is not None:
                where = when.astimezone(tournament_tz_of(self.tournament)).strftime(
                    "%a %-d %b %H:%M"
                )
                text = (
                    f"Queued for {where}: {describe(rule, self.tournament)}. The list is worked out again at that time."
                    if action == "send_rule"
                    else f"Queued for {where}: these {count} recipients. The list is fixed now."
                )
            else:
                text = f"Send now to {len(found['teams'])} teams ({count} addresses)."
            return render(
                request,
                self.confirm_template_name,
                self._confirm_context(form, action, count, found, text),
            )

        mailing = self._mailing_for(draft, user)
        mailing.subject, mailing.html_body, mailing.plain_body = subject_raw, html_raw, plain_raw
        mailing.purpose = form.cleaned_data.get("purpose") or ""
        mailing.recipient_rule = rule or {}
        mailing.fixed = action != "send_rule"
        mailing.fixed_recipients = found["rows"] if mailing.fixed else []
        if when is not None:
            mailing.send_at = when
            mailing.status = Mailing.Status.SCHEDULED
            mailing.save()
            messages.success(
                request,
                f"Queued for {when.astimezone(tournament_tz_of(self.tournament)):%a %-d %b %H:%M}. See Outgoing messages.",
            )
            return redirect("tournament:mail_outgoing", slug=self.tournament.slug)
        mailing.send_at = None
        mailing.status = Mailing.Status.SENDING
        mailing.save()
        sent, errors, unsent = self._deliver(
            request, mailing, found, form, subject_raw, html_raw, plain_raw
        )
        mailing.status = Mailing.Status.SENT
        mailing.save(update_fields=["status", "updated_at"])
        _report_compose_result(
            request, sent=sent, errors=errors, skipped=found["skipped"], unsent=unsent
        )
        return redirect("tournament:mail_outgoing", slug=self.tournament.slug)

    def _mailing_for(self, draft, user):
        """The draft being edited is the row that is sent or queued (it leaves Drafts); else a new one."""
        if draft is not None:
            return draft
        return Mailing(tournament=self.tournament, created_by=user)

    def _save_draft(self, request, draft, rule, found, subject_raw, html_raw, plain_raw, form):
        mailing = self._mailing_for(draft, request.user if request.user.is_authenticated else None)
        mailing.subject, mailing.html_body, mailing.plain_body = subject_raw, html_raw, plain_raw
        mailing.purpose = form.cleaned_data.get("purpose") or ""
        if rule is not None:
            mailing.recipient_rule, mailing.fixed, mailing.fixed_recipients = rule, False, []
        else:
            mailing.recipient_rule, mailing.fixed = {}, True
            mailing.fixed_recipients = found["rows"]
        mailing.send_at = None
        mailing.status = Mailing.Status.DRAFT
        mailing.save()
        count = Mailing.objects.filter(
            tournament=self.tournament, status=Mailing.Status.DRAFT
        ).count()
        messages.success(request, f"Saved to Drafts ({count}).")
        return redirect("tournament:mail_drafts", slug=self.tournament.slug)

    def _deliver(self, request, mailing, found, form, subject_raw, html_raw, plain_raw):
        sent = errors = unsent = 0
        deadline = time.monotonic() + settings.MAIL_BATCH_SECONDS
        connection = get_connection()
        _open_connection(connection)
        try:
            from core.mail.recipients import open_reviews

            reviews = open_reviews(mailing.recipient_rule, self.tournament)
            deadlines = _batch_deadlines(
                found["recipients"].values(), self.tournament, (subject_raw, html_raw, plain_raw)
            )
            for (_team_pk, email), team in found["recipients"].items():
                if time.monotonic() >= deadline:
                    unsent += 1
                    continue
                tracking_token = secrets.token_urlsafe(32)
                variables = _build_variables(
                    team,
                    self.tournament,
                    reviews.get(email.lower(), ""),
                    (subject_raw, html_raw, plain_raw),
                    deadlines,
                )
                portal_value, click_map = portal_link(
                    team,
                    tracking_token,
                    (subject_raw, html_raw, plain_raw),
                    request.build_absolute_uri,
                )
                variables["portal_url"] = portal_value
                outbound = self._queue_row(
                    request,
                    mailing,
                    form,
                    email,
                    tracking_token,
                    variables,
                    click_map,
                    subject_raw,
                    html_raw,
                    plain_raw,
                    team=team,
                )
                send_outbound_email(outbound, connection=connection)
                if outbound.status == OutboundEmail.Status.ERROR:
                    errors += 1
                else:
                    sent += 1
            for email in dict.fromkeys(found["other_emails"]):
                if time.monotonic() >= deadline:
                    unsent += 1
                    continue
                tracking_token = secrets.token_urlsafe(32)
                variables = {
                    "team_name": "",
                    "team_id": "",
                    "tournament_name": self.tournament.name,
                    "league_name": "",
                    "deadline": "",
                    "portal_url": "",
                    "open_reviews": reviews.get(email.lower(), ""),
                }
                outbound = self._queue_row(
                    request,
                    mailing,
                    form,
                    email,
                    tracking_token,
                    variables,
                    {},
                    subject_raw,
                    html_raw,
                    plain_raw,
                    team=None,
                )
                send_outbound_email(outbound, connection=connection)
                if outbound.status == OutboundEmail.Status.ERROR:
                    errors += 1
                else:
                    sent += 1
        finally:
            connection.close()
        return sent, errors, unsent

    def _queue_row(
        self,
        request,
        mailing,
        form,
        email,
        tracking_token,
        variables,
        click_map,
        subject_raw,
        html_raw,
        plain_raw,
        *,
        team,
    ):
        outbound = OutboundEmail.objects.create(
            tournament=self.tournament,
            mailing=mailing,
            team=team,
            sport=team.league.league_type if team is not None else "",
            team_name=team.name if team is not None else "",
            tracking_token=tracking_token,
            to_email=email,
            subject=render_template(subject_raw, variables),
            html_body=_append_open_pixel(
                render_template(html_raw, variables, html=True), request, tracking_token
            ),
            plain_body=render_template(plain_raw, variables),
            status=OutboundEmail.Status.QUEUED,
            click_map=click_map,
            kind=form.cleaned_data["purpose"] or OutboundEmail.Kind.COMPOSE,
        )
        outbound.record_event("queued")
        return outbound


def tournament_tz_of(tournament):
    from core.models import tournament_tz

    return tournament_tz(tournament)


class MailRecipientsView(_MailScopeMixin, View):
    """POST the compose form's who-fields: the recipients block (the matching teams with their
    missing items, a line for the other sections) as an HTML fragment. Nothing is saved."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        from core.mail.recipients import evaluate, rule_from_post

        rule = rule_from_post(request.POST, self.tournament)
        _limit_reviews(self, rule)
        excluded = {pk for v in request.POST.getlist("excluded") if (pk := parse_pk(v)) is not None}
        scope = {
            "leagues": list(self.mail_leagues().values_list("pk", flat=True)),
            "referees": self.staff.everything or "soccer" in self.mail_sports(),
            "people": self.staff.everything,
        }
        found = evaluate({**rule, "scope": scope}, tournament=self.tournament)
        mentors_only = bool(request.POST.get("mentors_only"))
        rows = []
        for hit in found.teams:
            kinds = [e for k, e in hit.contacts if k == "mentor" or not mentors_only]
            rows.append(
                {
                    "team": hit.team,
                    "missing": hit.missing,
                    "members": sum(1 for k, _ in hit.contacts if k == "member"),
                    "mentors": sum(1 for k, _ in hit.contacts if k == "mentor"),
                    "addresses": len(kinds),
                    "included": hit.team.pk not in excluded,
                }
            )
        included = [r for r in rows if r["included"]]
        other = []
        if found.referees:
            other.append(f"Referees ({len(found.referees)})")
        if found.volunteers:
            other.append(f"Volunteers ({len(found.volunteers)})")
        other += [u["name"] for u in found.users if u["name"]]
        return render(
            request,
            "mail/_compose_recipients.html",
            {
                "rows": rows,
                "match_count": len(rows),
                "address_count": sum(r["addresses"] for r in included)
                + len(found.referees)
                + len(found.volunteers)
                + len(found.users),
                "unticked": len(rows) - len(included),
                "other": other,
                "show_handin": rule["handin"] != "any",
            },
        )


class MailDetailView(_MailScopeMixin, DetailView):
    """One email's rendered ``html_body``/``plain_body`` + its event log."""

    model = OutboundEmail
    template_name = "mail/detail.html"
    context_object_name = "email"

    def get_queryset(self):
        return self.detail_emails().select_related("team")


# ---------------------------------------------------------------------------
# Host: template manager
# ---------------------------------------------------------------------------


class _MailTemplatesMixin(CapabilityRequiredMixin):
    """Templates carry no sport: any committee may use and manage every one of them."""

    required_caps = Cap.MAIL_TEMPLATES_MANAGE


class MailTemplateListView(_MailTemplatesMixin, TemplateView):
    template_name = "mail/template_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["groups"] = template_groups(self.tournament)
        ctx["templates"] = [t for g in ctx["groups"] for t in g["templates"]]
        return ctx


class MailTemplateCreateView(_MailTemplatesMixin, View):
    template_name = "mail/template_form.html"

    def _context(self, form):
        return {"tournament": self.tournament, "form": form, "mail_template": None}

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context(MailTemplateForm()))

    def post(self, request, *args, **kwargs):
        form = MailTemplateForm(request.POST)
        if form.is_valid():
            template = form.save(commit=False)
            template.tournament = self.tournament
            template.is_system = False
            template.save()
            messages.success(request, "Template created.")
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        return render(request, self.template_name, self._context(form), status=400)


class SaveAsTemplateView(_MailTemplatesMixin, View):
    """POST name + subject + body: a new template owned by the tournament, for the compose
    screen's "Save as template…" (P-M14b). Answers JSON (``id``, ``name``) when the caller asks
    for it, otherwise goes back to the template list. A name already used gets a number."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        name = " ".join((request.POST.get("name") or "").split())[:120]
        subject = (request.POST.get("subject") or "").strip()[:255]
        wants_json = "application/json" in request.headers.get("Accept", "")
        if not name or not subject:
            error = "Give the template a name and a subject."
            if wants_json:
                return JsonResponse({"error": error}, status=400)
            messages.error(request, error)
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        taken = set(
            MailTemplate.objects.filter(
                Q(tournament=self.tournament) | Q(tournament__isnull=True)
            ).values_list("name", flat=True)
        )
        unique, n = name, 1
        while unique in taken:
            n += 1
            suffix = f" ({n})"
            unique = f"{name[: 120 - len(suffix)]}{suffix}"
        template = MailTemplate.objects.create(
            tournament=self.tournament,
            name=unique,
            subject=subject,
            html_body=sanitize_host_html(request.POST.get("html_body") or ""),
            is_system=False,
            created_by=request.user if request.user.is_authenticated else None,
        )
        if wants_json:
            return JsonResponse({"id": template.pk, "name": template.name}, status=201)
        messages.success(request, f"Saved the template {template.name}.")
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)


class SaveAsSavedTextView(_MailTemplatesMixin, View):
    """POST subject + body for one purpose: writes the tournament's saved text back
    ("Save as the saved text" on the compose screen). Answers JSON."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        text = ensure_mail_texts(self.tournament).get(request.POST.get("purpose"))
        subject = (request.POST.get("subject") or "").strip()
        if text is None or not subject:
            return JsonResponse({"error": "Pick a saved text and give it a subject."}, status=400)
        text.subject = subject[:255]
        text.html_body = sanitize_host_html(request.POST.get("html_body") or "")
        text.save(update_fields=["subject", "html_body"])
        return JsonResponse({"name": text.name})


class MailTemplateEditView(_MailTemplatesMixin, View):
    """Edit a tournament-scoped template. System templates
    (``is_system=True``) are read-only by deliberate choice (see module
    docstring / ``core.mail.models.MailTemplate``) — no in-place edit, no
    per-tournament fork; reachable here (via the pooled queryset that also
    contains system rows, same as the picker) purely so the 403 is
    explicit and intentional rather than an incidental 404 from a
    narrower queryset.
    """

    template_name = "mail/template_form.html"

    def _template(self):
        template = get_object_or_404(_template_pool(self.tournament), pk=self.kwargs["pk"])
        if template.is_system:
            raise NotGrantableDenied("System templates are read-only.")
        return template

    def _context(self, template, form):
        return {"tournament": self.tournament, "form": form, "mail_template": template}

    def get(self, request, *args, **kwargs):
        template = self._template()
        form = MailTemplateForm(instance=template)
        return render(request, self.template_name, self._context(template, form))

    def post(self, request, *args, **kwargs):
        template = self._template()
        form = MailTemplateForm(request.POST, instance=template)
        if form.is_valid():
            form.save()
            messages.success(request, "Template saved.")
            return redirect("tournament:mail_template_list", slug=self.tournament.slug)
        return render(request, self.template_name, self._context(template, form), status=400)


class MailTemplateDeleteView(_MailTemplatesMixin, View):
    """POST-only one-click delete (mirrors ``StageEntryWithdrawView``'s
    action-button shape). System templates can never be deleted."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        template = get_object_or_404(_template_pool(self.tournament), pk=self.kwargs["pk"])
        if template.is_system:
            raise NotGrantableDenied("System templates cannot be deleted.")
        template.delete()
        messages.success(request, "Template deleted.")
        return redirect("tournament:mail_template_list", slug=self.tournament.slug)


# ---------------------------------------------------------------------------
# Public: click / open tracking (unauthenticated — tracking_token IS the
# security boundary; never 500s, never distinguishes a garbage token in
# the response).
# ---------------------------------------------------------------------------


class MailClickTrackingView(View):
    def get(self, request, token, link_key, *args, **kwargs):
        outbound = OutboundEmail.objects.filter(tracking_token=token).first()
        target = (outbound.click_map or {}).get(link_key) if outbound else None
        if outbound is None or not target:
            return redirect(_CLICK_FALLBACK_REDIRECT)
        new_status = (
            OutboundEmail.Status.CLICKED
            if outbound.status not in (OutboundEmail.Status.CLICKED, OutboundEmail.Status.ERROR)
            else None
        )
        outbound.record_event("clicked", status=new_status)
        return redirect(target)


class MailOpenTrackingView(View):
    def get(self, request, token, *args, **kwargs):
        outbound = OutboundEmail.objects.filter(tracking_token=token).first()
        if outbound is not None:
            new_status = (
                OutboundEmail.Status.OPENED
                if outbound.status == OutboundEmail.Status.SENT
                else None
            )
            outbound.record_event("opened", status=new_status)
        return HttpResponse(_TRACKING_PIXEL_GIF, content_type="image/gif")
