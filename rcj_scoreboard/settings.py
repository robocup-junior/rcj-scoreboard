"""Django settings for rcj_scoreboard.

Env-driven via django-environ. See `.env.example` for documented keys.
Design spec: docs/superpowers/specs/2026-04-15-project-scaffolding-design.md
"""

import ipaddress
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _is_loopback_host(host: str) -> bool:
    """True if `host` matches the loopback class.

    Blocks: `localhost`, `LOCALHOST`, `localhost.`, `.localhost`,
    `*.localhost`, `127.0.0.1`, all of `127.0.0.0/8`, `::1`, `[::1]`.
    Django accepts all of these as valid ALLOWED_HOSTS entries, so a
    naive exact-match tripwire misses most of them.
    """
    h = host.strip().lower().rstrip(".")
    # Strip Django's wildcard-subdomain markers (`.example.com`,
    # `*.example.com`) so `.localhost` / `*.localhost` normalize to
    # `localhost` before comparison.
    h = h.lstrip(".*")
    # Strip IPv6 literal brackets: `[::1]` -> `::1`.
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return h == "localhost"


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

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core.apps.CoreConfig",
    "soccer.apps.SoccerConfig",
    "public.apps.PublicConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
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
            ],
        },
    },
]

WSGI_APPLICATION = "rcj_scoreboard.wsgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}

AUTH_USER_MODEL = "core.User"  # reserved via Task 7; see design spec §5a.

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

EMAIL_BACKEND = env(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)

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
    # network. See `_is_loopback_host` above for the normalized set.
    _loopback_hosts = [h for h in ALLOWED_HOSTS if _is_loopback_host(h)]
    if _loopback_hosts:
        raise ImproperlyConfigured(
            f"ALLOWED_HOSTS still contains loopback/localhost host(s) "
            f"{_loopback_hosts!r}. Remove them for DEBUG=False."
        )
    SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=True)
    CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=True)
else:
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
