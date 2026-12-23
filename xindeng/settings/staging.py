# xindeng/settings/staging.py
from .base import *  # noqa: F401,F403
import os
from django.core.exceptions import ImproperlyConfigured

_SECRET = os.environ.get("SECRET_KEY_STAGING")
if not _SECRET:
    raise ImproperlyConfigured("SECRET_KEY_STAGING is not set.")
SECRET_KEY = _SECRET

DEBUG = False

ALLOWED_HOSTS = ["staging.hrdayadipa.com", "18.140.216.156"]
CSRF_TRUSTED_ORIGINS = ["https://staging.hrdayadipa.com"]

SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 3600
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

_PATH = os.environ.get("ADMIN_SECRET_PATH_STAGING", "").strip("/")
if not _PATH:
    raise ImproperlyConfigured("ADMIN_SECRET_PATH_STAGING is not set.")
if len(_PATH) < 12:
    raise ImproperlyConfigured("ADMIN_SECRET_PATH_STAGING must be at least 12 characters.")
if _PATH.lower() in {"admin", "administrator", "backend", "dashboard", "secret"}:
    raise ImproperlyConfigured("ADMIN_SECRET_PATH_STAGING is too common.")
ADMIN_SECRET_PATH = _PATH

SITE_DOMAIN = os.environ.get("SITE_DOMAIN_STAGING", "https://staging.hrdayadipa.com")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("DB_NAME_STAGING", "postgres"),
        "USER": os.environ.get("DB_USER_STAGING", "hddbmaster"),
        "PASSWORD": os.environ.get("DB_PASSWORD_STAGING", ""),
        "HOST": os.environ.get("DB_HOST_STAGING", ""),
        "PORT": os.environ.get("DB_PORT_STAGING", "5432"),
        "CONN_MAX_AGE": 60,
    }
}

EMAIL_BACKEND = "core.email_redirect_backend.StagingRedirectEmailBackend"
EMAIL_HOST = os.environ.get("EMAIL_HOST_STAGING", "mail.privateemail.com")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT_STAGING", "465"))
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL_STAGING", "True").strip() == "True"
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER_STAGING", "noreply@hrdayadipa.com")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD_STAGING", "")
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL_STAGING",
    "心燈 | Hṛdayadīpa (हृदयदीप) <noreply@hrdayadipa.com>",
)

STAGING_EMAIL_REDIRECT = os.environ.get("STAGING_EMAIL_REDIRECT", "")
STAGING_EMAIL_ALLOWLIST = [
    a.strip().lower()
    for a in os.environ.get("STAGING_EMAIL_ALLOWLIST", "").split(",")
    if a.strip()
]

CELERY_TASK_ALWAYS_EAGER = True
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = BASE_DIR / "media"
XINDENG_VAULT_ROOT = BASE_DIR / "private_digital_vault"

DJANGO_VITE["default"]["dev_mode"] = False