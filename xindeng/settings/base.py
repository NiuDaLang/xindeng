# xindeng/settings/base.py
"""
Shared Django settings for xindeng.

Environment-specific values (SECRET_KEY, DEBUG, ALLOWED_HOSTS, DATABASES,
email, caches, channel layers, Celery broker, static/media roots, security
flags, bank accounts) are NOT defined here. Each profile module
(local.py / staging.py) imports * from this file and sets them, reading
fully-suffixed env vars (_PRACTICE / _STAGING) or shared unsuffixed vars.

Profile selection happens in xindeng/settings/__init__.py via DJANGO_ENV.
"""
from pathlib import Path
from dotenv import load_dotenv
import os
from django.core.exceptions import ImproperlyConfigured

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# --- Shared site metadata (override per profile if needed) ---
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "gogocfa@yahoo.co.jp")

# --- Shared static/media directory pointers (profile may override) ---
STATIC_URL = "/static/"
STATICFILES_DIRS = [
    BASE_DIR / "assets",
    BASE_DIR / "static",
]
MEDIA_URL = "/media/"

# --- Shared default PK type ---
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Shared apps / middleware / templates / auth ---
INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    "django_vite",
    "django_password_validators",
    "django_password_validators.password_history",
    "django_htmx",
    "accounts",
    "blog",
    "category",
    "carts",
    "creators",
    "core.apps.CoreConfig",
    "dataentry",
    "emails",
    "orders",
    "settlements",
    "store",
    "taggit",
    "taggit_selectize",
    "django_ckeditor_5",
    "django.contrib.humanize",
    "sekizai",
    "reviews",
    "rest_framework",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
]

SITE_ID = 1

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

ACCOUNT_SIGNUP_FIELDS = ["email*", "username*", "password1*", "password2*"]
ACCOUNT_AUTHENTICATION_METHODS = {"email"}
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_CONFIRM_EMAIL_ON_GET = True

SOCIALACCOUNT_ADAPTER = "accounts.adapter.MySocialAccountAdapter"
SOCIALACCOUNT_QUERY_EMAIL = True
SOCIALACCOUNT_LOGIN_ON_GET = False
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_EMAIL_VERIFICATION = "none"

LOGIN_REDIRECT_URL = "/accounts/dashboard/main/"
LOGOUT_REDIRECT_URL = "/accounts/login/"

SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {"access_type": "online"},
    }
}

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "carts.middleware.CaptureAnonymousSessionMiddleware",
    "carts.middleware.CurrencyMiddleware",
    "allauth.account.middleware.AccountMiddleware",
]

ROOT_URLCONF = "xindeng.urls"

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
                "accounts.context_processors.get_google_api",
                "accounts.context_processors.product_review_count",
                "blog.context_processors.blog_sidebar",
                "blog.context_processors.blog_review_count",
                "carts.context_processors.currency_state",
                "category.context_processors.menu_links",
                "category.context_processors.cart_item_count",
                "creators.context_processors.artisan_message_count",
                "creators.context_processors.site_config_flags",
                "sekizai.context_processors.sekizai",
            ],
        },
    },
]

WSGI_APPLICATION = "xindeng.wsgi.application"
ASGI_APPLICATION = "xindeng.asgi.application"
AUTH_USER_MODEL = "accounts.Account"

# --- Password validation (shared) ---
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
        "OPTIONS": {
            "user_attributes": ("username", "first_name", "last_name", "email"),
            "max_similarity": 0.7,
        },
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {
        "NAME": "django_password_validators.password_history.password_validation.UniquePasswordsValidator",
        "OPTIONS": {"last_passwords": 5},
    },
    {
        "NAME": "django_password_validators.password_character_requirements.password_validation.PasswordCharacterValidator",
        "OPTIONS": {
            "min_length_digit": 1,
            "min_length_alpha": 1,
            "min_length_special": 1,
            "min_length_lower": 1,
            "min_length_upper": 1,
            "special_characters": "~!@#$%^&*()_+{}\":;'[]",
        },
    },
]

PASSWORD_RESET_TIMEOUT = 86400

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --- Vite (dev_mode depends on DEBUG, which is profile-specific; set here from DEBUG) ---
DJANGO_VITE = {
    "default": {
        "dev_mode": False,  # profile overrides after setting DEBUG
        "manifest_path": BASE_DIR / "assets" / "manifest.json",
        "dev_server_host": "localhost",
        "dev_server_port": 5173,
        "static_url_prefix": "",
    }
}

# --- Messages ---
from django.contrib.messages import constants as messages_constants
MESSAGE_TAGS = {
    messages_constants.INFO: "info",
    messages_constants.SUCCESS: "success",
    messages_constants.WARNING: "warning",
    messages_constants.ERROR: "error",
}

TAGGIT_CASE_INSENSITIVE = True

# --- CKEditor (shared) ---
from xindeng.ckeditorconfig import *  # noqa: F401,F403

