# orders/tests/test_paypal_create_order_error_path.py

from decimal import Decimal
from unittest.mock import patch, MagicMock

from django.test import TestCase, RequestFactory
from django.utils import timezone

from accounts.models import Account
from carts.models import Cart, CartItem, ProformaInvoice
from orders.models import Order
from store.models import Product, ProductVariation, Category


class TestCreatePaypalOrderErrorBranch(TestCase):
    """
    Patch 5 regression: when PayPal's create_order returns a non-2xx,
    the view must return a clean 400 JSON with the specific error
    message — not raise FieldError from a stale
    ProformaInvoice.payment_started_at reference.

    We mock `orders.paypal.client.orders.create_order` to return a
    400-status response, then assert the view returns 400 with the
    expected JSON body (no 500, no FieldError traceback).
    """

    def setUp(self):
        self.user = Account.objects.create_user(
            username="paypalerr", email="paypalerr@example.com",
            receive_newsletter=False, password="x", is_active=True,
        )
        self.cart = Cart.objects.create(cart_id="paypalerr-cart", user=self.user)
        self.invoice = ProformaInvoice.objects.create(
            cart=self.cart,
            user=self.user,
            proforma_order_number="HK-PAYPALERR1",
            email=self.user.email,
            is_ordered=False,
            currency_code="HKD",
            cart_total=Decimal("100.00"),
            cart_total_foreign=Decimal("100.00"),
            shipping_cost_amount_foreign=Decimal("0.00"),
            tax_amount_foreign=Decimal("0.00"),
            discount_amount_foreign=Decimal("0.00"),
            applied_voucher_amount_foreign=Decimal("0.00"),
            total_due=Decimal("100.00"),
            total_due_foreign=Decimal("100.00"),
            locked_exchange_rate=Decimal("1.0000"),
        )

    def test_non_2xx_returns_400_json_not_field_error(self):
        from orders import paypal as paypal_module

        # Mock the SDK response: non-2xx status
        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.body = {"name": "INVALID_REQUEST"}

        rf = RequestFactory()
        request = rf.post(
            f"/orders/api/paypal/create_paypal_order/"
            f"?invoice=HK-PAYPALERR1&foreign_currency_code=HKD&locked_rate=1.0000"
        )
        request.user = self.user
        from django.contrib.sessions.middleware import SessionMiddleware
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()

        with patch.object(
            paypal_module.client.orders, "create_order",
            return_value=mock_response,
        ):
            response = paypal_module.create_paypal_order(request)

        self.assertEqual(response.status_code, 400)
        import json
        body = json.loads(response.content)
        self.assertEqual(
            body["error"], "PayPal rejected order configuration parameters.",
            "error branch must return the specific 400 JSON, not a "
            "FieldError-derived generic message",
        )
        # And importantly: the generic exception branch did NOT fire
        self.assertNotIn("payment_started_at", body.get("error", ""))
        self.assertNotIn("no such column", body.get("error", "").lower())