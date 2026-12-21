# xindeng/settings/__init__.py
import os

_ENV = os.environ.get("DJANGO_ENV", "local").strip().lower()

if _ENV == "staging":
    from .staging import *  # noqa: F401,F403
elif _ENV == "production":
    from .staging import *  # placeholder until production profile is written
else:
    from .local import *  # noqa: F401,F403