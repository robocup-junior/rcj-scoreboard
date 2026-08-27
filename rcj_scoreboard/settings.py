"""Django settings for rcj_scoreboard.

Env-driven via django-environ. See `.env.example` for documented keys.
Design spec: docs/superpowers/specs/2026-04-15-project-scaffolding-design.md
"""

import datetime
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

from rcj_scoreboard.caches import is_per_process_cache
from rcj_scoreboard.hosts import is_loopback_host

BASE_DIR = Path(__file__).resolve().parent.parent


env = environ.Env(
    DEBUG=(bool, False),
)
environ.Env.read_env(BASE_DIR / ".env")

# Dev-only sentinels. The production-safety guards at the bottom of this
# file refuse to boot with DEBUG=False while either value is still at
# its dev default.
_DEV_SECRET_KEY = "dev-unsafe-change-me"
_DEV_ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

SECRET_KEY = env("DJANGO_SECRET_KEY", default=_DEV_SECRET_KEY)
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=_DEV_ALLOWED_HOSTS)

# Browsers send `Origin: https://<host>` on POSTs; Django rejects them
# unless the origin is listed here. Required in production behind TLS
# (e.g. CSRF_TRUSTED_ORIGINS=https://scores.example.org); empty in dev,
# where same-origin http requests pass Django's default check.
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Behind a TLS-terminating reverse proxy the container only ever sees
# plain http, so request.is_secure() — and with it the CSRF origin
# check and secure-cookie behavior — needs the proxy's
# X-Forwarded-Proto header. Only enable when the proxy always sets or
# strips that header (it becomes a spoofing vector otherwise), which is
# why this is opt-in rather than derived from DEBUG.
if env.bool("USE_X_FORWARDED_PROTO", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Required by FORM_RENDERER below: TemplatesSetting resolves form
    # templates through normal template loading, so django/forms/... and
    # our overrides must be discoverable as app templates.
    "django.forms",
    "django_countries",
    "auditlog",
    "core.apps.CoreConfig",
    "soccer.apps.SoccerConfig",
    "public.apps.PublicConfig",
]

MIDDLEWARE = [
    # FIRST: answers the container healthcheck before CommonMiddleware's
    # get_host() can 400 the loopback Host the probe sends (production
    # ALLOWED_HOSTS excludes 127.0.0.1 by design). See core/health.py.
    "core.health.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # AuditlogMiddleware MUST run after AuthenticationMiddleware so
    # request.user is populated when auditlog's pre_save / post_delete
    # signals fire; otherwise change entries have actor=None.
    "auditlog.middleware.AuditlogMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "rcj_scoreboard.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # Sidebar nav for the Linear Light shell. See
                # core/context_processors.py for the exposed keys.
                "core.context_processors.nav",
                # #29 — drains cross-user PendingToast rows into the
                # standard django.contrib.messages queue so the existing
                # base.html `{% for message in messages %}` block renders
                # them with no template changes.
                "core.context_processors.pending_toasts",
                # Exposes deployed_commit_short / deployed_commit_full so
                # base.html can show which commit is live. Resolved from
                # env / git / the .commit_sha file written at container
                # start. See core/context_processors.py.
                "core.context_processors.deployment_metadata",
            ],
        },
    },
]

# Project-wide form rendering: injects the Bootstrap form-control /
# form-select / form-check-input classes the theme styles, and gives
# `{{ form }}` a Bootstrap-shaped default template. See
# core/forms_rendering.py.
FORM_RENDERER = "core.forms_rendering.RcjFormRenderer"

WSGI_APPLICATION = "rcj_scoreboard.wsgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}

# Every rate limit in the app (login, referee API) is a counter in this
# cache, so it must be shared across gunicorn workers and survive a
# redeploy — otherwise the advertised rate is silently multiplied by the
# worker count. The dev default is process-local, which is fine for
# `runserver`; the tripwire at the bottom of this file refuses to boot
# with it when DEBUG=False.
#
# `dbcache://<table>` needs no extra service beyond the Postgres the
# stack already runs — the table comes from `manage.py createcachetable`
# (scripts/start-web.sh runs it on every boot; it is idempotent).
# `rediscache://host:6379` works too if an operator already has Redis,
# but the `redis` client package is not a dependency of this project —
# add it before pointing CACHE_URL at Redis.
CACHES = {
    "default": env.cache("CACHE_URL", default="locmemcache://"),
}

