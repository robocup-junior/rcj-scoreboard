"""Refuses a query string with a NUL character: Postgres takes none in a text, so a search or a
filter that passed one on would answer 500."""

from django.http import HttpResponseBadRequest


class NulQueryMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if "%00" in request.META.get("QUERY_STRING", ""):
            return HttpResponseBadRequest("The address contains a NUL character.")
        return self.get_response(request)
