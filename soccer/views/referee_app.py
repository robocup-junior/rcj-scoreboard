"""Referee-app deep-link plumbing: fallback landing page and OS app-link manifests."""

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.generic import View


def no_store(response):
    """Keep a token-bearing page out of caches and Referer headers."""
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


class RefereeAppLandingView(View):
    """Fallback for ``/r/<token>/`` when the app is not installed; never echoes the token."""

    def get(self, request, token):
        # No language menu: it would carry this address, and so the token.
        context = {"store_url": settings.REFEREE_APP_STORE_URL, "language_menu": []}
        return no_store(render(request, "soccer/referee_app_landing.html", context))


def android_assetlinks(request):
    return JsonResponse(
        [
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": settings.REFEREE_APP_ANDROID_PACKAGE,
                    "sha256_cert_fingerprints": settings.REFEREE_APP_ANDROID_SHA256_FINGERPRINTS,
                },
            }
        ],
        safe=False,
    )


def apple_app_site_association(request):
    return JsonResponse(
        {
            "applinks": {
                "apps": [],
                "details": [
                    {"appID": app_id, "paths": ["/r/*"]}
                    for app_id in settings.REFEREE_APP_IOS_APP_IDS
                ],
            }
        }
    )
