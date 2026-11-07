def view_as_team(request):
    """The View as team banner's data, set on the request by ``TeamPortalMixin`` (else ``None``)."""
    return {"view_as_team": getattr(request, "view_as_team", None)}
