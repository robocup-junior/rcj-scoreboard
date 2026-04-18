"""Public tournament URLs.

Vacated by #10, which moved /t/<slug>/ routing to core.tournament_urls.
Issue #30 will re-introduce public read pages (standings / schedule /
matches) under a fresh mounting strategy; the app remains registered
(see INSTALLED_APPS) so its migration chain and app label are ready.
"""

app_name = "public"

urlpatterns: list = []
