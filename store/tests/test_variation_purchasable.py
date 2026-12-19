# store/tests/test_variation_purchasable.py

from decimal import Decimal
from django.test import TestCase

from category.models import Category
from store.models import Product, ProductVariation


class TestVariationIsPurchasable(TestCase):
    """Backlog 62: is_purchasable + compute_available_stock gate."""

    def _make(self, **kwargs):
        category = Category.objects.create(
            category_name=f"Cat-{Category.objects.count()}",
            slug=f"cat-{Category.objects.count()}",
        )
        defaults = dict(
            product_name="Test Piece",
            category=category,
            status="Published",
            is_active=True,
            is_deleted=False,
            is_physical=True,
            is_digital=False,
            is_voucher=False,
        )
        defaults.update(kwargs)
        product = Product.objects.create(**defaults)
        variation = ProductVariation.objects.create(
            product=product, price=Decimal("100.00"), stock=5, is_available=True,
        )
        return product, variation

    def test_purchasable_default(self):
        _, v = self._make()
        self.assertTrue(v.is_purchasable)
        self.assertEqual(v.compute_available_stock(0), 5)
        self.assertEqual(v.compute_available_stock(2), 3)

    def test_not_purchasable_when_variation_unavailable(self):
        _, v = self._make()
        v.is_available = False
        v.save()
        self.assertFalse(v.is_purchasable)
        self.assertEqual(v.compute_available_stock(0), 0)

    def test_not_purchasable_when_product_inactive(self):
        p, v = self._make(is_active=False)
        self.assertFalse(v.is_purchasable)
        self.assertEqual(v.compute_available_stock(0), 0)

    def test_not_purchasable_when_product_deleted(self):
        p, v = self._make(is_deleted=True)
        self.assertFalse(v.is_purchasable)
        self.assertEqual(v.compute_available_stock(0), 0)

    def test_not_purchasable_when_product_unpublished(self):
        p, v = self._make(status="Unpublished")
        self.assertFalse(v.is_purchasable)
        self.assertEqual(v.compute_available_stock(0), 0)

    def test_instant_eproduct_returns_stock_when_purchasable(self):
        p, v = self._make(is_physical=False, is_digital=True)
        p.digital_fulfillment_type = "INSTANT"
        p.save()
        v.save()  # save() forces stock=1 and is_available=True
        self.assertTrue(v.is_instant_eproduct)
        self.assertTrue(v.is_purchasable)
        self.assertEqual(v.compute_available_stock(3), 1)