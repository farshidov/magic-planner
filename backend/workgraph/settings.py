"""Work Graph API settings."""

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR.parent / ".env")

SECRET_KEY = os.getenv("SECRET_KEY", "django-insecure-workgraph-dev-only-change-me-32b")
DEBUG = os.getenv("DEBUG", "True").lower() in {"1", "true", "yes"}
ALLOWED_HOSTS = [
    h.strip()
    for h in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]
USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "accounts.apps.AccountsConfig",
    "billing.apps.BillingConfig",
    "graph",
    "analytics.apps.AnalyticsConfig",
    "planning.apps.PlanningConfig",
    "execution.apps.ExecutionConfig",
    "jobs.apps.JobsConfig",
    "onboarding.apps.OnboardingConfig",
    "push_notifications.apps.PushNotificationsConfig",
    "semantic_judgments.apps.SemanticJudgmentsConfig",
    "calendar_sync.apps.CalendarSyncConfig",
    "personal_context.apps.PersonalContextConfig",
    "interviews.apps.InterviewsConfig",
    "automation.apps.AutomationConfig",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.TenantRlsMiddleware",
    "semantic_judgments.audit.ProductDecisionAuditMiddleware",
    "analytics.middleware.RequestTelemetryMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "accounts.middleware.UsageMeterMiddleware",
]

ROOT_URLCONF = "workgraph.urls"
WSGI_APPLICATION = "workgraph.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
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

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres"):
    # django-environ-free parse: postgres://user:pass@host:port/db
    import urllib.parse as urlparse

    u = urlparse.urlparse(DATABASE_URL)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": u.path.lstrip("/"),
            "USER": u.username or "",
            "PASSWORD": u.password or "",
            "HOST": u.hostname or "localhost",
            "PORT": str(u.port or 5432),
            # Reuse connections across requests instead of reconnecting each time.
            # Safe with RLS: TenantRlsMiddleware sets app.user_id/app.is_staff at the
            # start of every request and clears them at the end.
            "CONN_MAX_AGE": int(os.getenv("DB_CONN_MAX_AGE", "60")),
            "CONN_HEALTH_CHECKS": True,
        }
    }
else:
    SQLITE_DB = os.getenv("SQLITE_DB", str(BASE_DIR / "db.sqlite3"))
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": SQLITE_DB,
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fa-ir"
TIME_ZONE = "Asia/Tehran"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CORS_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001",
    ).split(",")
    if o.strip()
]
CORS_ALLOW_CREDENTIALS = True
CSRF_TRUSTED_ORIGINS = [
    o for o in CORS_ALLOWED_ORIGINS if o.startswith("http://") or o.startswith("https://")
]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "accounts.permissions.ApiUserThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "auth_burst": "20/min",
        "auth_daily": "80/day",
        "api_user": "120/min",
        "push_action": "30/min",
        "push_test": "6/hour",
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=int(os.getenv("JWT_ACCESS_MINUTES", "30"))),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=int(os.getenv("JWT_REFRESH_DAYS", "14"))),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": False,
}

