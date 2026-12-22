# xindeng/settings/local.py
from .base import *  # noqa: F401,F403
import os
from django.core.exceptions import ImproperlyConfigured

_SECRET = os.environ.get("SECRET_KEY_PRACTICE")
if not _SECRET:
    raise ImproperlyConfigured("SECRET_KEY_PRACTICE is not set.")
SECRET_KEY = _SECRET

DEBUG = os.environ.get("DJANGO_DEBUG_PRACTICE", "True").strip() == "True"
print("DEBUG: ", DEBUG)

ALLOWED_HOSTS = ["localhost", "127.0.0.1", "52.62.142.183"]

_PATH = os.environ.get("ADMIN_SECRET_PATH_PRACTICE", "").strip("/")
if not _PATH:
    raise ImproperlyConfigured("ADMIN_SECRET_PATH_PRACTICE is not set.")
if len(_PATH) < 12:
    raise ImproperlyConfigured("ADMIN_SECRET_PATH_PRACTICE must be at least 12 characters.")
if _PATH.lower() in {"admin", "administrator", "backend", "dashboard", "secret"}:
    raise ImproperlyConfigured("ADMIN_SECRET_PATH_PRACTICE is too common.")
ADMIN_SECRET_PATH = _PATH

SITE_DOMAIN = os.environ.get("SITE_DOMAIN_PRACTICE", "http://localhost:8000")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {
            "timeout": 30,
            "init_command": (
                "PRAGMA journal_mode=WAL;"
                "PRAGMA synchronous=NORMAL;"
                "PRAGMA busy_timeout=30000;"
            ),
        },
    }
}

EMAIL_HOST = os.environ.get("EMAIL_HOST_PRACTICE")
EMAIL_PORT = os.environ.get("EMAIL_PORT_PRACTICE")
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER_PRACTICE")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD_PRACTICE")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL_PRACTICE")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS_PRACTICE")

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": "redis://127.0.0.1:6379/1",
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "CONNECTION_POOL_KWARGS": {
                "max_connections": 50,
                "retry_on_timeout": True,
                "health_check_interval": 30,
            },
        },
    }
}

CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL_PRACTICE")

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [("127.0.0.1", 6379)]},
    },
}

STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = BASE_DIR / "media"
XINDENG_VAULT_ROOT = BASE_DIR / "private_digital_vault"

DJANGO_VITE["default"]["dev_mode"] = False