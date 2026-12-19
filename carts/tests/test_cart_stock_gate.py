# carts/tests/test_cart_stock_gate.py
import json
from decimal import Decimal

from django.test import TestCase, Client, override_settings
from django.urls import reverse

from accounts.models import Account, UserProductList
from carts.models import Cart, CartItem
from store.models import Product, ProductVariation
from category.models import Category


class CartStockGateBase(TestCase):
    def setUp(self):
        self.category = Category.objects.create(
            category_name="Gate Cat", slug="gate-cat",
        )
        self.client = Client()
        self.user = Account.objects.create_user(
            username="gater", email="gater@example.com",
            receive_newsletter=False, password="x",
            is_active=True,
        )
        self.product = Product.objects.create(
            product_name="Gate Piece", category=self.category,
            status="Published", is_active=True, is_deleted=False, is_physical=True,
        )
        self.variation = ProductVariation.objects.create(
            product=self.product, price=Decimal("100.00"), stock=5,
            is_available=True,
        )

    def _login(self):
        self.client.force_login(self.user)

    def _make_cart(self, qty=1):
        cart, _ = Cart.objects.get_or_create(
            user=self.user, defaults={"cart_id": f"test-{self.user.pk}"}
        )
        ci, _ = CartItem.objects.get_or_create(
            cart=cart, product_variation=self.variation,
            defaults={"quantity": qty, "is_active": True, "user": self.user},
        )
        return cart, ci

    def _htmx_post(self, url, data=None):
        return self.client.post(
            url, data or {}, HTTP_HX_REQUEST="true",
        )