# Shared cache (throttle counters) across gunicorn workers when Redis is configured;
# per-process memory otherwise (local runs and tests).
CACHE_REDIS_URL = os.getenv("CACHE_REDIS_URL", "").strip()
if CACHE_REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": CACHE_REDIS_URL,
            "KEY_PREFIX": "workgraph",
            "TIMEOUT": 300,
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "workgraph",
        }
    }

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:3000")
AUTH_COOKIE_MODE = os.getenv("AUTH_COOKIE_MODE", "false").lower() in {"1", "true", "yes"}
AUTH_REFRESH_COOKIE_NAME = os.getenv("AUTH_REFRESH_COOKIE_NAME", "wg_refresh")
AUTH_REFRESH_COOKIE_SECURE = os.getenv(
    "AUTH_REFRESH_COOKIE_SECURE", "false" if DEBUG else "true"
).lower() in {"1", "true", "yes"}
AUTH_REFRESH_COOKIE_SAMESITE = os.getenv("AUTH_REFRESH_COOKIE_SAMESITE", "Lax")
AUTH_REFRESH_COOKIE_PATH = "/api/auth/cookie/"
ACCOUNT_DELETION_GRACE_DAYS = max(1, min(30, int(os.getenv("ACCOUNT_DELETION_GRACE_DAYS", "7"))))
# Account deletion execution remains disabled until the lifecycle has passed staging checks.
ACCOUNT_DELETION_EXECUTION_ENABLED = os.getenv(
    "ACCOUNT_DELETION_EXECUTION_ENABLED", "false"
).lower() in {"1", "true", "yes"}
ACCOUNT_DELETION_DRAIN_HOURS = max(1, min(24, int(os.getenv("ACCOUNT_DELETION_DRAIN_HOURS", "1"))))
AUTH_LOCK_AFTER = int(os.getenv("AUTH_LOCK_AFTER", "5"))
AUTH_LOCK_MINUTES = int(os.getenv("AUTH_LOCK_MINUTES", "15"))
# Production enforces monthly plan caps unless the env file explicitly turns them off.
# DEBUG (local/tests) stays off so fixtures are not blocked.
ENFORCE_PLAN_LIMITS = os.getenv(
    "ENFORCE_PLAN_LIMITS",
    "false" if DEBUG else "true",
).lower() in {"1", "true", "yes"}
# Separate entitlement enforcement from feature rollout; enable it explicitly
# after Free/Pro access is accepted in the target deployment.
BILLING_ENFORCE_ENTITLEMENTS = os.getenv(
    "BILLING_ENFORCE_ENTITLEMENTS", "false"
).lower() in {"1", "true", "yes"}
BILLING_LIVE_ENABLED = os.getenv("BILLING_LIVE_ENABLED", "false").lower() in {"1", "true", "yes"}
BILLING_STRIPE_SECRET_KEY = os.getenv("BILLING_STRIPE_SECRET_KEY", "")
BILLING_STRIPE_WEBHOOK_SECRET = os.getenv("BILLING_STRIPE_WEBHOOK_SECRET", "")
BILLING_STRIPE_SIGNATURE_TOLERANCE_SECONDS = max(30, int(os.getenv("BILLING_STRIPE_SIGNATURE_TOLERANCE_SECONDS", "300")))
PRO_TRIAL_DAYS = max(1, min(30, int(os.getenv("PRO_TRIAL_DAYS", "7"))))
# Per-user hard ceiling on routes that spend the OpenAI key. Always on, even if a plan
# limit is empty or ENFORCE_PLAN_LIMITS is false. 0 disables the ceiling.
GLOBAL_AI_DAILY_CAP = int(os.getenv("GLOBAL_AI_DAILY_CAP", "40"))
ASYNC_PROPOSALS_ENABLED = os.getenv("ASYNC_PROPOSALS_ENABLED", "false").lower() in {"1", "true", "yes"}

TEHRAN_TZ = "Asia/Tehran"
MAGIC_LINK_TTL_MINUTES = int(os.getenv("MAGIC_LINK_TTL_MINUTES", "20"))
DRAFT_TTL_MINUTES = int(os.getenv("DRAFT_TTL_MINUTES", "30"))
KR_STALE_DAYS = int(os.getenv("KR_STALE_DAYS", "7"))
INBOX_ROT_DAYS = int(os.getenv("INBOX_ROT_DAYS", "3"))
TRANSCRIPT_TTL_DAYS = int(os.getenv("TRANSCRIPT_TTL_DAYS", "14"))
PRODUCT_EVENT_RETENTION_DAYS = int(os.getenv("PRODUCT_EVENT_RETENTION_DAYS", "365"))
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", os.getenv("REDIS_URL", "redis://localhost:6379/0"))
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_RESULT_SERIALIZER = "json"
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 3600}
WORKGRAPH_RELEASE_VERSION = os.getenv("WORKGRAPH_RELEASE_VERSION", "").strip()
CELERY_BEAT_SCHEDULE = {
    "release-heartbeat": {
        "task": "jobs.tasks.release_heartbeat",
        "schedule": 15.0,
        "args": (WORKGRAPH_RELEASE_VERSION,),
    },
    "publish-pending-outbox-events": {
        "task": "jobs.tasks.publish_outbox",
        "schedule": 10.0,
    },
    "schedule-daily-must-win-pushes": {
        "task": "push_notifications.tasks.schedule_daily_must_win_pushes",
        "schedule": 60.0,
    },
    "schedule-item-pushes": {
        "task": "push_notifications.tasks.schedule_item_pushes",
        "schedule": 60.0,
    },
    "schedule-release-pushes": {
        "task": "push_notifications.tasks.schedule_release_pushes",
        "schedule": 60.0,
    },
    "schedule-calendar-syncs": {
        "task": "calendar_sync.tasks.schedule_selected_calendar_syncs",
        "schedule": 300.0,
    },
    "schedule-calendar-mirror-reconciliation": {
        "task": "calendar_sync.tasks.schedule_calendar_mirror_work",
        "schedule": 300.0,
    },
    "process-due-account-deletions": {
        "task": "accounts.tasks.process_due_account_deletions",
        "schedule": 3600.0,
    },
}
CELERY_TIMEZONE = TIME_ZONE
WEB_PUSH_VAPID_PUBLIC_KEY = os.getenv("WEB_PUSH_VAPID_PUBLIC_KEY", "").strip()
WEB_PUSH_VAPID_PRIVATE_KEY = os.getenv("WEB_PUSH_VAPID_PRIVATE_KEY", "").strip()
WEB_PUSH_VAPID_SUBJECT = os.getenv("WEB_PUSH_VAPID_SUBJECT", "").strip()
try:
    WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES = int(os.getenv("WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES", "5"))
