"""Django settings, env-driven via django-environ (see `.env.example`)."""

import datetime
import json
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

from rcj_scoreboard.caches import is_per_process_cache, keep_counters_for_their_window
from rcj_scoreboard.hosts import is_loopback_host

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(DEBUG=(bool, False))
environ.Env.read_env(BASE_DIR / ".env")

# Dev-only sentinels; the tripwires at the bottom refuse them when DEBUG=False.
_DEV_SECRET_KEY = "dev-unsafe-change-me"
_DEV_ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

SECRET_KEY = env("DJANGO_SECRET_KEY", default=_DEV_SECRET_KEY)
DEBUG = env("DEBUG")
PROMETHEUS_METRICS_TOKEN = env.str("PROMETHEUS_METRICS_TOKEN", default="").strip()
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=_DEV_ALLOWED_HOSTS)
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Opt-in: trusting X-Forwarded-Proto is spoofable unless the proxy always sets/strips it.
if env.bool("USE_X_FORWARDED_PROTO", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    # Above staticfiles so runserver defers to WhiteNoise, which marks dev assets
    # max-age=0: browsers revalidate on every load instead of running a stale script.
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "django.forms",  # FORM_RENDERER resolves form templates through app loading
    "django_countries",
    "django_prometheus",
    "auditlog",
    "allauth",
    "allauth.account",
    "core.apps.CoreConfig",
    "soccer.apps.SoccerConfig",
    "rescue.apps.RescueConfig",
    "documents.apps.DocumentsConfig",
    "inspection.apps.InspectionConfig",
    "interviews.apps.InterviewsConfig",
]

MIDDLEWARE = [
    # First, so the probe's loopback Host is answered before host validation.
    "core.health.HealthCheckMiddleware",
    "django_prometheus.middleware.PrometheusBeforeMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    # After CommonMiddleware (the Host is validated): test mode remembers the served address
    # for mail links built outside a request (core/site_address.py).
    "core.site_address.SiteAddressMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # After AuthenticationMiddleware so audit entries carry the actor.
    "auditlog.middleware.AuditlogMiddleware",
    # After AuthenticationMiddleware: the language is saved on the account.
    "core.i18n.choice.LanguageMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Answers ``core.sign_in.SignInRequired`` with the sign-in page (or a 401 for fetch).
    "core.sign_in.SignInRequiredMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django_prometheus.middleware.PrometheusAfterMiddleware",
    # Innermost, so it sees the messages a view queued (the wizard's background save).
    "core.setup.middleware.WizardSaveMiddleware",
]

ROOT_URLCONF = "rcj_scoreboard.urls"
CSRF_FAILURE_VIEW = "core.views.errors.csrf_failure"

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
                "core.web.context_processors.nav",
                "core.i18n.choice.languages",
                "core.web.context_processors.pending_toasts",
                "core.web.context_processors.deployment_metadata",
                "core.web.context_processors.mail_test_mode",
            ],
        },
    },
]

FORM_RENDERER = "core.web.forms_rendering.RcjFormRenderer"

DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    # A file instead of SQLite's default in-memory test database, so pytest's --reuse-db keeps
    # the migrated schema between runs instead of replaying every migration each time
    # (pytest-django adds a _gw<N> suffix per xdist worker). Run with --create-db to rebuild.
    DATABASES["default"]["TEST"] = {"NAME": str(BASE_DIR / "test_db.sqlite3")}

# Rate-limit counters live here, so the cache must be shared across workers and survive
# redeploys (the DEBUG=False tripwire below rejects process-local backends). dbcache://<table>
# needs only the stack's Postgres (`manage.py createcachetable`, run by start-web.sh). Its
# increments are not atomic, so limits are approximate under concurrency. rediscache://
# also parses, but the `redis` client is not a dependency.
# The database cache also needs a longer TIMEOUT and MAX_ENTRIES to keep a count for its
# whole hour (see keep_counters_for_their_window).
CACHES = {
    "default": keep_counters_for_their_window(env.cache("CACHE_URL", default="locmemcache://"))
}

# Reverse proxies in front of the app. 0 ignores the caller-supplied X-Forwarded-For; set the
# real hop count so rate limits bucket per client, not per proxy (see core/ratelimit.py).
# With USE_X_FORWARDED_PROTO the app is behind a proxy, so the DEBUG=False tripwire below
# refuses 0: every client would share the proxy's one login bucket.
TRUSTED_PROXY_HOPS = env.int("TRUSTED_PROXY_HOPS", default=0)

