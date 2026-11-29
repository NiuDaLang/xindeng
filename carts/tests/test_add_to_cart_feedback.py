# carts/tests/test_add_to_cart_feedback.py
"""
Backlog 57 — Cart "Add to Cart" feedback.

Pins the behaviours added in the Backlog 57 session:

  * add_to_cart_htmx emits an HX-Trigger of `cartItemAdded` with a
    self-contained payload (product name, sku, quantity, item_count,
    subtotal, subtotal_foreign, currency_symbol).
  * The trigger is emitted ONLY on the success path — 404s and
    exceptions never reach the HX-Trigger assignment.
  * The OOB response body carries an `#cart_count_icon` span with the
    correct count and the correct class treatment (>0 → badge-primary,
    ==0 → bg-transparent + text-transparent).
  * Removing the last cart item emits the hidden-at-zero badge.

These tests deliberately do NOT assert on the toast HTML or the JS
listener — those are in static/js/main.js and are out of scope for
the Django test runner. They assert the HTTP-level contract the JS
listener consumes.

Fixture gotchas (worth recording in the next consolidation):

  * Account.MyAccountManager.create_user OVERRIDES Django's and
    requires `email` and `receive_newsletter` in addition to the usual
    kwargs. Omitting either raises TypeError at setup. `is_active`
    still defaults False (gotcha 112) and must be passed explicitly.
  * Product.category is null=False — the FK is required at the DB
    level. Product.creator is null=True; leaving it unset is fine for
    tests that don't exercise creator-scoped logic.
  * Category.product_format is a CharField with the choices
    ('physical', 'e-product', 'donation'); pass one of those literals.
"""

import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from carts.models import Cart, CartItem
from category.models import Category
from store.models import Product, ProductVariation


