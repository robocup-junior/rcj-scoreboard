"""Interview URLs. Namespace -> patterns, mounted at the site root (``rcj_scoreboard.urls``)."""

from django.urls import include, path

from interviews import urls_interviewer, urls_organizer, urls_site

#: The organizer pages and the interviewer pages, under ``/t/<slug:slug>/`` (``?sport=``).
tournament_urls = [*urls_organizer.urlpatterns, *urls_interviewer.urlpatterns]

NAMESPACES = {
    "interviews": [path("t/<slug:slug>/", include(tournament_urls)), *urls_site.urlpatterns]
}
