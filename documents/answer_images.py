"""Serving the inline images of a team's rich-text answer."""

from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.views.generic import View

from core.mixins import TournamentScopedMixin
from documents.models import SubmissionImage


class AnswerImageView(TournamentScopedMixin, View):
    """Serve one inline answer image by its unguessable ``access_key``.

    The same stored answer HTML is shown to the team, hosts and reviewers (reviewers may have no
    tournament membership), so the URL itself is the capability: no session/visibility gate. A
    direct MEDIA_URL link would not work in production (no media route outside DEBUG). The key
    must belong to an image in this URL's tournament; anything else 404s."""

    def get(self, request, *args, **kwargs):
        image = get_object_or_404(
            SubmissionImage,
            access_key=kwargs["key"],
            submission__team__league__tournament=self.tournament,
        )
        try:
            return FileResponse(image.file.open("rb"))
        except FileNotFoundError as exc:
            raise Http404("Answer image is missing from storage.") from exc
