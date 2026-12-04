"""The team's document page: the question tree with the live draft, read-only when the document
can no longer be edited. The page only reads; answers are saved through ``documents.portal_api``
and handed in with ``documents.submit``."""

import re

from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.generic import View

from core.roles import Cap
from documents.blocks import CABINET_LINK_RE, is_empty_answer, render_blocks
from documents.forms import DocumentFileUploadForm
from documents.models import DOCUMENT_FILE_QUESTION_TYPES, Document, Submission, items_for_team
from documents.portal import (
    AUTOSAVE_CHOICES,
    TeamPortalMixin,
    answer_file_url,
    autosave_seconds,
)
from documents.submit import status_of, written_length

#: "100-200 words", "100 to 200 words" (also with an en or em dash) in a question's title.
_WORD_RANGE_RE = re.compile(r"(\d+)\s*(?:-|\u2013|\u2014|to)\s*(\d+)\s*words?", re.IGNORECASE)


def _is_answered(entry):
    if entry["type"] in DOCUMENT_FILE_QUESTION_TYPES:
        return bool(entry["file"])
    return not is_empty_answer(entry["answer"])


def _file_info(config, team, entry, tournament):
    """What the upload widget shows of a question: the draft file (``None`` without one) and the
    formats and size it accepts."""
    stored = entry["file"]
    info = None
    if stored is not None:
        try:
            size = stored.file.size
        except OSError:
            size = None
        info = {
            "name": stored.original_name,
            "size": size,
            "url": answer_file_url(tournament, team, config, entry["question_id"]),
        }
    max_bytes, extensions = DocumentFileUploadForm(
        question_type=entry["type"], formats=config.file_formats, max_mb=config.max_file_mb
    ).limits()
    return {"info": info, "max_bytes": max_bytes, "extensions": extensions}


def prepare_form_blocks(config, team, tournament, blocks):
    """``blocks`` (from ``render_blocks``) with what the form page needs on top: per question
    ``answered``, ``word_range`` (from a title such as "100-200 words"), ``scale_values`` and
    ``upload``; per block ``answered_count``, ``total`` and ``complete`` (every required
    question answered, and something answered), the outline's tick and "2/4"."""
    for block in blocks:
        questions = [q for q in block["questions"] if q["type"] != "explanationOnly"]
        for entry in block["questions"]:
            entry["answered"] = _is_answered(entry)
            if entry["type"] == "input":
                found = _WORD_RANGE_RE.search(entry["title"])
                entry["word_range"] = (int(found[1]), int(found[2])) if found else None
            elif entry["type"] == "scale":
                scale = entry.get("scale") or {}
                entry["scale_values"] = list(range(scale.get("least", 1), scale.get("most", 5) + 1))
            elif entry["type"] in DOCUMENT_FILE_QUESTION_TYPES:
                entry["upload"] = _file_info(config, team, entry, tournament)
        required = [q for q in questions if q.get("required")]
        block["answered_count"] = sum(q["answered"] for q in questions)
        block["total"] = len(questions)
        block["complete"] = bool(block["answered_count"]) and all(q["answered"] for q in required)
    return blocks


def section_choices(blocks) -> list[tuple[str, str]]:
    """The phone's Sections pick list: one row per block ("✓ Title (2/3)"), jumping to it.
    static/js/portal_form.js keeps the ticks and counts current as answers change."""
    return [
        ("", "Sections…"),
        *(
            (
                f"block-{block.get('block_id') or n}",
                f"{'✓ ' if block['complete'] else ''}{block['title']}"
                + (f" ({block['answered_count']}/{block['total']})" if block["total"] else ""),
            )
            for n, block in enumerate(blocks, 1)
        ),
    ]


def render_item_description(config, team, tournament):
    """The document's description with every attached Cabinet file linked to the team's own
    portal download."""

    def swap(match):
        return reverse(
            "portal:cabinet_file",
            kwargs={
                "slug": tournament.slug,
                "team_pk": team.pk,
                "file_pk": int(match.group(1)),
            },
        )

    return mark_safe(CABINET_LINK_RE.sub(swap, config.description or ""))


class DocumentFormView(TeamPortalMixin, View):
    """Team-facing document page: ``config.blocks`` with the team's live draft, read-only (no
    form controls at all -- not a client-side ``disabled`` attribute) when not editable. The
    page only reads; answers are saved through ``documents.portal_api``."""

    http_method_names = ["get", "head", "options"]
    portal_tab = "documents"
    template_name = "portal/document.html"

    def _config(self):
        return get_object_or_404(items_for_team(self.team, on=True), pk=self.kwargs["pk"])

    def _portal_url(self, name):
        kwargs = {
            "slug": self.tournament.slug,
            "team_pk": self.team.pk,
            "pk": self.kwargs["pk"],
        }
        return reverse(name, kwargs=kwargs)

    def _document(self, config):
        # The Submission row is made the first time the team opens the page for writing.
        if self.tournament.is_archived:
            # Archived: no writes, so no row. An unsaved default stands in (nothing submitted).
            existing = Submission.objects.filter(team=self.team, document=config).first()
            return existing or Submission(team=self.team, document=config)
        document, _created = Submission.objects.get_or_create(team=self.team, document=config)
        return document

    def get(self, request, *args, **kwargs):
        config = self._config()
        document = self._document(config)
        editable = not self.tournament.is_archived and (
            self.staff_can(Cap.DOCS_CONFIGURE) or document.is_editable(config)
        )
        deadline = document.effective_deadline(config)
        past_deadline = document.is_late(config)
        if past_deadline and not document.is_editable(config):
            # Shut for teams since the deadline passed; staff still edit (View as team banner).
            self.note_closed_for_teams(deadline)
        blocks = prepare_form_blocks(
            config, self.team, self.tournament, render_blocks(config, document)
        )
        return render(
            request,
            self.template_name,
            self.portal_context(
                config=config,
                document=document,
                editable=editable,
                upload_image_url=self._portal_url("portal:document_upload_image"),
                past_deadline=past_deadline,
                blocks=blocks,
                section_choices=section_choices(blocks),
                autosave_seconds=autosave_seconds(request.user),
                autosave_choices=[(n, f"{n} s") for n in AUTOSAVE_CHOICES],
                autosave_setting_url=reverse(
                    "portal:autosave_setting",
                    kwargs={"slug": self.tournament.slug, "team_pk": self.team.pk},
                ),
                answer_url=self._portal_url("portal:answer"),
                submit_url=self._portal_url("portal:submit"),
                share_url=self._portal_url("portal:share"),
                status=status_of(document),
                # What the deadline watch needs: the instant, the server's clock (the page
                # counts from it, not from the visitor's), and whether the page closes itself
                # at the deadline (only for someone who is refused after it).
                deadline_iso=deadline.isoformat() if deadline else "",
                server_now_iso=timezone.now().isoformat(),
                closes_at_deadline=bool(
                    editable
                    and deadline
                    and config.late_policy == Document.LatePolicy.CLOSED
                    and not self.staff_can(Cap.DOCS_CONFIGURE)
                ),
                written_total=written_length(config, document.answers),
                description_html=render_item_description(config, self.team, self.tournament),
            ),
        )
