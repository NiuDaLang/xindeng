# orders/tests/test_cancellation_perk_reversal.py

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, RequestFactory
from django.utils import timezone
from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.messages.storage.fallback import FallbackStorage

from accounts.models import Account, Perk
from carts.models import Cart, ProformaInvoice
from orders.models import Order, OrderProduct
from store.models import Product, ProductVariation, Category


def _attach_session_and_messages(request):
    """Gotcha 122: attach session + FallbackStorage to a RequestFactory request."""
    SessionMiddleware(lambda r: None).process_request(request)
    request.session.save()
    request._messages = FallbackStorage(request)
    request.session['_messages'] = request._messages


def _make_eligible_order_product(order, price=Decimal("100.00")):
    """
    Create a physical, not-dispatched OrderProduct so
    evaluate_cancellation_details() returns eligible.

    Fill in any additional non-null fields your Category / Product /
    ProductVariation models require — this is the minimal shape.
    """
    category = Category.objects.create(
        category_name="Test Cat",
        slug="test-cat-perk-reversal",
    )
    product = Product.objects.create(
        product_name="Test Product",
        slug="test-product-perk-reversal",
        category=category,
        is_physical=True,
        is_digital=False,
        is_voucher=False,
    )
    variation = ProductVariation.objects.create(
        product=product,
        price=price,
        stock=10,
    )
    return OrderProduct.objects.create(
        order=order,
        product=product,
        product_variation=variation,
        product_price=price,
        quantity=1,
        ordered=False,
    )


class TestHoldPendingCancellationReversesPerk(TestCase):
    """
    Patch 2a regression: process_order_cancellation's Hold_Pending
    branch must call reverse_perk_usage_at_cancellation.
    """

    def setUp(self):
        self.user = Account.objects.create_user(
            username="perkcancel", email="perkcancel@example.com",
            receive_newsletter=False, password="x", is_active=True,
        )
        self.perk = Perk.objects.create(
            code="PERK_HOLD_TEST",
            description="test",
            discount_type="percentage",
            discount_value=Decimal("10"),
            valid_from=timezone.now() - timedelta(days=1),
            max_uses=10,
        )
        self.cart = Cart.objects.create(cart_id="hold-test-cart", user=self.user)
        self.invoice = ProformaInvoice.objects.create(
            cart=None,
            user=self.user,
            proforma_order_number="HK-HOLDTEST1",
            email=self.user.email,
            is_ordered=True,
            order_settled=False,
            payment_method="BANK_TRANSFER",
            inventory_hold_expiry=timezone.now() + timedelta(hours=72),
            voucher_applied=Decimal("0.00"),
            total_due=Decimal("100.00"),
        )
        self.order = Order.objects.create(
            user=self.user,
            order_number="HK-HOLDTEST1",
            email=self.user.email,
            offer_code="PERK_HOLD_TEST",
            is_ordered=False,
            order_status="Hold_Pending",
            inventory_hold_expiry=self.invoice.inventory_hold_expiry,
            total_due=Decimal("100.00"),
            voucher_applied=Decimal("0.00"),
        )
        # ← the missing piece: an eligible line so the eligibility gate passes
        self.order_product = _make_eligible_order_product(self.order)

    def _request(self):
        request = RequestFactory().post(
            "/orders/cancel_request/HK-HOLDTEST1/?refund_type=cash"
        )
        request.user = self.user
        _attach_session_and_messages(request)
        return request

    def test_hold_pending_cancel_calls_reverse_perk(self):
        from orders.views import process_order_cancellation

        with patch("orders.utils.reverse_perk_usage_at_cancellation",
                   return_value="reversed") as mock_reverse:
            process_order_cancellation(self._request(), "HK-HOLDTEST1")

        mock_reverse.assert_called_once()
        called_order = mock_reverse.call_args[0][0]
        self.assertEqual(called_order.order_number, "HK-HOLDTEST1")

    def test_hold_pending_cancel_reversal_failure_does_not_abort_cancel(self):
        from orders.views import process_order_cancellation

        with patch("orders.utils.reverse_perk_usage_at_cancellation",
                   side_effect=RuntimeError("boom")) as mock_reverse:
            process_order_cancellation(self._request(), "HK-HOLDTEST1")

        mock_reverse.assert_called_once()
        self.order.refresh_from_db()
        self.assertEqual(self.order.order_status, "Cancelled")


class TestPaidCancellationReversesPerk(TestCase):
    """
    Patch 2b: the main branch also calls reverse_perk_usage_at_cancellation.
    Uses a discount-free order (discount=0) so the
    evaluate_cancellation_details gate passes.
    """

    def setUp(self):
        self.user = Account.objects.create_user(
            username="paidperk", email="paidperk@example.com",
            receive_newsletter=False, password="x", is_active=True,
        )
        self.order = Order.objects.create(
            user=self.user,
            order_number="HK-PAIDPERK1",
            email=self.user.email,
            offer_code="PERK_PAID_TEST",
            is_ordered=True,
            order_status="Processing",
            total_due=Decimal("100.00"),
            voucher_applied=Decimal("0.00"),
            discount=Decimal("0.00"),
        )
        self.order_product = _make_eligible_order_product(self.order)

    def _request(self):
        request = RequestFactory().post(
            "/orders/cancel_request/HK-PAIDPERK1/?refund_type=voucher"
        )
        request.user = self.user
        _attach_session_and_messages(request)
        return request

    def test_paid_cancel_calls_reverse_perk(self):
        from orders.views import process_order_cancellation

        with patch("orders.utils.reverse_perk_usage_at_cancellation",
                   return_value="reversed") as mock_reverse:
            process_order_cancellation(self._request(), "HK-PAIDPERK1")

        mock_reverse.assert_called_once()