# Site-wide ceiling per hour on accounts created by login requests (the spam risk: fresh
# addresses from rotating IPs). Existing accounts never count; they are limited per address
# and per client only. Past the ceiling an unknown address gets no account and no mail, and
# the "link sent" page tells every visitor that new addresses cannot be served right now.
LOGIN_EMAILS_PER_HOUR = env.int("LOGIN_EMAILS_PER_HOUR", default=500)

# Requests for pages per visitor, so that nobody keeps the others waiting (core/visitor_limits.py).
# Counted by each web process on its own. The numbers and what they are derived from:
# docs/deploy.md, "Limits per visitor". Off: VISITOR_LIMITS=0, or 0 for one of the numbers.
VISITOR_LIMITS = env.bool("VISITOR_LIMITS", default=True)
PAGES_PER_MINUTE_PER_SESSION = env.int("PAGES_PER_MINUTE_PER_SESSION", default=600)
PAGES_AT_ONCE_PER_ADDRESS = env.int("PAGES_AT_ONCE_PER_ADDRESS", default=3000)

AUTH_USER_MODEL = "core.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "sesame.backends.ModelBackend",
]
# The link of the sign-in e-mail (django-sesame) and its code (django-allauth): core/views/auth.py.
SESAME_MAX_AGE = 3600
SESAME_ONE_TIME = True
SESAME_INVALIDATE_ON_EMAIL_CHANGE = True
SESAME_TOKEN_NAME = "token"
ACCOUNT_ADAPTER = "core.views.auth.SignInAdapter"
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*"]
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_EMAIL_SUBJECT_PREFIX = ""
# No e-mail to an address without an account. The page shows every address the same.
ACCOUNT_EMAIL_UNKNOWN_ACCOUNTS = False
ACCOUNT_AUTHENTICATED_LOGIN_REDIRECTS = False
ACCOUNT_LOGIN_BY_CODE_ENABLED = True
ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS = 5
ACCOUNT_LOGIN_BY_CODE_TIMEOUT = 15 * 60
ACCOUNT_RATE_LIMITS = False  # ours are on the views, with the client address of core/ratelimit.py

SESSION_COOKIE_AGE = 14 * 24 * 3600
SESSION_SAVE_EVERY_REQUEST = True

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "accounts:login"

DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@rcj-scoreboard.local")

TIME_ZONE = "UTC"
# English is what the source is written in. To add a language: name it here (in its own words),
# run `manage.py translations update` and give it date formats in rcj_scoreboard/formats/.
# Which pages are translated is listed in core/i18n/pages.py.
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English")]
LOCALE_PATHS = [BASE_DIR / "locale"]
FORMAT_MODULE_PATH = "rcj_scoreboard.formats"

# Fixture loads save with raw=True; don't audit them (the scope hook would walk FKs
# that may not be loaded yet).
AUDITLOG_DISABLE_ON_RAW_SAVE = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# Request size limits, set explicitly (Django's 2.5 MiB defaults) so any change is a
# reviewed diff. Neither one caps an uploaded file:
# - DATA_UPLOAD_MAX_MEMORY_SIZE bounds a request body apart from its files (form fields,
#   JSON posts); past it Django answers 400.
# - FILE_UPLOAD_MAX_MEMORY_SIZE is where an upload moves from memory to a temp file, so a
#   10 MB robot photo (inspection.photos.ROBOT_PHOTO_MAX_BYTES) or a 500 MB document is spooled
#   to disk instead of held in a worker's memory.
# File sizes are capped by each form's own limit and by the proxy's client_max_body_size
# (docs/deploy.md).
DATA_UPLOAD_MAX_MEMORY_SIZE = 2_621_440
FILE_UPLOAD_MAX_MEMORY_SIZE = 2_621_440

# Production MEDIA_ROOT must be a mounted volume or photos vanish on redeploy.
MEDIA_URL = "media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        # The manifest backend needs collectstatic, so tests (DEBUG=False in CI) opt out.
        "BACKEND": (
            "whitenoise.storage.CompressedManifestStaticFilesStorage"
            if env.bool("USE_MANIFEST_STATIC", default=not DEBUG)
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        ),
    },
}

