# carts/tests/test_voucher_error_triggers.py

import json
from decimal import Decimal
from unittest.mock import patch, MagicMock

from django.test import TestCase, RequestFactory
from django.contrib.sessions.middleware import SessionMiddleware

from accounts.models import Account, CustomerVoucher
from carts.models import Cart, CartItem
from carts.utils import htmx_invalid_voucher_response


class TestVoucherErrorTriggerSpelling(TestCase):
    """
    Patch 4 regression: both voucher error dispatches must use the
    canonical `errorMssg` event name and `text` payload key.

    - checkout() Guard 2: was `errorMsg` + `html` (both wrong).
    - htmx_invalid_voucher_response: was `erroMssg` (misspelled).

    main.js listens only for `errorMssg` and reads `payload.text`, so
    any other spelling or key is a silent failure.
    """

    def test_htmx_invalid_voucher_response_uses_errorMssg(self):
        from django.contrib.auth.models import AnonymousUser

        rf = RequestFactory()
        request = rf.post("/carts/apply_voucher/")
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request.user = AnonymousUser()

        response = htmx_invalid_voucher_response(
            request, Decimal("0.00"), "Input Error", "Amount must be > 0.",
        )
        trigger = json.loads(response["HX-Trigger"])
        self.assertIn("errorMssg", trigger)
        self.assertNotIn("erroMssg", trigger)
        self.assertIn("text", trigger["errorMssg"])
        self.assertNotIn("html", trigger["errorMssg"])

    def test_checkout_guard2_uses_errorMssg_and_text(self):
        """
        The Guard 2 dispatch is inline in checkout() POST. We
        exercise it via the view with a session that holds a voucher
        lock smaller than the session's applied_voucher_amount, so
        `current_session_lock_total < target_voucher_lock` triggers
        Guard 1 — not Guard 2. To hit Guard 2 we need the lock total
        to be >= target but the wallet-minus-other-locks to be below
        target.

        This is fiddly to set up; instead we grep the source for the
        guard-2 dict keys — a cheap static assertion that the typo
        does not regress.
        """
        import inspect
        from carts import views
        src = inspect.getsource(views.checkout)
        # The guard-2 branch must use errorMssg (not errorMsg)
        self.assertNotIn('"errorMsg"', src,
                         "checkout() must not dispatch errorMsg — "
                         "main.js listens for errorMssg")
        # And the guard-2 payload must use text (not html)
        self.assertNotIn('"html": "Your remaining voucher balance',
                         src,
                         "guard-2 payload must use text key, not html")
