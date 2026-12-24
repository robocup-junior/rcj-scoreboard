"""What every page of a region shares: the region from the address and the access check."""

from core.sign_in import SignInRequired
from regional import access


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