# The referee planner (#382) needs OR-Tools. Set to 0 to hide it on a host that cannot or
# should not run the solver (it also hides itself, with a reason, if OR-Tools fails to import).
REFEREE_SOLVER_ENABLED = env.bool("REFEREE_SOLVER_ENABLED", default=True)

LOG_JSON = env.bool("LOG_JSON", default=not DEBUG)
LOG_LEVEL = env("DJANGO_LOG_LEVEL", default="INFO")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"redact_path_tokens": {"()": "core.logging_filters.RedactPathTokens"}},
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
            "filters": ["redact_path_tokens"],
        },
    },
    "root": {"handlers": ["stdout"], "level": LOG_LEVEL},
    "loggers": {"django.server": {"level": "WARNING"}},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Set at most one of EMAIL_USE_SSL (465) / EMAIL_USE_TLS (587).
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
# Seconds before a blocking SMTP connect/send gives up.
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
# Wall-clock budget for one bulk mail request; teams not reached in time are
# reported for a resend. The request holds one of the few web threads until then.
MAIL_BATCH_SECONDS = env.int("MAIL_BATCH_SECONDS", default=90)
# The mailboxes `manage.py fetch_enquiry_mail` reads for enquiries (#690), as JSON keyed by
# address: {"help@example.org": {"tournament_ids": [42], "host": "imap.example.org",
# "user": "help@example.org", "password": "...", "port": 993, "folder": "INBOX"}}.
# Only the listed tournament IDs may use the mailbox. See docs/deploy.md.
ENQUIRY_MAILBOXES = json.loads(env("ENQUIRY_MAILBOXES", default="") or "{}")

# Notifications (#184): reminders and change notices for teams and referees. They go out from
# a database outbox that `manage.py send_due_notifications` drains, one idempotent pass per
# call. The stack's `scheduler` service calls it every minute (scripts/run-scheduler.sh); it
# sends only while a site admin has switched sending on (SiteSettings.mail_sending_enabled).
# Links in these mails cannot come from a request, so notifications stay off without this.
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", default="").rstrip("/")
# Test mode (the default): nothing is delivered. Outgoing mail is marked sent with the reason
# "would have been sent (test mode)" and no SMTP call is made. Without PUBLIC_BASE_URL, links
# use the address the instance's pages are served on (core/site_address.py), and
# MAIL_TEST_BASE_URL only before the first page was served. Production sets RCJ_PRODUCTION=1.
# The variable name is to be confirmed with mrshu (docs/deploy.md, "Test mode").
MAIL_TEST_MODE = not env.bool("RCJ_PRODUCTION", default=False)
MAIL_TEST_BASE_URL = "http://localhost:8000"
# Sends per rolling minute across the site (the pass counts what already went out).
NOTIFY_SEND_PER_MINUTE = env.int("NOTIFY_SEND_PER_MINUTE", default=30)
# Runaway fuse on reminder and change mail per rolling hour. Welcome mails (a host just
# recorded the consent) and follow confirmations (own limit) never count, so people are
# not blocked by a site-wide ceiling.
NOTIFY_EMAILS_PER_HOUR = env.int("NOTIFY_EMAILS_PER_HOUR", default=2000)
# Change notices one address may get per rolling hour; the rest wait for the next window.
NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR = env.int("NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR", default=6)
# Site-wide ceiling on follow confirmation mails (mail to strangers' addresses).
FOLLOW_EMAILS_PER_HOUR = env.int("FOLLOW_EMAILS_PER_HOUR", default=200)
# The heartbeat counts as stale after this long without a pass.
NOTIFIER_STALE_SECONDS = env.int("NOTIFIER_STALE_SECONDS", default=180)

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
# The server the app uses when its link names none. Links made on any other address name it.
REFEREE_APP_DEFAULT_SERVER = "https://scoreboard.junior.robocup.org"

# Push notifications of the app (#746): the Firebase project is in Site settings.
PUSH_SEND_PER_MINUTE = env.int("PUSH_SEND_PER_MINUTE", default=300)

# Where volunteers apply for a tournament whose people come from the slot manager. Empty: the
# pages say so without a link (no slot manager API is called yet).
SLOT_MANAGER_URL = env("SLOT_MANAGER_URL", default="")