# Number of reverse proxies between the client and this app. 0 (the
# default) means requests arrive directly, so `X-Forwarded-For` is
# caller-supplied and must be ignored when identifying a client — see
# core/ratelimit.py. Set it to the real hop count (1 for a single nginx
# /traefik /Caddy in front) so rate limits bucket per client instead of
# per proxy. Opt-in for the same reason as USE_X_FORWARDED_PROTO above:
# trusting the header without a proxy that overwrites it lets any caller
# choose its own bucket.
TRUSTED_PROXY_HOPS = env.int("TRUSTED_PROXY_HOPS", default=0)

AUTH_USER_MODEL = "core.User"  # reserved via Task 7; see design spec §5a.

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Auth (§10.1 magic-link) --------------------------------------------
# No passwords in v1. django-sesame mints one-time URL tokens; the login
# view binds each token to the originating browser by storing the nonce
# in the Django session (server-side, keyed off the random sessionid
# cookie). An attacker who forwards the link to a different browser has
# no matching session row, so the nonce check fails.
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",  # admin login via createsuperuser
    "sesame.backends.ModelBackend",
]
SESAME_MAX_AGE = 3600  # 1 hour token lifetime
SESAME_ONE_TIME = True  # single-use, invalidated on success
SESAME_TOKEN_NAME = "token"

# Session: server-side DB store so invalidation is effective. 14-day
# sliding window via SAVE_EVERY_REQUEST (bumps expiry on each hit).
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 14 * 24 * 3600
SESSION_SAVE_EVERY_REQUEST = True

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "accounts:login"

DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@rcj-scoreboard.local")

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# User-uploaded media (robot inspection photos). Served by Django only in
# DEBUG (see rcj_scoreboard/urls.py); production needs a real media route
# (WhiteNoise serves static only) — tracked as a deployment concern.
# In production MEDIA_ROOT must point at a mounted volume: photos are
# operational tournament data, and the in-app-directory default is
# wiped on every image redeploy.
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        # Production: hashed filenames + pre-compressed (gzip/brotli)
        # variants so WhiteNoise serves immutable, far-future-cached
        # assets. The manifest backend requires a prior collectstatic
        # run — any {% static %} render without one raises — so it is
        # an explicit switch rather than derived from DEBUG alone:
        # CI runs the test suite with DEBUG=False (the tripwires are
        # meant to hold there too) but can never have a manifest;
        # pytest_env pins USE_MANIFEST_STATIC=0 for every test run.
        # The Dockerfile's collectstatic relies on the not-DEBUG
        # default being true.
        "BACKEND": (
            "whitenoise.storage.CompressedManifestStaticFilesStorage"
            if env.bool("USE_MANIFEST_STATIC", default=not DEBUG)
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        ),
    },
}

# --- Logging --------------------------------------------------------------
# Structured JSON to stdout in production (issue #37: one line per event,
# machine-parseable by `docker logs` shippers); human-readable lines in
# dev. LOG_JSON overrides the DEBUG-derived default either way, e.g.
# LOG_JSON=1 to preview JSON locally.
LOG_JSON = env.bool("LOG_JSON", default=not DEBUG)
LOG_LEVEL = env("DJANGO_LOG_LEVEL", default="INFO")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "redact_referee_token": {
            "()": "core.logging_filters.RedactRefereeToken",
        },
    },
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
        "plain": {
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "json" if LOG_JSON else "plain",
            "filters": ["redact_referee_token"],
        },
    },
    "root": {"handlers": ["stdout"], "level": LOG_LEVEL},
    "loggers": {
        # Quieten the per-request dev server noise at INFO; real request
        # logging in production comes from gunicorn's access log.
        "django.server": {"level": "WARNING"},
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

EMAIL_BACKEND = env(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)
# Authenticated, encrypted SMTP for the magic-link login emails. The
# RoboCup mail relay (mail.robocup.org) requires a login and refuses
# unauthenticated relay, so the SMTP backend is useless without these.
# EMAIL_USE_SSL (implicit TLS, port 465) and EMAIL_USE_TLS (STARTTLS,
# port 587) are mutually exclusive in Django; set exactly one.
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)

# --- Referee app ---------------------------------------------------------
REFEREE_TOKEN_TTL = datetime.timedelta(hours=3)
REFEREE_APP_STORE_URL = env(
    "REFEREE_APP_STORE_URL",
    default="https://play.google.com/store/apps/details?id=com.robocup.rcj_soccer",
)
REFEREE_APP_ANDROID_PACKAGE = env("REFEREE_APP_ANDROID_PACKAGE", default="com.robocup.rcj_soccer")
REFEREE_APP_ANDROID_SHA256_FINGERPRINTS = env.list(
    "REFEREE_APP_ANDROID_SHA256_FINGERPRINTS", default=[]
)
REFEREE_APP_IOS_APP_IDS = env.list("REFEREE_APP_IOS_APP_IDS", default=[])
# Custom URL scheme the referee app registers (rcjrefmate://r/<token>). Used for
# the same-device handoff button, where iOS suppresses same-domain Universal
# Links. Kept alongside the other referee-app identity values so a scheme change
# is a one-line settings edit, not a code grep.
REFEREE_APP_DEEPLINK_SCHEME = env("REFEREE_APP_DEEPLINK_SCHEME", default="rcjrefmate")