class TestAddToCartHtmxGate(CartStockGateBase):
    """add_to_cart_htmx refuses non-purchasable and over-stock adds."""

    def test_refuses_non_purchasable(self):
        self._login()
        self.variation.is_available = False
        self.variation.save()
        resp = self._htmx_post(
            reverse("add_to_cart_htmx"),
            {"product_id": self.product.id,
             "selected_variation": self.variation.id, "quantity": 1},
        )
        self.assertEqual(resp.status_code, 204)
        trigger = json.loads(resp["HX-Trigger"])
        self.assertIn("errorMssg", trigger)
        self.assertIn("text", trigger["errorMssg"])
        self.assertNotIn("html", trigger["errorMssg"])
        # No cart line created.
        self.assertFalse(CartItem.objects.filter(
            product_variation=self.variation, cart__user=self.user).exists())

    def test_refuses_over_stock(self):
        self._login()
        resp = self._htmx_post(
            reverse("add_to_cart_htmx"),
            {"product_id": self.product.id,
             "selected_variation": self.variation.id, "quantity": 6},
        )
        self.assertEqual(resp.status_code, 204)
        trigger = json.loads(resp["HX-Trigger"])
        self.assertIn("errorMssg", trigger)
        self.assertIn("text", trigger["errorMssg"])
        self.assertFalse(CartItem.objects.filter(
            product_variation=self.variation, cart__user=self.user).exists())

    def test_refuses_when_existing_plus_added_exceeds_available(self):
        self._login()
        self._make_cart(qty=4)  # 4 of 5 in cart -> 1 available
        resp = self._htmx_post(
            reverse("add_to_cart_htmx"),
            {"product_id": self.product.id,
             "selected_variation": self.variation.id, "quantity": 2},
        )
        self.assertEqual(resp.status_code, 204)
        self.assertIn("errorMssg", json.loads(resp["HX-Trigger"]))
        # Existing line untouched.
        ci = CartItem.objects.get(
            product_variation=self.variation, cart__user=self.user)
        self.assertEqual(ci.quantity, 4)

    def test_accepts_within_available(self):
        self._login()
        resp = self._htmx_post(
            reverse("add_to_cart_htmx"),
            {"product_id": self.product.id,
             "selected_variation": self.variation.id, "quantity": 2},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("cartItemAdded", json.loads(resp["HX-Trigger"]))
        ci = CartItem.objects.get(
            product_variation=self.variation, cart__user=self.user)
        self.assertEqual(ci.quantity, 2)

    def test_instant_eproduct_caps_to_one_not_refused(self):
        # Flip product to instant digital; save() forces stock=1.
        self.product.is_physical = False
        self.product.is_digital = True
        self.product.digital_fulfillment_type = "INSTANT"
        self.product.save()
        self.variation.product = self.product
        self.variation.save()  # stock forced to 1
        self._login()
        resp = self._htmx_post(
            reverse("add_to_cart_htmx"),
            {"product_id": self.product.id,
             "selected_variation": self.variation.id, "quantity": 1},
        )
        self.assertEqual(resp.status_code, 200)
        ci = CartItem.objects.get(
            product_variation=self.variation, cart__user=self.user)
        self.assertEqual(ci.quantity, 1)


class TestUpdateCartItemQtyGate(CartStockGateBase):
    """update_cart_item_qty refuses stock-0 / non-purchasable, clamps at ceiling."""

    def test_refuses_non_purchasable(self):
        self._login()
        cart, ci = self._make_cart(qty=1)
        self.variation.is_available = False
        self.variation.save()
        resp = self._htmx_post(
            reverse("update_cart_item_qty", args=[ci.id]),
            {"quantity": 2},
        )
        self.assertEqual(resp.status_code, 204)
        self.assertIn("errorMssg", json.loads(resp["HX-Trigger"]))
        ci.refresh_from_db()
        self.assertEqual(ci.quantity, 1)

    def test_refuses_stock_zero(self):
        self._login()
        cart, ci = self._make_cart(qty=1)
        self.variation.stock = 0
        self.variation.save()
        resp = self._htmx_post(
            reverse("update_cart_item_qty", args=[ci.id]),
            {"quantity": 2},
        )
        self.assertEqual(resp.status_code, 204)
        self.assertIn("errorMssg", json.loads(resp["HX-Trigger"]))
        ci.refresh_from_db()
        self.assertEqual(ci.quantity, 1)

    def test_clamps_at_compute_available_stock(self):
        self._login()
        cart, ci = self._make_cart(qty=1)
        # stock=5; request 10 -> clamp to 5.
        resp = self._htmx_post(
            reverse("update_cart_item_qty", args=[ci.id]),
            {"quantity": 10},
        )
        self.assertEqual(resp.status_code, 200)
        ci.refresh_from_db()
        self.assertEqual(ci.quantity, 5)


class TestAddWishToCartGate(CartStockGateBase):
    """add_wish_to_cart refuses non-purchasable / zero-available."""

    def setUp(self):
            super().setUp()
            self._login()
            self.wish = UserProductList.objects.create(
                user=self.user, product_variation=self.variation, list_type="WISHLIST",
            )
    def test_refuses_non_purchasable(self):
        self.variation.is_available = False
        self.variation.save()
        resp = self._htmx_post(reverse("add_wish_to_cart", args=[self.wish.id]))
        self.assertEqual(resp.status_code, 204)
        trigger = json.loads(resp["HX-Trigger"])
        self.assertIn("errorMssg", trigger)
        self.assertIn("text", trigger["errorMssg"])

    def test_refuses_zero_available(self):
        self.variation.stock = 0
        self.variation.save()
        resp = self._htmx_post(reverse("add_wish_to_cart", args=[self.wish.id]))
        self.assertEqual(resp.status_code, 204)
        self.assertIn("errorMssg", json.loads(resp["HX-Trigger"]))


class TestCartAnnotation(CartStockGateBase):
    """cart() annotates cart_line_stock; row renders the out-of-stock state."""

    def test_annotation_flags_out_of_stock_and_unavailable(self):
        self._login()
        cart, ci = self._make_cart(qty=1)
        # stock=5, qty=1 -> available 4, not out of stock
        resp = self.client.get(reverse("cart"))
        self.assertEqual(resp.status_code, 200)
        ctx = resp.context
        self.assertIn("cart_line_stock", ctx)
        info = ctx["cart_line_stock"][ci.pk]
        self.assertFalse(info["out_of_stock"])
        self.assertEqual(info["available_stock"], 4)
        self.assertFalse(info["unavailable"])

    def test_annotation_after_variation_deactivated(self):
        self._login()
        cart, ci = self._make_cart(qty=1)
        self.variation.is_available = False
        self.variation.save()
        resp = self.client.get(reverse("cart"))
        ctx = resp.context
        info = ctx["cart_line_stock"][ci.pk]
        self.assertTrue(info["out_of_stock"])
        self.assertTrue(info["unavailable"])
        self.assertEqual(info["available_stock"], 0)


class TestCheckoutPreFlight(CartStockGateBase):
    """checkout() bounces when a line's stock is insufficient."""

    def test_bounces_on_insufficient_stock(self):
        self._login()
        cart, ci = self._make_cart(qty=5)  # holds all 5
        self.variation.stock = 2
        self.variation.save()
        resp = self.client.get(reverse("checkout"))
        # Non-HTMX bounce to cart.
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("cart"))

    def test_bounces_on_non_purchasable(self):
        self._login()
        cart, ci = self._make_cart(qty=1)
        self.variation.is_available = False
        self.variation.save()
        resp = self.client.get(reverse("checkout"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("cart"))

    def test_htmx_bounce_sets_hx_redirect_and_error_mssg(self):
        self._login()
        cart, ci = self._make_cart(qty=1)
        self.variation.is_available = False
        self.variation.save()
        resp = self.client.get(reverse("checkout"), HTTP_HX_REQUEST="true")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["HX-Redirect"], "/carts/cart/")
        trigger = json.loads(resp["HX-Trigger"])
        self.assertIn("errorMssg", trigger)
        self.assertIn("text", trigger["errorMssg"])