except ValueError:
    WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES = 5
WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES = max(0, min(120, WEB_PUSH_MINIMUM_ATTENTION_GAP_MINUTES))

# TypeSafe remains inactive until a workspace flag and a server-only key are present.
TYPESAFE_API_KEY = os.getenv("TYPESAFE_API_KEY", "").strip()
TYPESAFE_MODEL = os.getenv("TYPESAFE_MODEL", "jev-1.14.0").strip() or "jev-1.14.0"
TYPESAFE_TIMEOUT_SECONDS = max(1.0, min(15.0, float(os.getenv("TYPESAFE_TIMEOUT_SECONDS", "4"))))
TYPESAFE_DAILY_SHADOW_CAP = max(0, min(100, int(os.getenv("TYPESAFE_DAILY_SHADOW_CAP", "5"))))
TYPESAFE_MAX_CANDIDATES = max(1, min(5, int(os.getenv("TYPESAFE_MAX_CANDIDATES", "5"))))
TYPESAFE_LONG_CONTEXT = os.getenv("TYPESAFE_LONG_CONTEXT", "false").lower() in {"1", "true", "yes"}
DECISION_REGISTRY_ENABLED = os.getenv("DECISION_REGISTRY_ENABLED", "true").lower() in {"1", "true", "yes"}
DECISION_REGISTRY_JEV_ENABLED = os.getenv("DECISION_REGISTRY_JEV_ENABLED", "false").lower() in {"1", "true", "yes"}
DECISION_REGISTRY_SHADOW = os.getenv("DECISION_REGISTRY_SHADOW", "true").lower() in {"1", "true", "yes"}
AI_PRICING_FILE = Path(os.getenv("AI_PRICING_FILE", str(BASE_DIR / "workgraph" / "ai_pricing.json")))
DEFAULT_QUIET_START = os.getenv("DEFAULT_QUIET_START", "22:00")
DEFAULT_QUIET_END = os.getenv("DEFAULT_QUIET_END", "08:00")

EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend",
)
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "workgraph@localhost")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {
        "workgraph.request": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "analytics.events": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}
# Enable delivery only after the configured mail transport has been verified.
EMAIL_CHALLENGES_ENABLED = os.getenv("EMAIL_CHALLENGES_ENABLED", "false").lower() in {"1", "true", "yes"}
ECHO_MAGIC_CODES = os.getenv("ECHO_MAGIC_CODES", "false").lower() in {"1", "true", "yes"}

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_REALTIME_MODEL = os.getenv("OPENAI_REALTIME_MODEL", "gpt-live-1.1")
OPENAI_TRANSCRIBE_MODEL = os.getenv("OPENAI_TRANSCRIBE_MODEL", "gpt-transcribe")
OPENAI_LIVE_TRANSCRIBE_MODEL = os.getenv("OPENAI_LIVE_TRANSCRIBE_MODEL", "gpt-live-transcribe")
LIVE_TRANSCRIPTION_ENABLED = os.getenv("LIVE_TRANSCRIPTION_ENABLED", "true").lower() in {"1", "true", "yes"}
OPENAI_LLM_MODEL_EASY = os.getenv("OPENAI_LLM_MODEL_EASY", "gpt-6-luna")
OPENAI_LLM_MODEL_MEDIUM = os.getenv("OPENAI_LLM_MODEL_MEDIUM", "gpt-6.1-terra")
OPENAI_LLM_MODEL_HARD = os.getenv("OPENAI_LLM_MODEL_HARD", "gpt-6.1-sol")
OPENAI_LLM_MAX_TIER = os.getenv("OPENAI_LLM_MAX_TIER", "medium").strip().lower() or "medium"
OPENAI_REALTIME_URL = os.getenv("OPENAI_REALTIME_URL", "https://api.openai.com/v1/live/sessions")
OPENAI_REALTIME_LEGACY_URL = os.getenv("OPENAI_REALTIME_LEGACY_URL", "https://api.openai.com/v1/realtime/calls")
# TURN relay (coturn on the production host) for live voice from networks that can't reach
# OpenAI's media IPs. Off unless TURN_ENABLED and both TURN_SECRET and TURN_HOST are set.
TURN_ENABLED = os.getenv("TURN_ENABLED", "false").lower() in {"1", "true", "yes"}
TURN_SECRET = os.getenv("TURN_SECRET", "")
TURN_HOST = os.getenv("TURN_HOST", "")
TURN_PORT = int(os.getenv("TURN_PORT", "3478") or 3478)
TURN_TLS_HOST = os.getenv("TURN_TLS_HOST", "")
TURN_TLS_PORT = int(os.getenv("TURN_TLS_PORT", "0") or 0)
TURN_TTL_SECONDS = int(os.getenv("TURN_TTL_SECONDS", str(3 * 3600)) or 3 * 3600)

