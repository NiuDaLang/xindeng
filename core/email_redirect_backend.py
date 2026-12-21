# core/email_redirect_backend.py
from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend


class StagingRedirectEmailBackend(EmailBackend):
    """
    SMTP backend that, when STAGING_EMAIL_REDIRECT is set, rewrites any
    recipient not on STAGING_EMAIL_ALLOWLIST to the redirect address and
    prefixes the subject with [STAGING → intended@recipient].
    """
    def send_messages(self, email_messages):
        redirect = getattr(settings, "STAGING_EMAIL_REDIRECT", "") or ""
        allow = set(getattr(settings, "STAGING_EMAIL_ALLOWLIST", []) or [])
        if redirect:
            for msg in email_messages:
                intended = list(msg.to or [])
                non_allowed = [a for a in intended if a.lower() not in allow]
                allowed = [a for a in intended if a.lower() in allow]

                if non_allowed and not allowed:
                    first = non_allowed[0]
                    msg.subject = f"[STAGING → {first}] {msg.subject}"
                    msg.to = [redirect]
                    msg.cc = []
                    msg.bcc = [redirect] if msg.bcc else []
                elif non_allowed:
                    msg.to = allowed
                    msg.cc = []
                    msg.bcc = list(msg.bcc or []) + [redirect]
                    msg.subject = f"[STAGING] {msg.subject}"
                # If all recipients are allowlisted, send as-is.
        return super().send_messages(email_messages)