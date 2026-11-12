"""The "Comms modules" step of the setup wizard (P-S12): the module registry as the last step."""

from core.models import League
from soccer.views.inspection import ModuleRegistryView


class SetupModulesView(ModuleRegistryView):
    """The registry on the wizard's last step: MAC, team (optional), label / robot number.

    Same form, saves and capabilities as the Inspection pages' registry; a save comes back here.
    """

    template_name = "setup/modules.html"

    def get_success_url(self):
        return self.url("tournament:setup_modules")

    def get_context_data(self, **kwargs):
        has_soccer = League.objects.filter(
            tournament=self.tournament, league_type=League.Type.SOCCER
        ).exists()
        return super().get_context_data(has_soccer=has_soccer, **kwargs)