class CartItemAddedTriggerTests(TestCase):
    """add_to_cart_htmx must fire an HX-Trigger of cartItemAdded."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        # gotcha 112: Account.is_active defaults False; create_user does
        # not set it. Without is_active=True force_login succeeds but
        # @login_required redirects on the next request.
        #
        # Account's MyAccountManager.create_user OVERRIDES Django's and
        # requires `email` and `receive_newsletter` as positional-or-
        # keyword args. Omitting either raises TypeError at fixture
        # setup. This is a project-local signature, not upstream Django.
        cls.user = User.objects.create_user(
            username="cart-trigger-user",
            password="x",
            is_active=True,
            email="cart-trigger-user@example.test",
            receive_newsletter=False,
        )

        cls.category = Category.objects.create(
            category_name="Test Category",
            slug="test-category",
            product_format="physical",
        )

        # Product.category is null=False — the FK must be supplied.
        # Product.creator is null=True, so we leave it unset; the
        # Backlog 57 trigger does not touch creator-scoped logic.
        cls.product = Product.objects.create(
            product_name="Trigger Test Product",
            slug="trigger-test-product",
            category=cls.category,
            is_physical=False,
            is_voucher=False,
            status="Published",
            is_active=True,
        )

        cls.variation = ProductVariation.objects.create(
            product=cls.product,
            price=Decimal("1280.00"),
            stock=10,
        )

    def _post_add(self, quantity=1):
        return self.client.post(
            reverse("add_to_cart_htmx"),
            data={
                "product_id": self.product.id,
                "selected_variation": self.variation.id,
                "quantity": quantity,
            },
            HTTP_HX_REQUEST="true",
        )

    def test_emits_cartItemAdded_trigger(self):
        self.client.force_login(self.user)
        resp = self._post_add()

        self.assertEqual(resp.status_code, 200)

        raw = resp.headers.get("HX-Trigger")
        self.assertIsNotNone(
            raw,
            "add_to_cart_htmx must emit an HX-Trigger header",
        )
        payload = json.loads(raw)
        self.assertIn("cartItemAdded", payload)

        detail = payload["cartItemAdded"]
        self.assertEqual(detail["product_name"], "Trigger Test Product")
        self.assertEqual(detail["quantity"], 1)
        self.assertEqual(detail["item_count"], 1)
        self.assertIsInstance(detail["sku"], str)
        self.assertTrue(detail["sku"])
        # subtotal is the formatted string the header shows
        self.assertEqual(detail["subtotal"], "1,280.00")
        # subtotal_foreign is sanitized (no commas) for numeric consumers
        self.assertNotIn(",", detail["subtotal_foreign"])
        self.assertIsInstance(detail["currency_symbol"], str)

    def test_trigger_reflects_accumulated_quantity(self):
        self.client.force_login(self.user)
        self._post_add(quantity=1)
        resp = self._post_add(quantity=2)

        payload = json.loads(resp.headers["HX-Trigger"])
        self.assertEqual(payload["cartItemAdded"]["quantity"], 2)
        self.assertEqual(payload["cartItemAdded"]["item_count"], 3)

    def test_no_trigger_on_404_missing_variation(self):
        """A missing ProductVariation raises 404 before the trigger is set."""
        self.client.force_login(self.user)
        resp = self.client.post(
            reverse("add_to_cart_htmx"),
            data={
                "product_id": self.product.id,
                "selected_variation": 999999,
                "quantity": 1,
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 404)
        self.assertIsNone(resp.headers.get("HX-Trigger"))

    def test_badge_oob_present_with_badge_primary_class(self):
        """
        The response body must contain the OOB #cart_count_icon span,
        showing the correct count and the badge-primary class (item > 0).
        """
        self.client.force_login(self.user)
        resp = self._post_add()
        body = resp.content.decode()

        self.assertIn('id="cart_count_icon"', body)
        self.assertIn('hx-swap-oob="true"', body)

        # Slice from the icon span's id to the next `>` — enough to
        # inspect the class attribute. This is deliberately tolerant of
        # whitespace inside the span content.
        idx = body.index('id="cart_count_icon"')
        icon_fragment = body[idx : idx + 300]

        self.assertIn("badge-primary", icon_fragment)
        self.assertNotIn("bg-transparent", icon_fragment)
        self.assertNotIn("text-transparent", icon_fragment)
        self.assertIn("cart-update-pop", icon_fragment)


class EmptyCartBadgeTests(TestCase):
    """
    When the last item is removed, the OOB badge must hide visually
    (bg-transparent + text-transparent) and show `0` as its content.
    """

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.user = User.objects.create_user(
            username="empty-cart-user",
            password="x",
            is_active=True,
            email="empty-cart-user@example.test",
            receive_newsletter=False,
        )

        cls.category = Category.objects.create(
            category_name="Empty Cart Category",
            slug="empty-cart-category",
            product_format="physical",
        )

        cls.product = Product.objects.create(
            product_name="Last Item",
            slug="last-item",
            category=cls.category,
            is_physical=False,
            is_voucher=False,
            status="Published",
            is_active=True,
        )

        cls.variation = ProductVariation.objects.create(
            product=cls.product,
            price=Decimal("10.00"),
            stock=10,
        )

    def test_delete_last_item_emits_hidden_badge(self):
        self.client.force_login(self.user)
        cart, _ = Cart.objects.get_or_create(user=self.user)
        item = CartItem.objects.create(
            cart=cart,
            product_variation=self.variation,
            quantity=1,
            user=self.user,
        )

        resp = self.client.post(
            reverse("delete_cart_item", args=[item.id]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)

        body = resp.content.decode()
        idx = body.index('id="cart_count_icon"')
        icon_fragment = body[idx : idx + 300]

        self.assertIn("bg-transparent", icon_fragment)
        self.assertIn("text-transparent", icon_fragment)
        self.assertNotIn("badge-primary", icon_fragment)
        # The span content is exactly the numeral 0 (surrounding
        # whitespace stripped in the cleaned-up update_header_cart_summary).
        self.assertIn(">0<", icon_fragment.replace("\n", "").replace(" ", ""))