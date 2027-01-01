"""Referee-app deep-link plumbing: landing page and OS app-link manifests."""

from urllib.parse import quote

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.generic import View


def no_store(response):
    """Keep a token-bearing page out of caches and Referer headers."""
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


def app_deeplink(request, token):
    """The custom-scheme link that opens ``token`` in the app.

    It names this server unless the app already uses it by default. Custom schemes are not
    domain-verified (accepted trade-off): iOS suppresses the https link when it is tapped on a
    page of its own domain, and the app takes that link only from the official server.
    """
    link = f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/{quote(token, safe='')}"
    server = f"{request.scheme}://{request.get_host()}"
    if server != settings.REFEREE_APP_DEFAULT_SERVER:
        link += f"?base_url={quote(server, safe='')}"
    return link


class RefereeAppLandingView(View):
    """``/r/<token>/`` in a browser: the way into the app when the system did not open it itself.

    Phone cameras open this address from the hand-off page's QR code. The token is not checked
    here; the app reports a link that no longer works.
    """

    def get(self, request, token):
        context = {
            "app_deeplink": app_deeplink(request, token),
            "store_url": settings.REFEREE_APP_STORE_URL,
        }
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