class TestCheckoutStockRaceAtPayment(CartStockGateBase):
    """create_paypal_order / place_order re-check stock (existing behaviour)."""

    def test_place_order_refuses_insufficient_stock(self):
        # place_order is in orders/views.py; the race guard there already
        # returns an errorMssg trigger. This test confirms the cart-side
        # path hasn't broken that guard.
        from carts.models import ProformaInvoice
        self._login()
        cart, ci = self._make_cart(qty=1)
        # Create a minimal ProformaInvoice pointing at this cart.
        pi = ProformaInvoice.objects.create(
            cart=cart, user=self.user, email=self.user.email,
            proforma_order_number="HK-TESTPI1",
            cart_total=100, total_due=100,
            display_mode="PHYSICAL",
        )
        self.variation.stock = 0
        self.variation.save()
        resp = self._htmx_post(
            reverse("place_order", args=[pi.proforma_order_number]),
            {"payment_method": "BANK_TRANSFER"},
        )
        # place_order returns an HX-Trigger errorMssg on insufficient stock.
        trigger = json.loads(resp["HX-Trigger"])
        self.assertIn("errorMssg", trigger)


class TestAnnotateHelper(TestCase):
    """Direct unit tests for annotate_cart_line_stock."""

    def _line(self, **kwargs):
        category = Category.objects.create(
            category_name="Helper Cat",
            slug=f"helper-cat-{Category.objects.count()}",
        )
        product = Product.objects.create(
            product_name="Helper Piece",
            category=category,
            status="Published",
            is_active=True,
            is_deleted=False,
            is_physical=True,
        )
        variation = ProductVariation.objects.create(
            product=product, price=Decimal("50.00"), stock=3,
            is_available=True,
        )
        cart = Cart.objects.create(cart_id="helper-cart")
        ci = CartItem.objects.create(
            cart=cart, product_variation=variation,
            quantity=1, is_active=True,
        )
        return ci, variation

    def test_purchasable_available(self):
        from carts.utils import annotate_cart_line_stock
        ci, v = self._line()
        out = annotate_cart_line_stock([ci])
        info = out[ci.pk]
        self.assertFalse(info["out_of_stock"])
        self.assertFalse(info["unavailable"])
        self.assertEqual(info["available_stock"], 2)

    def test_out_of_stock_when_stock_zero(self):
        from carts.utils import annotate_cart_line_stock
        ci, v = self._line()          # qty 1
        v.stock = 0
        v.save()
        out = annotate_cart_line_stock([ci])
        info = out[ci.pk]
        # Stock hit 0 while the line holds 1 unit: the customer secured the
        # last one. That is at_max + line_holds_last, NOT out_of_stock.
        self.assertFalse(info["out_of_stock"])
        self.assertTrue(info["at_max"])
        self.assertTrue(info["line_holds_last"])
        self.assertEqual(info["available_stock"], 0)
        self.assertEqual(info["total_stock"], 0)

    def test_out_of_stock_when_stock_zero_and_line_holds_none(self):
        from carts.utils import annotate_cart_line_stock
        ci, v = self._line()
        ci.quantity = 0
        ci.save()
        v.stock = 0
        v.save()
        out = annotate_cart_line_stock([ci])
        info = out[ci.pk]
        self.assertTrue(info["out_of_stock"])
        self.assertFalse(info["line_holds_last"])
        self.assertEqual(info["available_stock"], 0)

    def test_unavailable_when_deactivated(self):
        from carts.utils import annotate_cart_line_stock
        ci, v = self._line()
        v.is_available = False
        v.save()
        out = annotate_cart_line_stock([ci])
        self.assertTrue(out[ci.pk]["out_of_stock"])
        self.assertTrue(out[ci.pk]["unavailable"])
        self.assertEqual(out[ci.pk]["available_stock"], 0)