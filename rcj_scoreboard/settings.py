"""Django settings, env-driven via django-environ (see `.env.example`)."""

import datetime
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

from rcj_scoreboard.hosts import is_loopback_host

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(DEBUG=(bool, False))
environ.Env.read_env(BASE_DIR / ".env")

# Dev-only sentinels; the tripwires at the bottom refuse them when DEBUG=False.
_DEV_SECRET_KEY = "dev-unsafe-change-me"
_DEV_ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

SECRET_KEY = env("DJANGO_SECRET_KEY", default=_DEV_SECRET_KEY)
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=_DEV_ALLOWED_HOSTS)
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Opt-in, not derived from DEBUG: trusting X-Forwarded-Proto is a spoofing
# vector unless the proxy always sets/strips it.
if env.bool("USE_X_FORWARDED_PROTO", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.forms",  # FORM_RENDERER resolves form templates through app loading
    "django_countries",
    "auditlog",
    "core.apps.CoreConfig",
    "soccer.apps.SoccerConfig",
]

MIDDLEWARE = [
    # First: answers the container healthcheck before CommonMiddleware can
    # reject its loopback Host header (production ALLOWED_HOSTS excludes it).
    "core.health.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # After AuthenticationMiddleware so audit entries carry the actor.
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
                "core.context_processors.nav",
                "core.context_processors.pending_toasts",
                "core.context_processors.deployment_metadata",
            ],
        },
    },
]

FORM_RENDERER = "core.forms_rendering.RcjFormRenderer"

WSGI_APPLICATION = "rcj_scoreboard.wsgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}

AUTH_USER_MODEL = "core.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Auth: passwordless magic links (django-sesame); the login view binds each
# token to the originating browser session.
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "sesame.backends.ModelBackend",
]
SESAME_MAX_AGE = 3600
SESAME_ONE_TIME = True
SESAME_TOKEN_NAME = "token"

# DB-backed sessions so invalidation works; 14-day sliding window.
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

# Robot inspection photos. Served by Django only in DEBUG; in production
# MEDIA_ROOT must be a mounted volume or photos vanish on redeploy.
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        # The manifest backend raises on {% static %} without a prior
        # collectstatic, so it is an explicit switch: CI runs tests with
        # DEBUG=False and pins USE_MANIFEST_STATIC=0 via pytest_env.
        "BACKEND": (
            "whitenoise.storage.CompressedManifestStaticFilesStorage"
            if env.bool("USE_MANIFEST_STATIC", default=not DEBUG)
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        ),
    },
}

# Logging: JSON lines to stdout in production, plain lines in dev.
LOG_JSON = env.bool("LOG_JSON", default=not DEBUG)
LOG_LEVEL = env("DJANGO_LOG_LEVEL", default="INFO")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"redact_referee_token": {"()": "core.logging_filters.RedactRefereeToken"}},
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"},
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
    "loggers": {"django.server": {"level": "WARNING"}},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Email. The RoboCup relay needs auth; set exactly one of EMAIL_USE_SSL
# (implicit TLS, 465) / EMAIL_USE_TLS (STARTTLS, 587).
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)

# Referee app identity (deep links, store URL, capability-token lifetime).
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
REFEREE_APP_DEEPLINK_SCHEME = env("REFEREE_APP_DEEPLINK_SCHEME", default="rcjrefmate")

# Production-safety tripwires: refuse to boot with DEBUG=False on dev config.
if not DEBUG:
    if SECRET_KEY == _DEV_SECRET_KEY:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY is unset or still the dev default "
            f"({_DEV_SECRET_KEY!r}). Set a real secret for DEBUG=False."
        )
    if "*" in ALLOWED_HOSTS:
        raise ImproperlyConfigured(
            "ALLOWED_HOSTS=['*'] is not acceptable for DEBUG=False. "
            "Specify the real hostnames the app will serve."
        )
    _loopback_hosts = [h for h in ALLOWED_HOSTS if is_loopback_host(h)]
    if _loopback_hosts:
        raise ImproperlyConfigured(
            f"ALLOWED_HOSTS still contains loopback/localhost host(s) "
            f"{_loopback_hosts!r}. Remove them for DEBUG=False."
        )
    SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=True)
    CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=True)
    # Redirect http->https and advertise HSTS, but only by default when the
    # proxy's X-Forwarded-Proto is trusted; otherwise request.is_secure() is
    # always False and SECURE_SSL_REDIRECT would loop forever.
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
