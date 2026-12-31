"""What the pages of a region share: the region from the address, the access check, and the
helpers that guard a write against a page shown before somebody else saved."""

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.shortcuts import get_object_or_404

from core.concurrency import Stale, check_token, token_for
from core.sign_in import SignInRequired
from regional import access
from regional.models import Region


class RegionMixin:
    """Loads ``self.region`` and ``self.standing`` and answers 404 to anyone below ``need``.

    Pages open to the public (``need = access.PUBLIC``) take anonymous visitors; every other
    page sends them to sign in first (a fetch caller gets the JSON 401 of ``core.sign_in``).
    """

    need = access.PARTICIPANT

    def dispatch(self, request, *args, **kwargs):
        if self.need != access.PUBLIC and not request.user.is_authenticated:
            raise SignInRequired
        self.region, self.standing = access.region_for(request.user, kwargs["slug"], self.need)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(region=self.region, standing=self.standing, **kwargs)


def with_tokens(rows) -> list:
    """The rows, each carrying the ``token`` its action buttons post back."""
    rows = list(rows)
    for row in rows:
        row.token = token_for(row)
    return rows


def write_if_current(request, obj, change) -> bool:
    """Run ``change`` on the locked row unless it was saved since the page was shown; the
    person is then told and nothing is written."""
    try:
        with transaction.atomic():
            current = type(obj).objects.select_for_update().get(pk=obj.pk)
            check_token(current, request.POST.get("token"))
            change(current)
    except Stale as exc:
        messages.error(request, str(exc))
        return False
    return True


class AtomicPostMixin:
    """Validates and saves in one transaction, so a form's token is checked under a lock."""

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            return super().post(request, *args, **kwargs)


class OpenRegionMixin:
    """A page any signed-in person may use on a region that was not declined."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        self.region = get_object_or_404(
            Region.objects.exclude(state=Region.State.DECLINED), slug=kwargs["slug"]
        )
        self.standing = access.standing(self.region, request.user)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(region=self.region, standing=self.standing, **kwargs)