# Google Calendar stays unavailable unless an owner explicitly enables the
# workspace feature flag and all server-side credentials are configured.
GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
GOOGLE_REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI", f"{PUBLIC_BASE_URL.rstrip('/')}/api/calendar/google/callback/"
).strip()
CALENDAR_TOKEN_ENCRYPTION_KEY = os.getenv("CALENDAR_TOKEN_ENCRYPTION_KEY", "").strip()
CALENDAR_HTTP_TIMEOUT_SECONDS = max(2.0, min(20.0, float(os.getenv("CALENDAR_HTTP_TIMEOUT_SECONDS", "8"))))
CALENDAR_OAUTH_STATE_TTL_SECONDS = max(120, min(900, int(os.getenv("CALENDAR_OAUTH_STATE_TTL_SECONDS", "600"))))
CALENDAR_SYNC_PAST_DAYS = max(0, min(90, int(os.getenv("CALENDAR_SYNC_PAST_DAYS", "7"))))
CALENDAR_SYNC_FUTURE_DAYS = max(7, min(365, int(os.getenv("CALENDAR_SYNC_FUTURE_DAYS", "180"))))
CALENDAR_SYNC_MAX_STALENESS_SECONDS = max(60, min(86400, int(os.getenv("CALENDAR_SYNC_MAX_STALENESS_SECONDS", "900"))))
CALENDAR_WEBHOOK_BASE_URL = os.getenv("CALENDAR_WEBHOOK_BASE_URL", PUBLIC_BASE_URL).strip().rstrip("/")
CALENDAR_COOKIE_SECURE = os.getenv(
    "CALENDAR_COOKIE_SECURE", "false" if DEBUG else "true"
).lower() in {"1", "true", "yes"}

# Adaptive personal planning is opt-in and starts in shadow. These flags do not
# change the legacy coach/cream-confirm policy.
PERSONAL_INTERVIEW_ENABLED = os.getenv("PERSONAL_INTERVIEW_ENABLED", "false").lower() in {"1", "true", "yes"}
PERSONAL_CONTEXT_AUTOFILL_ENABLED = os.getenv("PERSONAL_CONTEXT_AUTOFILL_ENABLED", "false").lower() in {"1", "true", "yes"}
PERSONAL_AUTOMATION_MODE = os.getenv("PERSONAL_AUTOMATION_MODE", "shadow").strip().lower()
PERSONAL_AUTOMATION_POLICY_VERSION = "personal_automation_v1"
PERSONAL_AUTOMATION_CALIBRATED_KEYS = tuple(key.strip() for key in os.getenv("PERSONAL_AUTOMATION_CALIBRATED_KEYS", "").split(",") if key.strip())
PERSONAL_INTERVIEW_MAX_QUESTIONS = 10
# Voice-first interview: Responses delegation model that steers GPT-Live and calls the interview tools.
INTERVIEW_DELEGATE_MODEL = os.getenv("INTERVIEW_DELEGATE_MODEL", "").strip() or OPENAI_LLM_MODEL_EASY
INTERVIEW_DELEGATE_EFFORT = os.getenv("INTERVIEW_DELEGATE_EFFORT", "low").strip() or "low"
PERSONAL_INTERVIEW_MAX_SECONDS = 600
PERSONAL_INTERVIEW_EXCEPTION_MAX_QUESTIONS = 3
PERSONAL_CONTEXT_REVIEW_DAYS = 30
PERSONAL_CONTEXT_OUTLIER_COUNT = 2
PERSONAL_CONTEXT_OUTLIER_DAYS = 14
PERSONAL_CONTEXT_DISMISS_DAYS = 7
PERSONAL_AUTOMATION_SHORTLIST_LIMIT = 12
PERSONAL_AUTOMATION_MAX_JEV_QUESTIONS = 24
PERSONAL_AUTOMATION_UNDO_DAYS = 30
PERSONAL_INTERVIEW_TRANSCRIPT_HOURS = 24
PERSONAL_INTERVIEW_CHECKPOINT_DAYS = 7