# --- Production-safety tripwires ----------------------------------------
# Guard against the most common "I accidentally shipped dev config"
# mistakes. None fire when DEBUG=True (local/dev); each fires loudly at
# import time when DEBUG=False and an unsafe default is still in place.
# Each secure-cookie default can be overridden via env for operators
# running behind a TLS-terminating proxy in a staging/preview context.

if not DEBUG:
    if SECRET_KEY == _DEV_SECRET_KEY:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY is unset or still the dev default "
            f"({_DEV_SECRET_KEY!r}). Set a real secret for DEBUG=False."
        )
    # Django accepts `"*"` as ALLOWED_HOSTS to disable host validation
    # entirely. That's a security hazard in prod (Host: header spoofing,
    # password-reset-token phishing via mis-routed emails). Refuse it
    # explicitly rather than hoping operators remember the risk.
    if "*" in ALLOWED_HOSTS:
        raise ImproperlyConfigured(
            "ALLOWED_HOSTS=['*'] is not acceptable for DEBUG=False. "
            "Specify the real hostnames the app will serve."
        )
    # Reject any loopback-class host (localhost variants + 127.0.0.0/8
    # + ::1, case- and bracket-tolerant). An exact-match sentinel list
    # misses `.localhost`, `[::1]`, `127.0.0.2`, etc. — each of which
    # still accepts spoofed Host headers from inside the cluster
    # network. See `rcj_scoreboard.hosts.is_loopback_host` for the
    # normalized set.
    _loopback_hosts = [h for h in ALLOWED_HOSTS if is_loopback_host(h)]
    if _loopback_hosts:
        raise ImproperlyConfigured(
            f"ALLOWED_HOSTS still contains loopback/localhost host(s) "
            f"{_loopback_hosts!r}. Remove them for DEBUG=False."
        )
    # A process-local cache makes every rate limit per-worker and resets
    # it on redeploy, so the login and referee-API limits stop being
    # security controls. Fail at import rather than ship a limit that
    # only looks enforced.
    # ALLOW_PER_PROCESS_CACHE exists for the test suite, which runs with
    # DEBUG unset (-> False) but *needs* LocMem: pytest-xdist workers
    # must not share rate-limit counters or the limit tests race each
    # other. Same escape-hatch shape as USE_MANIFEST_STATIC below.
    # Never set it on a real deployment.
    _cache_backend = CACHES["default"].get("BACKEND", "")
    if is_per_process_cache(_cache_backend) and not env.bool(
        "ALLOW_PER_PROCESS_CACHE", default=False
    ):
        raise ImproperlyConfigured(
            f"CACHES['default'] uses {_cache_backend!r}, which is not shared "
            "across worker processes, so rate limits would be per-worker and "
            "reset on every deploy. Set CACHE_URL (e.g. "
            "'dbcache://rcj_cache_table' plus `manage.py createcachetable`, "
            "or 'rediscache://host:6379') for DEBUG=False."
        )
    SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=True)
    CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=True)
    # Force HTTP->HTTPS at the app and advertise HSTS. Without this, a
    # browser that reaches the app over plain http receives the `Secure`
    # session/CSRF cookies above and silently discards them, which breaks
    # magic-link login (verify sees no session -> 400) and every form POST
    # (CSRF sees no cookie -> 403), e.g. venue create/edit — see #130.
    # Owning the redirect here fixes that even when the TLS-terminating
    # reverse proxy is not under our control and does not redirect itself.
    #
    # Both default ON only when we already trust the proxy's
    # X-Forwarded-Proto (USE_X_FORWARDED_PROTO=1 sets SECURE_PROXY_SSL_HEADER
    # above). Without that trust `request.is_secure()` is always False, so
    # SECURE_SSL_REDIRECT would redirect even genuine https requests into an
    # infinite loop; there the default stays OFF and an operator whose proxy
    # already redirects can leave it off. Every value is env-overridable.
    _proxy_proto_trusted = "SECURE_PROXY_SSL_HEADER" in globals()
    SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=_proxy_proto_trusted)
    SECURE_HSTS_SECONDS = env.int(
        "SECURE_HSTS_SECONDS", default=31536000 if _proxy_proto_trusted else 0
    )
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=False)
    SECURE_HSTS_PRELOAD = env.bool("SECURE_HSTS_PRELOAD", default=False)
else:
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
