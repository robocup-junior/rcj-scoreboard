"""Referee-app deep-link plumbing: fallback landing page and OS app-link manifests."""

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.generic import View


class RefereeAppLandingView(View):
    """Fallback for ``/r/<token>/`` when the app is not installed; never echoes the token."""

    def get(self, request, token):
        resp = render(
            request,
            "soccer/referee_app_landing.html",
            {"store_url": settings.REFEREE_APP_STORE_URL},
        )
        resp["Cache-Control"] = "no-store"
        resp["Referrer-Policy"] = "no-referrer"
        return resp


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
