"""The dispatcher of a page whose forms post an ``action``."""

from django.http import HttpResponseBadRequest


class PostActions:
    """A form posts ``action``; ``do_<action>(request, *action_args(request))`` answers it. A name
    without a method is a 400. ``default_action``: what a form that names none means."""

    default_action = ""

    def action_args(self, request) -> tuple:
        """What every action of the page works on, looked up once; may raise ``Http404``."""
        return ()

    def post(self, request, *args, **kwargs):
        args = self.action_args(request)
        name = request.POST.get("action") or self.default_action
        handler = getattr(self, f"do_{name}", None)
        if handler is None:
            return HttpResponseBadRequest("Unknown action.")
        return handler(request, *args)
