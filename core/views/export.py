"""One private download for the organizers, including while the tournament is archived."""

from tempfile import TemporaryFile

from django.http import FileResponse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.setup.tournament_export import write_export


@method_decorator(never_cache, name="dispatch")
class TournamentExportView(CapabilityRequiredMixin, View):
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get(self, request, **kwargs):
        # The activity history can be large. FileResponse closes the temporary file after sending.
        file = TemporaryFile()  # noqa: SIM115
        try:
            write_export(file, self.tournament)
            file.seek(0)
            return FileResponse(
                file,
                content_type="application/zip",
                as_attachment=True,
                filename=f"{self.tournament.slug}.zip",
            )
        except Exception:
            file.close()
            raise
