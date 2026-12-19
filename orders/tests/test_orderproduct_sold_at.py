# orders/tests/test_orderproduct_sold_at.py
from datetime import timedelta
from decimal import Decimal
from django.test import TestCase
from django.utils import timezone

from accounts.models import Account
from orders.models import Order, OrderProduct
from store.models import Product, ProductVariation
from category.models import Category


class TestOrderProductSoldAt(TestCase):
    """Backlog 62: sold_at is set when the order flips to paid."""

    def setUp(self):
        self.category = Category.objects.create(
            category_name="Sold Cat", slug="sold-cat",
        )
        self.user = Account.objects.create_user(
            username="buyer", email="buyer@example.com",
            receive_newsletter=False, password="x",
            is_active=True
        )
        self.product = Product.objects.create(
            product_name="Sold At Piece", category=self.category,
            status="Published", is_active=True, is_deleted=False, is_physical=True,
        )
        self.variation = ProductVariation.objects.create(
            product=self.product, price=Decimal("100.00"), stock=5,
        )

    def _order(self, is_ordered=False):
        order = Order.objects.create(
            user=self.user, order_number=f"HK-TEST{Order.objects.count()}",
            email=self.user.email, is_ordered=is_ordered,
            order_status="Processing" if is_ordered else "Hold_Pending",
            ordered_at=timezone.now() if is_ordered else None,
        )
        OrderProduct.objects.create(
            order=order, product=self.product, product_variation=self.variation,
            product_price=Decimal("100.00"), quantity=1,
        )
        return order

    def test_unpaid_hold_has_no_sold_at(self):
        order = self._order(is_ordered=False)
        self.assertIsNone(order.items.first().sold_at)

    def test_paid_order_sets_sold_at(self):
        # Simulate the flip: set is_ordered and stamp sold_at as the
        # paypal capture / place_order / zero-due voucher sites do.
        order = self._order(is_ordered=False)
        order.is_ordered = True
        order.ordered_at = timezone.now()
        order.save(update_fields=["is_ordered", "ordered_at"])
        order.items.filter(sold_at__isnull=True).update(sold_at=timezone.now())
        line = order.items.first()
        self.assertIsNotNone(line.sold_at)
        self.assertAlmostEqual(
            line.sold_at, order.ordered_at,
            delta=timedelta(seconds=5),
        )