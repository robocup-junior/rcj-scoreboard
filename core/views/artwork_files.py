"""Downloads of the tournament's badge and standings artwork files (#748): the current ones, the
uploaded originals and the replaced ones Activity still names."""

from pathlib import PurePosixPath

from django.core.files.storage import default_storage
from django.http import FileResponse, Http404
from django.views import View

from core.artwork_files import CONTENT_TYPES, owned
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap


class ArtworkFileView(CapabilityRequiredMixin, View):
    """One artwork file of this tournament, always as an attachment: an original is a file a
    host uploaded, and the browser must never render it on this site."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def get(self, request, *args, **kwargs):
        name = self.kwargs["file"]
        if not owned(name, self.tournament.pk):
            raise Http404
        try:
            handle = default_storage.open(name, "rb")
        except FileNotFoundError:
            raise Http404 from None
        path = PurePosixPath(name)
        response = FileResponse(
            handle, as_attachment=True, filename=path.name, content_type=CONTENT_TYPES[path.suffix]
        )
        response["X-Content-Type-Options"] = "nosniff"
        return response