# --- Third-party keys (shared, unsuffixed) ---
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")
OPENEXCHANGERATES_APP_ID = os.environ.get("OPENEXCHANGERATES_APP_ID")
PAYPAL_RECEIVER_EMAIL = os.environ.get("PAYPAL_RECEIVER_EMAIL")
PAYPAL_ACCESS_TOKEN = os.environ.get("PAYPAL_ACCESS_TOKEN")
PAYPAL_SANDBOX_CLIENT_ID = os.environ.get("PAYPAL_SANDBOX_CLIENT_ID")
PAYPAL_SANDBOX_CLIENT_SECRET = os.environ.get("PAYPAL_SANDBOX_CLIENT_SECRET")
PAYPAL_MODE = os.environ.get("PAYPAL_MODE", "sandbox")
PAYPAL_TEST = True
PAYPAL_CLIENT_ID = os.environ.get("PAYPAL_SANDBOX_CLIENT_ID")
PAYPAL_SECRET = os.environ.get("PAYPAL_SANDBOX_CLIENT_SECRET")
STRIPE_SECRET_KEY_TEST = os.environ.get("STRIPE_SECRET_KEY_TEST")
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID")
IPLOCATE_API_KEY = os.environ.get("IPLOCATE_API_KEY")

SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin-allow-popups"

# --- Celery schedule (shared) ---
from celery.schedules import crontab
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_BEAT_SCHEDULE = {
    "update-exchange-rates-hourly": {
        "task": "orders.tasks.update_exchange_rates",
        "schedule": crontab(minute=0),
    },
    "check-solar-term-daily": {
        "task": "accounts.tasks.update_solar_term_broadcast",
        "schedule": crontab(minute=0, hour=0),
    },
    "purge-old-admin-trap-hits-daily": {
        "task": "accounts.tasks.purge_old_admin_trap_hits",
        "schedule": crontab(minute=30, hour=3),
    },
    "purge-old-login-events-daily": {
        "task": "accounts.tasks.purge_old_login_events",
        "schedule": crontab(minute=45, hour=3),
    },
    "audit-missing-settlement-lines-daily": {
        "task": "settlements.tasks.audit_missing_settlement_lines_task",
        "schedule": crontab(minute=0, hour=4),
    },
}

# --- Bank accounts (single shared set, per updated order_confirmation PDF) ---
# Env names: HRDAYADIPA_BANK_* — one set of details for both practice and staging.
HRDAYADIPA_BANK_AC_NAME = os.environ.get("HRDAYADIPA_BANK_AC_NAME", "")
HRDAYADIPA_ADDRESS_L1 = os.environ.get("HRDAYADIPA_ADDRESS_L1", "")
HRDAYADIPA_ADDRESS_L2 = os.environ.get("HRDAYADIPA_ADDRESS_L2", "")
HRDAYADIPA_BANK_NAME = os.environ.get("HRDAYADIPA_BANK_NAME", "")
HRDAYADIPA_BANK_SWIFT = os.environ.get("HRDAYADIPA_BANK_SWIFT", "")
HRDAYADIPA_BANK_CODE = os.environ.get("HRDAYADIPA_BANK_CODE", "")
HRDAYADIPA_BANK_ACCOUNT_NO = os.environ.get("HRDAYADIPA_BANK_ACCOUNT_NO", "")
HRDAYADIPA_BANK_ADDRESS = os.environ.get("HRDAYADIPA_BANK_ADDRESS", "")
HRDAYADIPA_BANK_SUPPORTED_CURRENCIES = [
    c.strip().upper()
    for c in os.environ.get("HRDAYADIPA_BANK_SUPPORTED_CURRENCIES", "").split(",")
    if c.strip()
]

# Keep the legacy XINDENG_BANK_ACCOUNTS dict shape readable by orders/utils.py.
# Both HKD and CNY point at the same (single) company account for now.
_BANK_ACCOUNT = {
    "bank_name": HRDAYADIPA_BANK_NAME,
    "account_name": HRDAYADIPA_BANK_AC_NAME,
    "account_number": HRDAYADIPA_BANK_ACCOUNT_NO,
    "swift": HRDAYADIPA_BANK_SWIFT,
    "bank_address": HRDAYADIPA_BANK_ADDRESS,
}
XINDENG_BANK_ACCOUNTS = {
    "HKD": _BANK_ACCOUNT,
    "CNY": _BANK_ACCOUNT,
}

# --- Vault (shared paths; profiles set roots) ---
XINDENG_VAULT_MAX_BYTES = 15 * 1024 * 1024
XINDENG_VAULT_ALLOWED_EXTENSIONS = {"pdf", "epub", "zip"}
XINDENG_VAULT_ALLOWED_MIME_TYPES = {
    "pdf": "application/pdf",
    "epub": "application/epub+zip",
    "zip": "application/zip",
}
XINDENG_VAULT_BACKUP_TARGET = os.environ.get("XINDENG_VAULT_BACKUP_TARGET", "")