# iCal export (#411).
ICAL_EXPORT_MAX_EVENTS = env.int("ICAL_EXPORT_MAX_EVENTS", default=5000)

# Production-safety tripwires: refuse to boot with DEBUG=False on dev config.
if not DEBUG:
    if SECRET_KEY == _DEV_SECRET_KEY:
        raise ImproperlyConfigured(
            f"DJANGO_SECRET_KEY is unset or still the dev default ({_DEV_SECRET_KEY!r}). "
            "Set a real secret for DEBUG=False."
        )
    # .env.portainer.example ships "change-me" for every secret; a deployment that kept one would
    # run with a password anyone can read in this public repository.
    _placeholder_secrets = [
        name
        for name, value in (
            ("DJANGO_SECRET_KEY", SECRET_KEY),
            ("the DATABASE_URL password", DATABASES["default"].get("PASSWORD") or ""),
            ("EMAIL_HOST_PASSWORD", EMAIL_HOST_PASSWORD),
        )
        if "change-me" in value.lower()
    ]
    if _placeholder_secrets:
        raise ImproperlyConfigured(
            f"{', '.join(_placeholder_secrets)} still holds the 'change-me' placeholder from "
            "the example env file. Set a real secret for DEBUG=False."
        )
    if "*" in ALLOWED_HOSTS:
        raise ImproperlyConfigured(
            "ALLOWED_HOSTS=['*'] is not acceptable for DEBUG=False. "
            "Specify the real hostnames the app will serve."
        )
    if _loopback := [h for h in ALLOWED_HOSTS if is_loopback_host(h)]:
        raise ImproperlyConfigured(
            f"ALLOWED_HOSTS still contains loopback/localhost host(s) {_loopback!r}. "
            "Remove them for DEBUG=False."
        )
    # A process-local cache makes rate limits per-worker and resets them on redeploy. The test
    # suite (DEBUG unset, xdist workers must not share counters) waives this via
    # ALLOW_PER_PROCESS_CACHE; never set it on a real deployment.
    _cache_backend = CACHES["default"].get("BACKEND", "")
    if is_per_process_cache(_cache_backend) and not env.bool(
        "ALLOW_PER_PROCESS_CACHE", default=False
    ):
        raise ImproperlyConfigured(
            f"CACHES['default'] uses {_cache_backend!r}, which is not shared "
            "across worker processes, so rate limits would be per-worker and "
            "reset on every deploy. Set CACHE_URL (e.g. "
            "'dbcache://rcj_cache_table' plus `manage.py createcachetable`) for DEBUG=False."
        )
    # Behind a proxy, REMOTE_ADDR is the proxy: with 0 hops every client shares its bucket.
    if "SECURE_PROXY_SSL_HEADER" in globals() and TRUSTED_PROXY_HOPS < 1:
        raise ImproperlyConfigured(
            "USE_X_FORWARDED_PROTO is set, so the app runs behind a reverse proxy, but "
            "TRUSTED_PROXY_HOPS is 0: rate limits would see every client as the proxy. "
            "Set TRUSTED_PROXY_HOPS to the number of proxies that append X-Forwarded-For "
            "(1 for a single TLS proxy)."
        )
    if LOGIN_EMAILS_PER_HOUR < 1:
        raise ImproperlyConfigured("LOGIN_EMAILS_PER_HOUR must be at least 1.")
    for _name in (
        "NOTIFY_SEND_PER_MINUTE",
        "NOTIFY_EMAILS_PER_HOUR",
        "NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR",
        "FOLLOW_EMAILS_PER_HOUR",
        "ICAL_EXPORT_MAX_EVENTS",
        "PUSH_SEND_PER_MINUTE",
    ):
        if globals()[_name] < 1:
            raise ImproperlyConfigured(f"{_name} must be at least 1.")
    SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=True)
    CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=True)
    # Default on only behind a trusted proxy; otherwise is_secure() is always False and
    # SECURE_SSL_REDIRECT would loop forever.
    _proxy_proto_trusted = "SECURE_PROXY_SSL_HEADER" in globals()
    SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=_proxy_proto_trusted)
    SECURE_HSTS_SECONDS = env.int(
        "SECURE_HSTS_SECONDS", default=31536000 if _proxy_proto_trusted else 0
    )
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=False)
    SECURE_HSTS_PRELOAD = env.bool("SECURE_HSTS_PRELOAD", default=False)
