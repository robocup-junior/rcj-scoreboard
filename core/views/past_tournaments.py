"""The site's list of RoboCup tournaments volunteers can say they have been to (site admins)."""

from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView, UpdateView

from core.concurrency import ModelForm
from core.models import PastTournament
from core.shorturl import SiteAdminRequiredMixin
from core.web.crud import FailedSaveStatusMixin


class PastTournamentForm(ModelForm):
    class Meta:
        model = PastTournament
        fields = ["name", "year"]
        help_texts = {
            "name": _(
                "As volunteers should read it, for example “RoboCup 2023 - Bordeaux, France”."
            )
        }


class PastTournamentAdminMixin(SiteAdminRequiredMixin):
    denied_message = _("Only site admins can change the list of past tournaments.")


class PastTournamentListView(PastTournamentAdminMixin, ListView):
    template_name = "past_tournaments/list.html"
    context_object_name = "past_tournaments"
    model = PastTournament


class _FormMixin(PastTournamentAdminMixin, FailedSaveStatusMixin, SuccessMessageMixin):
    form_class = PastTournamentForm
    model = PastTournament
    template_name = "past_tournaments/form.html"
    context_object_name = "past_tournament"
    success_url = reverse_lazy("core:past_tournament_list")
    http_method_names = ["get", "post", "head", "options"]


class PastTournamentCreateView(_FormMixin, CreateView):
    success_message = _("Past tournament added.")


class PastTournamentEditView(_FormMixin, UpdateView):
    success_message = _("Past tournament saved.")

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class PastTournamentDeleteView(PastTournamentAdminMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, pk):
        get_object_or_404(PastTournament, pk=pk).delete()
        messages.success(request, gettext("Past tournament deleted. Answers that name it stay."))
        return redirect("core:past_tournament_list")
