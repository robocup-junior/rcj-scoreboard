"""Robot and team photo upload, private streaming, and deletion views (split from
``inspection.team_views``)."""

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from django.views import View

from core.ids import parse_pk
from core.mixins import TournamentLockedPostMixin
from core.web.forms_rendering import form_error_text
from inspection.forms import PhotoForm
from inspection.models import Photo, Robot
from inspection.photo_slots import numbered, plan_of
from inspection.photos import ROBOT_PHOTO_MAX_BYTES
from inspection.service import tournament_today
from inspection.team_views import TeamInspectionMixin


def _wants_json(request) -> bool:
    return request.headers.get("X-Requested-With") == "fetch"


class PhotoUploadView(TournamentLockedPostMixin, TeamInspectionMixin, View):
    """Add a photo of a robot (``robot`` = its number) or, without one, of the team. ``fetch``
    callers get JSON, others a redirect back."""

    def shown_label(self, slot, occasion, raw_point, recorded):
        """The label the form showed for ``slot``. A point's or occasion's form lists its point's
        checklist as it is now, and two checklists may label one key differently; a stale form
        may still send a slot only the ``recorded`` plan (``plan_of``) asks for. ``post`` has
        checked that one of the plans asks for ``slot``."""
        point = self.recording_point(occasion, raw_point) if occasion or raw_point else None
        shown = point.checklist.photo_slots if point else ()
        return next(
            s["label"] for s in (*shown, *recorded.slots, *self.plan.slots) if s["key"] == slot
        )

    def fail(self, message, robot=None):
        if _wants_json(self.request):
            return JsonResponse({"ok": False, "error": message}, status=400)
        messages.error(self.request, _("Could not upload photo: %(reason)s") % {"reason": message})
        return self.redirect_to_team(robot)

    def post(self, request, *args, **kwargs):
        self.require_inspection()
        has_robot = request.POST.get("robot") or request.GET.get("robot")
        robot = self.posted_robot() if has_robot else None
        form = PhotoForm(request.POST, request.FILES)
        if not form.is_valid():
            return self.fail(form_error_text(form), robot)
        photo = form.save(commit=False)
        today = tournament_today(self.tournament)
        photo.uploaded_by = request.user
        photo.photo_date = today
        if robot is not None:
            inspections = robot.inspections.select_related("checklist_version")
            occasion = request.POST.get("occasion", "")
            point = parse_pk(request.POST.get("point", ""))
            if occasion:
                recorded = inspections.filter(occasion=occasion).first()
            elif point is not None:
                recorded = inspections.filter(
                    point_id=point, inspection_date=today, occasion=""
                ).first()
            else:
                recorded = inspections.filter(inspection_date=today).order_by("-pk").first()
            asked_plan = plan_of(recorded, self.plan)
            asked = asked_plan.keys
            is_other = photo.slot == Photo.SLOT_OTHER
            if not is_other and photo.slot not in asked and photo.slot not in self.plan.keys:
                return self.fail(_("that photo is not asked for on this team's checklists."), robot)
            photo.robot = robot
            photo.inspection = recorded if is_other or photo.slot in asked else None
        else:
            photo.slot = Photo.SLOT_OTHER  # the team photo has no slots
            photo.team = self.team
        photo.thumbnail.save(form.thumbnail.name, form.thumbnail, save=False)
        with transaction.atomic():
            # Uploads for one robot take turns, so two at once never count the same number.
            if robot is not None:
                # no_key: an inspection saved for the robot meanwhile need not wait.
                Robot.objects.select_for_update(no_key=True).filter(pk=robot.pk).first()
            photo.save()
            number = numbered([photo], robot)[0].number if robot is not None else None
        if robot is None:
            saved = _("Team photo saved")
        elif is_other:
            saved = _("Photo %(number)s saved") % {"number": number}
        else:
            label = self.shown_label(photo.slot, occasion, request.POST.get("point"), asked_plan)
            saved = (
                _("%(label)s saved")
                if label.lower().endswith("photo")
                else _("%(label)s photo saved")
            ) % {"label": label}
        message = f"{saved}."
        if request.POST.get("reduced"):
            message = _("%(saved)s (a reduced copy: the original was over %(size)s MB).") % {
                "saved": saved,
                "size": ROBOT_PHOTO_MAX_BYTES // (1024 * 1024),
            }
        if _wants_json(request):
            return JsonResponse(
                {
                    "ok": True,
                    "id": photo.pk,
                    "url": self.url(
                        "inspection:photo_image", team_pk=self.team.pk, photo_pk=photo.pk
                    ),
                    "thumb": self.url(
                        "inspection:photo_image", team_pk=self.team.pk, photo_pk=photo.pk
                    )
                    + "?variant=thumb",
                    "number": number,
                    "message": message,
                }
            )
        messages.success(request, message)
        return self.redirect_to_team(robot)


class _PhotoMixin(TeamInspectionMixin):
    def photo(self) -> Photo:
        return get_object_or_404(
            Photo, Q(robot__team=self.team) | Q(team=self.team), pk=self.kwargs["photo_pk"]
        )


class PhotoServeView(_PhotoMixin, View):
    """Stream a photo behind the inspection gate; MEDIA_URL is not served in production.

    ``?variant=thumb`` serves the thumbnail (the original when there is none yet).
    """

    def get(self, request, *args, **kwargs):
        photo = self.photo()
        field = (
            photo.thumbnail
            if request.GET.get("variant") == "thumb" and photo.thumbnail
            else photo.image
        )
        try:
            response = FileResponse(field.open("rb"))
            response["X-Content-Type-Options"] = "nosniff"
            return response
        except FileNotFoundError as exc:
            raise Http404("Photo file is missing from storage.") from exc  # not translated


class PhotoDeleteView(TournamentLockedPostMixin, _PhotoMixin, View):
    def post(self, request, *args, **kwargs):
        self.require_inspection()
        photo = self.photo()
        robot = photo.robot
        photo.delete()
        messages.success(request, _("Photo deleted."))
        return self.redirect_to_team(robot)
