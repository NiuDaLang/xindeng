# orders/tests/test_checkout_conflict_responses.py
"""
Backend response-shape tests for the three checkout-path defects named
in the handoff, plus one fourth found during the test-writing pass.

Contracts pinned here:

  1. capture_paypal_order rejects quantity > 1 for instant-digital
     lines. place_order already enforces this via a ValueError; the
     PayPal path does not. A forged POST or a stale cart can push a
     quantity-2 instant-digital line through to OrderProduct creation.
     The fix mirrors place_order's guard, landing in the existing
     `except ValueError as stock_err` handler, which returns 200 with
     status=STOCK_CONFLICT and the PayPal capture ID.

  2. capture_paypal_order handles ValidationError from
     mark_off_perk_at_checkout. The perk's max_uses can be consumed
     between apply_offer and capture; the raise currently lands in the
     outer `except Exception`, which returns 500. PayPal has already
     charged by that point. The fix returns 200 with status=
     OFFER_CONFLICT and the capture ID.

  3. complete_zero_due_voucher_order handles the same ValidationError.
     Same missing handler, but the view is @login_required and no
     external charge happens, so the response carries no transaction_id.

  4. (found during test authoring) complete_zero_due_voucher_order
     reports *insufficient voucher balance* as STOCK_CONFLICT. The
     except ValueError handler around the view catches the
     ValueError raised by execute_atomic_voucher_deduction when the
     user's voucher pool is short, and labels it as a stock conflict.
     The customer sees "an item ran out of stock" for a failure that
     has nothing to do with stock. Split into VOUCHER_BALANCE_CONFLICT.

Scope note on email dispatch
-----------------------------
Both views register transaction.on_commit callbacks for email
dispatch. Under pytest-django's outer atomic those silently drop.
That matches the 2026-10-15 E2E decision — the test's job is the DB
state and the response shape, not the notification pipeline.

Scope note on the quantity-guard fixture
-----------------------------------------
The instant-digital quantity tests deliberately plant a state that
ProductVariation.save() would reject: an instant-digital variation
with stock > 1. The exposure the handoff names — "a stale cart or a
forged POST" — is exactly a state the normal save() invariant would
never have produced. To exercise the per-item guard specifically (and
not the pre-loop stock race-condition check, which fires first on a
stock=1 variation), the fixture must plant that state directly.

The fixture uses ProductVariation.objects.filter(...).update(stock=...)
rather than .save(), because .save() would restore stock=1 for an
instant-digital variation and defeat the test's purpose. This is
deliberate, and the docstring in the fixture repeats the rationale so
a future reader doesn't "clean up" the .update() into a .save().

Located under core/tests/ to match pytest.ini's testpaths.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from unittest.mock import patch, MagicMock

from django.test import TestCase, Client, RequestFactory

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from django.db.models import Sum

from accounts.models import Account, CustomerVoucher
from carts.models import Cart


# ──────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────

@pytest.fixture
def capture_response_body():
    """
    The minimal JSON body the PayPal SDK returns from a successful
    capture_order call. Only the fields capture_paypal_order reads:

        purchase_units[0].payments.captures[0].id
            -> transaction_id (the *capture* ID, PayPal's traceable ID)
        purchase_units[0].payments.captures[0].status
            -> payment_status
        purchase_units[0].payments.captures[0].amount.value
        purchase_units[0].payments.captures[0].amount.currency_code
        id
            -> capture_res_data["id"] (the *order* ID, distinct from
               the capture ID above — see the Payment creation in
               capture_paypal_order for the split)
    """
    return {
        "id": "PAYPAL-ORDER-ID-0001",
        "payer": {"payer_id": "PAYER-ABC123"},
        "purchase_units": [
            {
                "payments": {
                    "captures": [
                        {
                            "id": "PAYPAL-CAPTURE-ID-0001",
                            "status": "COMPLETED",
                            "amount": {
                                "value": "10.00",
                                "currency_code": "HKD",
                            },
                        }
                    ]
                }
            }
        ],
    }


@pytest.fixture
def instant_digital_chain(db, django_user_model):
    """
    Buyer + digital product + one instant-fulfilment variation + a
    ProformaInvoice with a live (is_ordered=False) Cart holding one
    CartItem on that variation.

    `variation_stock` lets a caller plant stock values that
    ProductVariation.save() would not have produced. See the module
    docstring for the rationale.
    """
    from category.models import Category
    from store.models import Product, ProductVariation
    from carts.models import Cart, CartItem, ProformaInvoice

    _counter = {"n": 0}

    def _make(*, quantity: int = 1, variation_stock: int | None = None):
        _counter["n"] += 1
        n = _counter["n"]

        user = django_user_model.objects.create_user(
            username=f"capture_user_{n}",
            email=f"capture-{n}@example.com",
            receive_newsletter=False,
            password="x",
            is_active=True,
        )
        category = Category.objects.create(
            category_name=f"Capture Digital {n}",
            slug=f"capture-digital-{n}",
            product_format="e-product",
        )
        product = Product.objects.create(
            product_name=f"Capture Ebook {n}",
            category=category,
            is_digital=True,
            digital_fulfillment_type="INSTANT",
            is_physical=False,
            is_voucher=False,
            is_active=True,
            status="Published",
        )
        variation = ProductVariation.objects.create(
            product=product,
            price=Decimal("10.00"),
            stock=1,
            is_available=True,
        )
        if variation_stock is not None and variation_stock != 1:
            # Bypass save()'s instant-digital stock invariant. See the
            # module docstring: the exposure this fixture plants is
            # exactly a state save() would never produce.
            ProductVariation.objects.filter(pk=variation.pk).update(
                stock=variation_stock
            )
            variation.refresh_from_db()

        cart = Cart.objects.create(cart_id=f"capture-cart-{n}", user=user)
        CartItem.objects.create(
            cart=cart,
            user=user,
            product_variation=variation,
            quantity=quantity,
            is_active=True,
        )
        invoice = ProformaInvoice.objects.create(
            user=user,
            cart=cart,
            proforma_order_number=f"CAPTURE-INV-{n:04d}",
            email=user.email,
            currency_code="HKD",
            locked_exchange_rate=Decimal("1.0000"),
            cart_total=Decimal("10.00") * quantity,
            cart_total_foreign=Decimal("10.00") * quantity,
            total_due=Decimal("10.00") * quantity,
            total_due_foreign=Decimal("10.00") * quantity,
            is_ordered=False,
            display_mode="EPRODUCT_ONLY",
            country="XX",
            state_province_region="Digital",
        )
        return {
            "user": user,
            "product": product,
            "variation": variation,
            "cart": cart,
            "invoice": invoice,
        }

    return _make


@pytest.fixture
def make_voucher_pool(db):
    """
    Create CustomerVoucher rows for a user summing to >= the given
    amount, so execute_atomic_voucher_deduction has something to
    draw on. Without this, the voucher-deduction step in
    complete_zero_due_voucher_order raises ValueError before control
    ever reaches mark_off_perk_at_checkout, and the OFFER_CONFLICT
    test can't reach the code it's meant to exercise.
    """
    from accounts.models import CustomerVoucher

    def _make(user, amount: Decimal):
        CustomerVoucher.objects.create(
            owner=user,
            value=amount,
            balance=amount,
            purchaser_email=user.email,
            registered_email=user.email,
            is_claimed=True,
            is_used=False,
        )

    return _make


@pytest.fixture
def mock_capture(monkeypatch, capture_response_body):
    """
    Patch orders.paypal so that:
      - client.orders.capture_order(...) returns a 200 SDK-like wrapper
      - APIHelper.json_serialize(<wrapper>.body) round-trips the dict
    """
    import json
    from orders import paypal

    fake_controller = MagicMock()
    fake_controller.capture_order.return_value = MagicMock(
        status_code=200,
        body=capture_response_body,
    )
    fake_client = MagicMock()
    fake_client.orders = fake_controller

    monkeypatch.setattr(paypal, "client", fake_client)
    monkeypatch.setattr(
        paypal.APIHelper,
        "json_serialize",
        lambda obj: json.dumps(obj),
        raising=False,
    )
    return fake_controller


@pytest.fixture
def mock_create(monkeypatch):
    """
    Patch orders.paypal so create_paypal_order's call to
    client.orders.create_order returns a 201 with a minimal body.
    """
    import json
    from orders import paypal

    fake_controller = MagicMock()
    fake_controller.create_order.return_value = MagicMock(
        status_code=201,
        body={"id": "PAYPAL-ORDER-ID-0001"},
    )
    fake_client = MagicMock()
    fake_client.orders = fake_controller

    monkeypatch.setattr(paypal, "client", fake_client)
    monkeypatch.setattr(
        paypal.APIHelper,
        "json_serialize",
        lambda obj: json.dumps(obj),
        raising=False,
    )
    return fake_controller


@pytest.fixture
def mock_create_failure(monkeypatch):
    """Same as mock_create but create_order returns 400."""
    import json
    from orders import paypal

    fake_controller = MagicMock()
    fake_controller.create_order.return_value = MagicMock(
        status_code=400,
        body={"error": "rejected"},
    )
    fake_client = MagicMock()
    fake_client.orders = fake_controller

    monkeypatch.setattr(paypal, "client", fake_client)
    monkeypatch.setattr(
        paypal.APIHelper,
        "json_serialize",
        lambda obj: json.dumps(obj),
        raising=False,
    )
    return fake_controller

@pytest.fixture
def mock_paypal(monkeypatch, capture_response_body):
    """
    Patch orders.paypal's module-level `client` once, configuring both
    create_order (returns 201 + minimal body) and capture_order (returns
    200 + capture_response_body). Replaces the older separate
    mock_create / mock_capture fixtures, which both patched
    paypal.client and clobbered each other when a test requested both —
    the second fixture's unconfigured create_order returned a MagicMock
    status_code, tripping create_paypal_order's `in [200, 201]` check
    and producing a spurious 400.

    Existing tests that only need capture can keep using mock_capture
    (unchanged, below) as long as they don't also request mock_create.
    Tests that need both must use mock_paypal.
    """
    import json
    from orders import paypal

    fake_controller = MagicMock()
    fake_controller.create_order.return_value = MagicMock(
        status_code=201,
        body={"id": "PAYPAL-ORDER-ID-0001"},
    )
    fake_controller.capture_order.return_value = MagicMock(
        status_code=200,
        body=capture_response_body,
    )
    fake_client = MagicMock()
    fake_client.orders = fake_controller

    monkeypatch.setattr(paypal, "client", fake_client)
    monkeypatch.setattr(
        paypal.APIHelper,
        "json_serialize",
        lambda obj: json.dumps(obj),
        raising=False,
    )
    return fake_controller


# ──────────────────────────────────────────────────────────────────
# Bug #1 — quantity-1 guard on instant-digital lines
# ──────────────────────────────────────────────────────────────────

class TestCapturePaypalQuantityGuard:

    def test_quantity_two_instant_digital_returns_stock_conflict(
        self, client, instant_digital_chain, mock_capture,
    ):
        """
        A forged POST with quantity=2 on an instant-digital line must
        raise ValueError inside the per-item loop, which the existing
        `except ValueError as stock_err` handler catches and converts
        to a 200 STOCK_CONFLICT response.

        variation_stock=2 disables the pre-loop race-condition check
        (`variation.stock < item.quantity`), so the test exercises the
        per-item quantity guard specifically. See module docstring.
        """
        from orders.models import Order, OrderProduct

        chain = instant_digital_chain(quantity=2, variation_stock=2)
        invoice = chain["invoice"]

        client.force_login(chain["user"])
        url = reverse("capture_paypal_order")
        response = client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "STOCK_CONFLICT"
        assert payload["transaction_id"] == "PAYPAL-CAPTURE-ID-0001"
        assert payload["order_number"] == invoice.proforma_order_number

        # The line was not created. The atomic block rolled back.
        order = Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).first()
        if order is not None:
            assert not OrderProduct.objects.filter(order=order).exists()

    def test_quantity_two_does_not_reach_order_product_create(
        self, client, instant_digital_chain, mock_capture, monkeypatch,
    ):
        """
        The per-item quantity guard must fire before
        OrderProduct.objects.create. Asserted by spying on create and
        asserting it was not called — a clearer failure message than
        inferring it from the response shape.
        """
        from orders.models import OrderProduct

        chain = instant_digital_chain(quantity=2, variation_stock=2)
        invoice = chain["invoice"]

        called = {"create": False}
        real_create = OrderProduct.objects.create

        def spy_create(*args, **kwargs):
            called["create"] = True
            return real_create(*args, **kwargs)

        monkeypatch.setattr(OrderProduct.objects, "create", spy_create)

        client.force_login(chain["user"])
        url = reverse("capture_paypal_order")
        client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )

        assert called["create"] is False, (
            "OrderProduct.objects.create ran for a quantity=2 "
            "instant-digital line — the per-item quantity guard is "
            "missing before the create call in capture_paypal_order."
        )

    def test_quantity_one_still_creates_the_line(
        self, client, instant_digital_chain, mock_capture,
    ):
        """
        Regression guard: the fix must not break the quantity-1 path
        the E2E suite already covers via the bank-transfer route.
        """
        from orders.models import Order, OrderProduct

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        client.force_login(chain["user"])
        url = reverse("capture_paypal_order")
        response = client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "SUCCESS"

        order = Order.objects.get(order_number=invoice.proforma_order_number)
        assert OrderProduct.objects.filter(order=order, quantity=1).exists()


# ──────────────────────────────────────────────────────────────────
# Bug #2 — ValidationError handler in capture_paypal_order
# ──────────────────────────────────────────────────────────────────

class TestCapturePaypalValidationErrorHandler:

    def test_validation_error_from_mark_off_returns_offer_conflict(
        self, client, instant_digital_chain, mock_capture, monkeypatch,
    ):
        """
        ValidationError from mark_off_perk_at_checkout must produce a
        200 OFFER_CONFLICT carrying the capture ID, not a 500.
        """
        from orders import paypal
        from orders.models import Order

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        def boom(*args, **kwargs):
            raise ValidationError("Perk max_uses exhausted.")

        monkeypatch.setattr(paypal, "mark_off_perk_at_checkout", boom)

        session = client.session
        session["offer_applied"] = {"offer_code": "SOME-CODE"}
        session.save()

        client.force_login(chain["user"])
        url = reverse("capture_paypal_order")
        response = client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200, (
            "ValidationError from mark_off_perk_at_checkout should be "
            "caught and returned as 200 OFFER_CONFLICT, not 500."
        )
        payload = response.json()
        assert payload["status"] == "OFFER_CONFLICT"
        assert payload["transaction_id"] == "PAYPAL-CAPTURE-ID-0001"
        assert "title" in payload and "text" in payload

        # The Order row was not created — the atomic block rolled back.
        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()

    def test_validation_error_does_not_hit_generic_exception_handler(
        self, client, instant_digital_chain, mock_capture, monkeypatch, caplog,
    ):
        """
        The generic `except Exception as e: logger.exception(...)` must
        not fire. Asserted via the logger record text — the generic
        handler logs "💥 Capture Processing Exception".
        """
        from orders import paypal

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        def boom(*args, **kwargs):
            raise ValidationError("Perk max_uses exhausted.")

        monkeypatch.setattr(paypal, "mark_off_perk_at_checkout", boom)

        session = client.session
        session["offer_applied"] = {"offer_code": "SOME-CODE"}
        session.save()

        client.force_login(chain["user"])
        url = reverse("capture_paypal_order")

        with caplog.at_level(logging.ERROR, logger="orders.paypal"):
            client.post(
                f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
                f"&invoice={invoice.proforma_order_number}"
            )

        for record in caplog.records:
            assert "Capture Processing Exception" not in record.getMessage(), (
                "ValidationError leaked past the specific handler and "
                "hit the generic except Exception — the OFFER_CONFLICT "
                "handler is not wired up."
            )

    def test_mark_off_perk_at_checkout_called_exactly_once(
        self, client, instant_digital_chain, mock_capture, monkeypatch,
    ):
        """
        Guard-test pinning an invariant the code should already satisfy:
        capture_paypal_order must call mark_off_perk_at_checkout exactly
        once per capture.

        The failure mode this catches: a duplicate call to mark_off
        (e.g. from a bad edit that keeps both an old and a new block).
        On the first call the UserPerk is flipped is_used=True; on the
        second call PerkEvaluator.get_eligibility_status returns
        ALREADY_USED and mark_off raises ValidationError. The customer
        sees OFFER_CONFLICT for a valid, unused offer.

        This is the class of test the 2026-10-16 handoff's meta-note
        named as valuable: a bug that *would* be caught, rather than
        one that *was*. It passes on the current code (where the
        duplicate has been removed) and would have failed on the
        intermediate state.
        """
        from orders import paypal

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        call_log = []

        def spy_mark_off(user, code, session_key=None):
            call_log.append((user.id, code))
            # Do NOT call the real function — its side effects
            # (Perk counter increment, UserPerk flip) would need a
            # fixture more elaborate than this test warrants, and the
            # assertion is about call *count*, not outcome.

        monkeypatch.setattr(paypal, "mark_off_perk_at_checkout", spy_mark_off)

        session = client.session
        session["offer_applied"] = {"offer_code": "SOME-CODE"}
        session.save()

        client.force_login(chain["user"])
        url = reverse("capture_paypal_order")
        response = client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200
        assert response.json()["status"] == "SUCCESS", (
            "The capture should have succeeded with a valid offer "
            "present. A non-SUCCESS status here suggests the spy wasn't "
            "invoked correctly or the surrounding fixture is wrong."
        )
        assert len(call_log) == 1, (
            f"mark_off_perk_at_checkout was called {len(call_log)} times; "
            f"expected exactly 1. A duplicate call would flip the "
            f"UserPerk on the first invocation and then fail with "
            f"ALREADY_USED on the second, producing a spurious "
            f"OFFER_CONFLICT for a valid offer."
        )
        assert call_log[0][1] == "SOME-CODE"


# ──────────────────────────────────────────────────────────────────
# Bug #3 — ValidationError handler in complete_zero_due_voucher_order
# ──────────────────────────────────────────────────────────────────

class TestCompleteZeroDueVoucherValidationErrorHandler:

    def test_validation_error_returns_offer_conflict_without_transaction_id(
        self, client, instant_digital_chain, make_voucher_pool, monkeypatch,
    ):
        from orders import views as orders_views
        from orders.models import Order
        from carts.models import ProformaInvoice

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        ProformaInvoice.objects.filter(pk=invoice.pk).update(
            total_due=Decimal("0.00"),
            total_due_foreign=Decimal("0.00"),
            voucher_applied=Decimal("10.00"),
        )
        invoice.refresh_from_db()

        make_voucher_pool(chain["user"], Decimal("10.00"))

        # 🔒 Event-based lock model: execute_atomic_voucher_deduction
        # filters on locked_by_session=session_key. force_login rotates
        # the session key, so the lock must be applied AFTER the login
        # and with the rotated key. Do not call force_login again after
        # this point — it would rotate the key again.
        client.force_login(chain["user"])
        session_key = client.session.session_key or ""
        CustomerVoucher.objects.filter(owner=chain["user"]).update(
            is_locked=True,
            locked_by_session=session_key,
            locked_amount=Decimal("10.00"),
        )

        def boom(*args, **kwargs):
            raise ValidationError("Perk max_uses exhausted.")

        monkeypatch.setattr(orders_views, "mark_off_perk_at_checkout", boom)

        session = client.session
        session["offer_applied"] = {"offer_code": "SOME-CODE"}
        session.save()

        # ❌ NO second force_login here.

        url = reverse("complete_zero_due_voucher_order")
        response = client.post(
            f"{url}?invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "OFFER_CONFLICT"
        assert "title" in payload and "text" in payload
        assert "transaction_id" not in payload

        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()

# ──────────────────────────────────────────────────────────────────
# Bug #4 — insufficient voucher balance misreported as STOCK_CONFLICT
# ──────────────────────────────────────────────────────────────────

class TestZeroDueVoucherDriftAndBalanceConflicts:
    """
    Two distinct failure modes on the zero-due voucher path, both
    must NOT be reported as STOCK_CONFLICT:

      * VOUCHER_DRIFT_CONFLICT   — the session's figure no longer
                                    matches what this session actually
                                    holds in locks. Fires first, from
                                    assert_session_voucher_drift_free.
      * VOUCHER_BALANCE_CONFLICT — the session DOES hold the locks,
                                    but a row's balance dropped below
                                    locked_amount between lock and
                                    capture. Fires later, from
                                    execute_atomic_voucher_deduction.
    """

    def test_no_locks_held_is_reported_as_voucher_drift_conflict(
        self, client, instant_digital_chain,
    ):
        """
        Session and proforma both claim 10.00, but the user holds no
        CustomerVoucher locks. The drift guard fires before
        execute_atomic_voucher_deduction — the customer is told their
        cart was superseded, not that their wallet is short.
        """
        from carts.models import ProformaInvoice
        from orders.models import Order

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        ProformaInvoice.objects.filter(pk=invoice.pk).update(
            total_due=Decimal("0.00"),
            total_due_foreign=Decimal("0.00"),
            voucher_applied=Decimal("10.00"),
        )
        invoice.refresh_from_db()

        client.force_login(chain["user"])
        session = client.session
        session["applied_voucher"] = {"applied_voucher_amount": "10.00"}
        session.save()

        url = reverse("complete_zero_due_voucher_order")
        response = client.post(
            f"{url}?invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "VOUCHER_DRIFT_CONFLICT"
        assert "title" in payload and "text" in payload
        assert "transaction_id" not in payload

        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()

    def test_locked_row_balance_below_lock_is_reported_as_balance_conflict(
        self, client, instant_digital_chain,
    ):
        """
        Session holds a lock of 10.00, but the underlying row's balance
        is only 5.00 (e.g. another process reduced it between lock and
        capture). The drift guard passes — the row IS locked by this
        session — but execute_atomic_voucher_deduction raises
        VoucherBalanceError because the locked balance can't cover the
        requested amount.

        Asserts VOUCHER_BALANCE_CONFLICT, not STOCK_CONFLICT.
        """
        from carts.models import ProformaInvoice
        from orders.models import Order

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        ProformaInvoice.objects.filter(pk=invoice.pk).update(
            total_due=Decimal("0.00"),
            total_due_foreign=Decimal("0.00"),
            voucher_applied=Decimal("10.00"),
        )
        invoice.refresh_from_db()

        client.force_login(chain["user"])
        session_key = client.session.session_key or ""

        # Plant a lock of 10.00 on a row whose balance is only 5.00.
        # update() bypasses save()'s constraints, which is what we want
        # — a locked_amount > balance state is what triggers
        # VoucherBalanceError rather than the drift guard.
        CustomerVoucher.objects.create(
            owner=chain["user"],
            value=Decimal("5.00"),
            balance=Decimal("5.00"),
            purchaser_email=chain["user"].email,
            registered_email=chain["user"].email,
            is_claimed=True,
            is_used=False,
            is_locked=True,
            locked_by_session=session_key,
            locked_amount=Decimal("10.00"),
        )

        session = client.session
        session["applied_voucher"] = {"applied_voucher_amount": "10.00"}
        session.save()

        url = reverse("complete_zero_due_voucher_order")
        response = client.post(
            f"{url}?invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "VOUCHER_BALANCE_CONFLICT", (
            "A locked row whose balance dropped below locked_amount "
            "must surface as VOUCHER_BALANCE_CONFLICT, not "
            "STOCK_CONFLICT."
        )
        assert "title" in payload and "text" in payload

        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()


class TestCapturePaypalVoucherBalanceHandler:

    def test_voucher_balance_error_returns_voucher_balance_conflict(
        self, client, instant_digital_chain, mock_capture, monkeypatch,
    ):
        """
        A VoucherBalanceError raised from execute_atomic_voucher_deduction
        on the PayPal capture path must produce a 200
        VOUCHER_BALANCE_CONFLICT carrying the capture ID, not a 500.

        Post-Unit-3 note: the drift guard now runs BEFORE
        execute_atomic_voucher_deduction. For the test to reach the
        balance path, the proforma must agree with the session, and the
        session must hold CustomerVoucher locks. The original test left
        both mismatched (proforma=0.00, session=10.00, no locks), which
        now correctly raises VoucherDriftError before the monkeypatched
        deduction runs.
        """
        from orders import paypal
        from orders.models import Order
        from carts.models import ProformaInvoice

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        # Make the proforma agree with the session's 10.00 voucher figure.
        ProformaInvoice.objects.filter(pk=invoice.pk).update(
            voucher_applied=Decimal("10.00"),
            applied_voucher_amount_foreign=Decimal("10.00"),
        )
        invoice.refresh_from_db()

        def boom(*args, **kwargs):
            from orders.utils import VoucherBalanceError
            raise VoucherBalanceError("Insufficient voucher balance.")

        monkeypatch.setattr(
            paypal, "execute_atomic_voucher_deduction", boom
        )

        # force_login once, then read the session key, then lock the rows
        # with that key. Gotcha 121.
        client.force_login(chain["user"])
        session_key = client.session.session_key or ""

        CustomerVoucher.objects.create(
            owner=chain["user"],
            value=Decimal("10.00"),
            balance=Decimal("10.00"),
            purchaser_email=chain["user"].email,
            registered_email=chain["user"].email,
            is_claimed=True,
            is_used=False,
            is_locked=True,
            locked_by_session=session_key,
            locked_amount=Decimal("10.00"),
        )

        session = client.session
        session["applied_voucher"] = {"applied_voucher_amount": "10.00"}
        session.save()

        url = reverse("capture_paypal_order")
        response = client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )

        assert response.status_code == 200, (
            "VoucherBalanceError from execute_atomic_voucher_deduction "
            "should be caught and returned as 200 "
            "VOUCHER_BALANCE_CONFLICT, not 500."
        )
        payload = response.json()
        assert payload["status"] == "VOUCHER_BALANCE_CONFLICT"
        assert payload["transaction_id"] == "PAYPAL-CAPTURE-ID-0001"
        assert "title" in payload and "text" in payload

        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()


class TestPlaceOrderVoucherBalanceHandler:

    def test_voucher_balance_error_redirects_with_message(
        self, client, instant_digital_chain, monkeypatch,
    ):
        """
        place_order is the bank-transfer path — pre-charge, no money
        moved. A VoucherBalanceError here must land in a messages.error
        + redirect, not a 500.
        """
        from orders import views as orders_views

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]

        def boom(*args, **kwargs):
            from orders.utils import VoucherBalanceError
            raise VoucherBalanceError("Insufficient voucher balance.")

        monkeypatch.setattr(
            orders_views, "execute_atomic_voucher_deduction", boom
        )

        session = client.session
        session["applied_voucher"] = {"applied_voucher_amount": "10.00"}
        session.save()

        client.force_login(chain["user"])
        url = reverse("place_order", args=[invoice.proforma_order_number])
        response = client.post(url, {
            "payment_method": "BANK_TRANSFER",
        })

        # A redirect back to the referer (or cart) is the intended
        # response; a 500 is the bug.
        assert response.status_code in (301, 302), (
            "VoucherBalanceError on the bank-transfer path should "
            "produce a messages.error + redirect, not a 500."
        )


class VoucherLockTakeoverTests(TestCase):
    """
    Event-based voucher locks (2026-12-07 redesign).

    Locks are no longer TTL-based. A locked row is excluded from
    get_cash_voucher_balance forever until one of:
      * checkout pays and debits the balance (lock cleared by
        execute_atomic_voucher_deduction), or
      * the 72h hold expires and check_and_expire_hold restores the
        balance (lock explicitly cleared in that task), or
      * another session executes a takeover.

    Fixture note: _make_voucher seeds a live CartItem on the user's
    cart so apply_voucher's `limit = min(voucher_balance, grand_total)`
    is non-zero. Without a cart item, grand_total == 0 and every
    apply attempt short-circuits to the "Input Error" response before
    any lock acquisition runs — which reads as a lock-logic bug but
    is really a fixture gap.
    """

    _cart_item_counter = 0

    @classmethod
    def setUpTestData(cls):
        cls.user = Account.objects.create_user(
            username="lockuser", email="lock@example.com",
            receive_newsletter=False, password="x",
            is_active=True,
        )
        from accounts.models import UserProfile
        UserProfile.objects.get_or_create(user=cls.user)

    def _make_voucher(self, balance="1000.00"):
        """
        Create a CustomerVoucher AND seed a live cart item so
        apply_voucher's grand_total is non-zero. Returns the voucher.
        """
        from category.models import Category
        from store.models import Product, ProductVariation
        from carts.models import Cart, CartItem

        cart, _ = Cart.objects.get_or_create(user=self.user)
        if not cart.cartitem_set.filter(is_active=True).exists():
            type(self)._cart_item_counter += 1
            n = type(self)._cart_item_counter
            cat = Category.objects.create(
                category_name=f"LockTest Cat {n}",
                slug=f"locktest-cat-{n}",
                product_format="e-product",
            )
            prod = Product.objects.create(
                product_name=f"LockTest Prod {n}",
                category=cat,
                is_digital=True,
                digital_fulfillment_type="INSTANT",
                is_physical=False,
                is_voucher=False,
                is_active=True,
                status="Published",
            )
            variation = ProductVariation.objects.create(
                product=prod,
                price=Decimal("2000.00"),
                stock=10,
                is_available=True,
            )
            CartItem.objects.create(
                cart=cart,
                user=self.user,
                product_variation=variation,
                quantity=1,
                is_active=True,
            )

        return CustomerVoucher.objects.create(
            value=Decimal(balance), balance=Decimal(balance),
            purchaser_email=self.user.email, owner=self.user,
            is_claimed=True, claimed_date=timezone.now(),
            registered_email=self.user.email,
        )

    def _apply(self, client, amount):
        cart, _ = Cart.objects.get_or_create(user=self.user)
        client.force_login(self.user)
        return client.post(
            reverse("apply_voucher"),
            {"voucher_amount": str(amount)},
            HTTP_HX_REQUEST="true",
        )

    # ── 1. Conflict trigger ─────────────────────────────────────────
    def test_apply_voucher_detects_lock_conflict(self):
        self._make_voucher("1000.00")

        client_a = Client()
        resp_a = self._apply(client_a, 500)
        self.assertEqual(resp_a.status_code, 200)
        self.assertNotIn(
            "voucherLockConflict", resp_a.get("HX-Trigger") or "",
            f"Session A should have applied successfully. "
            f"trigger={resp_a.get('HX-Trigger')!r}",
        )
        # Sanity: A actually holds the lock
        self.assertEqual(
            CustomerVoucher.objects.filter(
                is_locked=True,
                locked_by_session=client_a.session.session_key,
            ).count(),
            1,
            "Session A did not acquire the expected lock — "
            "the fixture's grand_total is still zero.",
        )

        client_b = Client()
        resp_b = self._apply(client_b, 500)
        self.assertEqual(resp_b.status_code, 200)
        trigger = resp_b.get("HX-Trigger") or ""
        self.assertIn("voucherLockConflict", trigger)

        import json as _json
        payload = _json.loads(trigger)["voucherLockConflict"]
        # Under the locked_amount model, `locked` reports what the other
        # session actually committed, not the row's full balance. Session A
        # committed ¥500 out of a ¥1000 wallet, so the SWAL correctly says
        # "another cart holds ¥500" — not "¥1000". This is the fix for the
        # walkthrough bug where the SWAL reported ¥800 for a ¥50 commit.
        self.assertEqual(Decimal(payload["locked"]), Decimal("500.00"))
        self.assertEqual(Decimal(payload["requested"]), Decimal("500.00"))
        self.assertEqual(Decimal(payload["available"]), Decimal("500.00"))
        self.assertEqual(Decimal(payload["total_funds"]), Decimal("1000.00"))

    # ── 2. checkout() POST rejects a stolen lock ────────────────────
    def test_checkout_rejects_if_voucher_stolen(self):
        """
        Simulates a session whose CustomerVoucher lock was released by
        another session (abandoned-lock recovery, hold expiry, or a
        sibling session's reset). Under the new abandonment-recovery
        model there is no force_takeover endpoint — the lock
        disappears when another session silently recovers it. The
        checkout() POST guard must still refuse to place an order
        against a session that no longer holds the lock it claims.

        Setup: A applies, then the voucher rows are directly
        reassigned to a foreign session key (simulating recovery).
        A's session still shows "applied_voucher" but holds no rows.
        """
        from unittest.mock import patch
        from carts.views import checkout as checkout_view
        from carts.forms import ProformaInvoiceForm

        self._make_voucher("1000.00")

        client_a = Client()
        self._apply(client_a, 500)
        session_a_key = client_a.session.session_key

        # Simulate recovery: a different session now holds the locks.
        # This is what apply_voucher's abandonment branch does after
        # ABANDONED_LOCK_MINUTES — but we do it directly for the test
        # so the timing doesn't matter.
        CustomerVoucher.objects.filter(
            owner=self.user, locked_by_session=session_a_key,
        ).update(
            locked_by_session="foreign-session-key",
            last_touched_at=timezone.now(),
        )

        # A's session still has "applied_voucher" in it, but no longer
        # holds the underlying rows.
        session_a = client_a.session
        session_a.save()

        rf = RequestFactory()
        request = rf.post(reverse("checkout"), {}, HTTP_HX_REQUEST="true")
        request.user = self.user
        request.session = session_a
        request.COOKIES = {"user_currency": "HKD"}

        from django.contrib.messages.storage.fallback import FallbackStorage
        request._messages = FallbackStorage(request)

        cleaned = {
            "email": self.user.email,
            "recipient_first_name": "",
            "recipient_last_name": "",
            "recipient_mobile_area": "",
            "recipient_mobile_number": "",
            "address_line_1": "",
            "address_line_2": "",
            "city": "",
            "state_province_region": "",
            "country": "HK",
            "postal_code": "",
            "recipient_email": "",
            "gift_message": "",
            "delivery_note": "",
            "do_not_send_invoice": False,
            "destination_tax_id": "",
            "google_place_id": "",
            "latitude": None,
            "longitude": None,
            "is_verified_by_google": False,
            "save_to_address_book": False,
        }

        with patch.object(ProformaInvoiceForm, "is_valid", return_value=True), \
             patch.object(
                 ProformaInvoiceForm, "cleaned_data",
                 new_callable=lambda: cleaned,
                 create=True,
             ):
            response = checkout_view(request)

        # Either the GET-side refresh_applied_voucher_lock (which runs
        # before form validation) or the POST-side lock guard should
        # refuse. The refusal signature: HX-Redirect to cart, or an
        # HX-Trigger with "Voucher Lock Lost", or a 302.
        trigger = response.get("HX-Trigger") or ""
        hx_redirect = response.get("HX-Redirect") or ""
        is_302 = response.status_code in (301, 302)

        refused = (
            "Voucher Lock Lost" in trigger
            or hx_redirect == "/carts/cart/"
            or is_302
        )
        self.assertTrue(
            refused,
            f"Expected checkout() to refuse after lock recovery. "
            f"Got status={response.status_code}, "
            f"HX-Trigger={trigger!r}, HX-Redirect={hx_redirect!r}",
        )

        self.assertNotIn("applied_voucher", session_a)

    # ── 3. Hold-expiry unlock ───────────────────────────────────────
    def test_bank_hold_expiry_unlocks_vouchers(self):
        from orders.tasks import check_and_expire_hold
        from orders.models import Order, OrderVoucherUsage
        from carts.models import ProformaInvoice

        voucher = self._make_voucher("1000.00")
        voucher.balance = Decimal("400.00")
        voucher.is_locked = True
        voucher.locked_at = timezone.now()
        voucher.locked_by_session = "bank-hold-session"
        voucher.save()

        order = Order.objects.create(
            user=self.user, order_number="TST-HOLD-1",
            email=self.user.email,
            voucher_applied=Decimal("600.00"),
            total_due=Decimal("0.00"),
            is_ordered=False,
            order_status="Hold_Pending",
        )
        OrderVoucherUsage.objects.create(
            order=order, voucher=voucher, amount_deducted=Decimal("600.00"),
        )
        ProformaInvoice.objects.create(
            proforma_order_number="TST-HOLD-1", user=self.user,
            payment_method="BANK_TRANSFER", is_ordered=True,
            order_settled=False, voucher_applied=Decimal("600.00"),
        )

        check_and_expire_hold(order.id)

        voucher.refresh_from_db()
        self.assertEqual(voucher.balance, Decimal("1000.00"))
        self.assertFalse(voucher.is_locked)
        self.assertIsNone(voucher.locked_at)
        self.assertIsNone(voucher.locked_by_session)

# ──────────────────────────────────────────────────────────────────
# Backlog 65 unit 3 — voucher-drift refusal
# ──────────────────────────────────────────────────────────────────

class TestCapturePaypalVoucherDriftRefusal:
    """
    The session's applied_voucher_amount must agree with the
    proforma's voucher_applied AND this session must hold the
    CustomerVoucher locks that back it. Either disagreement means
    another cart superseded this one (or the proforma was rewritten)
    between checkout and capture, and the capture must refuse.

    Fixture note: force_login is called exactly once, then the session
    key is read, then CustomerVoucher rows are locked with that key.
    Gotcha 121 — a second force_login would cycle the key and
    invalidate the lock this test depends on.
    """

    def _setup(self, client, instant_digital_chain, make_voucher_pool,
               *, session_amount, proforma_amount,
               lock_owner="self"):
        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]
        from carts.models import ProformaInvoice

        ProformaInvoice.objects.filter(pk=invoice.pk).update(
            total_due=Decimal("0.00"),
            total_due_foreign=Decimal("0.00"),
            voucher_applied=proforma_amount,
            applied_voucher_amount_foreign=proforma_amount,
        )
        invoice.refresh_from_db()

        make_voucher_pool(chain["user"], Decimal("10.00"))

        client.force_login(chain["user"])
        session_key = client.session.session_key or ""

        lock_key = session_key if lock_owner == "self" else "other-session-key"
        CustomerVoucher.objects.filter(owner=chain["user"]).update(
            is_locked=True,
            locked_by_session=lock_key,
            locked_amount=Decimal("10.00"),
        )

        session = client.session
        session["applied_voucher"] = {
            "applied_voucher_amount": str(session_amount),
        }
        session.save()
        return chain, invoice

    def test_session_figure_drifts_from_proforma(
        self, client, instant_digital_chain, make_voucher_pool, mock_capture,
    ):
        chain, invoice = self._setup(
            client, instant_digital_chain, make_voucher_pool,
            session_amount=Decimal("10.00"),
            proforma_amount=Decimal("0.00"),
        )
        url = reverse("capture_paypal_order")
        response = client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "VOUCHER_DRIFT_CONFLICT"
        assert payload["transaction_id"] == "PAYPAL-CAPTURE-ID-0001"
        assert "title" in payload and "text" in payload

        from orders.models import Order, Payment
        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()
        assert not Payment.objects.filter(
            order_id="PAYPAL-ORDER-ID-0001"
        ).exists()
        # No debit happened.
        for v in CustomerVoucher.objects.filter(owner=chain["user"]):
            assert v.balance == Decimal("10.00")

    def test_session_locks_were_taken_over(
        self, client, instant_digital_chain, make_voucher_pool, mock_capture,
    ):
        chain, invoice = self._setup(
            client, instant_digital_chain, make_voucher_pool,
            session_amount=Decimal("10.00"),
            proforma_amount=Decimal("10.00"),
            lock_owner="other",
        )
        url = reverse("capture_paypal_order")
        response = client.post(
            f"{url}?paypal_order_id=PAYPAL-ORDER-ID-0001"
            f"&invoice={invoice.proforma_order_number}"
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "VOUCHER_DRIFT_CONFLICT"
        assert payload["transaction_id"] == "PAYPAL-CAPTURE-ID-0001"

        from orders.models import Order
        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()
        for v in CustomerVoucher.objects.filter(owner=chain["user"]):
            assert v.balance == Decimal("10.00")


class TestCompleteZeroDueVoucherDriftRefusal:
    """
    Same two drift scenarios on the zero-due path. No transaction_id
    is present in the response — no external charge happens here.
    """

    def _setup(self, client, instant_digital_chain, make_voucher_pool,
               *, session_amount, proforma_amount,
               lock_owner="self"):
        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]
        from carts.models import ProformaInvoice

        ProformaInvoice.objects.filter(pk=invoice.pk).update(
            total_due=Decimal("0.00"),
            total_due_foreign=Decimal("0.00"),
            voucher_applied=proforma_amount,
            applied_voucher_amount_foreign=proforma_amount,
        )
        invoice.refresh_from_db()

        make_voucher_pool(chain["user"], Decimal("10.00"))

        client.force_login(chain["user"])
        session_key = client.session.session_key or ""

        lock_key = session_key if lock_owner == "self" else "other-session-key"
        CustomerVoucher.objects.filter(owner=chain["user"]).update(
            is_locked=True,
            locked_by_session=lock_key,
            locked_amount=Decimal("10.00"),
        )

        session = client.session
        session["applied_voucher"] = {
            "applied_voucher_amount": str(session_amount),
        }
        session.save()
        return chain, invoice

    def test_session_figure_drifts_from_proforma(
        self, client, instant_digital_chain, make_voucher_pool,
    ):
        chain, invoice = self._setup(
            client, instant_digital_chain, make_voucher_pool,
            session_amount=Decimal("10.00"),
            proforma_amount=Decimal("0.00"),
        )
        url = reverse("complete_zero_due_voucher_order")
        response = client.post(f"{url}?invoice={invoice.proforma_order_number}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "VOUCHER_DRIFT_CONFLICT"
        assert "transaction_id" not in payload
        assert "title" in payload and "text" in payload

        from orders.models import Order
        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()
        for v in CustomerVoucher.objects.filter(owner=chain["user"]):
            assert v.balance == Decimal("10.00")

    def test_session_locks_were_taken_over(
        self, client, instant_digital_chain, make_voucher_pool,
    ):
        chain, invoice = self._setup(
            client, instant_digital_chain, make_voucher_pool,
            session_amount=Decimal("10.00"),
            proforma_amount=Decimal("10.00"),
            lock_owner="other",
        )
        url = reverse("complete_zero_due_voucher_order")
        response = client.post(f"{url}?invoice={invoice.proforma_order_number}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "VOUCHER_DRIFT_CONFLICT"

        from orders.models import Order
        assert not Order.objects.filter(
            order_number=invoice.proforma_order_number
        ).exists()
        for v in CustomerVoucher.objects.filter(owner=chain["user"]):
            assert v.balance == Decimal("10.00")


class TestCheckoutGuard2BalanceRead:
    """
    Regression test for the Guard 2 bug: get_cash_voucher_balance()
    subtracts the session's OWN lock, so the old
    `target_voucher_lock > get_cash_voucher_balance(request)` check
    fired on every voucher-applied checkout. Asserts that a checkout
    POST with the full wallet committed to this session's own lock
    does NOT bounce to cart via the "Insufficient Funds" message.
    """

    def test_checkout_post_does_not_bounce_when_session_holds_full_lock(
        self, client, instant_digital_chain, make_voucher_pool,
    ):
        from unittest.mock import patch
        from carts.views import checkout as checkout_view
        from carts.forms import ProformaInvoiceForm

        chain = instant_digital_chain(quantity=1)
        invoice = chain["invoice"]
        make_voucher_pool(chain["user"], Decimal("10.00"))

        client.force_login(chain["user"])
        session_key = client.session.session_key or ""
        CustomerVoucher.objects.filter(owner=chain["user"]).update(
            is_locked=True,
            locked_by_session=session_key,
            locked_amount=Decimal("10.00"),
        )

        # Put a 10.00 voucher on the session. Wallet has 10.00, session
        # holds 10.00 in its own lock. Under the old Guard 2,
        # get_cash_voucher_balance() returns 0 (10 - 10), and 10 > 0
        # bounces. Under the fix, it returns 10 (0 + 10), and 10 > 10
        # is false — no bounce.
        session = client.session
        session["applied_voucher"] = {"applied_voucher_amount": "10.00"}
        session.save()

        # Post the checkout form with just enough to pass the form
        # validator. We don't care about the resulting redirect target;
        # we care that it is NOT /carts/cart/ with the "Insufficient
        # Funds" message.
        response = client.post(
            reverse("checkout"),
            {
                "email": chain["user"].email,
                "recipient_first_name": "",
                "recipient_last_name": "",
                "recipient_mobile_area": "",
                "recipient_mobile_number": "",
                "address_line_1": "",
                "address_line_2": "",
                "city": "",
                "state_province_region": "",
                "country": "HK",
                "postal_code": "",
                "recipient_email": "",
                "gift_message": "",
                "delivery_note": "",
                "do_not_send_invoice": False,
                "destination_tax_id": "",
            },
            HTTP_HX_REQUEST="true",
        )
        # The bug's signature is an HTMX response whose HX-Trigger
        # contains "Insufficient Funds". The fix means that specific
        # trigger is absent.
        trigger = response.get("HX-Trigger") or ""
        assert "Insufficient Funds" not in trigger, (
            "checkout() POST bounced with 'Insufficient Funds' even "
            "though this session holds the full voucher amount in "
            "its own lock. This is the Guard 2 bug — "
            "get_cash_voucher_balance() subtracts this session's own "
            "lock, so target_voucher_lock > get_cash_voucher_balance() "
            "is always true when the session holds the full amount. "
            "The fix adds current_session_lock_total back in."
        )
        # And the session must not have been wiped by the bounce.
        assert "applied_voucher" in client.session


class TestAbandonedLockRecovery:
    """
    Locks are held by an active session and released only on payment
    (balance debited), on hold expiry (72h bank hold), or on
    abandonment (no HTTP activity by the lock holder for
    ABANDONED_LOCK_MINUTES, at which point another session can
    silently recover the lock).

    Fixture note: this class does NOT use instant_digital_chain
    because that fixture's cart item is ¥10, which makes
    apply_voucher's max_usable = min(wallet, grand_total) cap at ¥10.
    Any apply attempt above 10 hits the "Input Error" branch before
    the abandonment logic runs. We build a ¥2000 cart instead.
    """

    def _build_cart(self, user, price="2000.00", wallet="1000.00"):
        from accounts.models import UserProfile
        from carts.models import Cart, CartItem
        from category.models import Category
        from store.models import Product, ProductVariation

        UserProfile.objects.get_or_create(user=user)
        cart = Cart.objects.create(cart_id=f"abandon-cart-{user.pk}", user=user)

        cat = Category.objects.create(
            category_name=f"Abandon Cat {user.pk}",
            slug=f"abandon-cat-{user.pk}",
            product_format="e-product",
        )
        prod = Product.objects.create(
            product_name=f"Abandon Prod {user.pk}",
            category=cat,
            is_digital=True,
            digital_fulfillment_type="INSTANT",
            is_physical=False,
            is_voucher=False,
            is_active=True,
            status="Published",
        )
        variation = ProductVariation.objects.create(
            product=prod, price=Decimal(price),
            stock=10, is_available=True,
        )
        CartItem.objects.create(
            cart=cart, user=user, product_variation=variation,
            quantity=1, is_active=True,
        )
        CustomerVoucher.objects.create(
            owner=user, value=Decimal(wallet), balance=Decimal(wallet),
            purchaser_email=user.email, registered_email=user.email,
            is_claimed=True, claimed_date=timezone.now(), is_used=False,
        )
        return cart

    def _apply(self, client, user, amount):
        client.force_login(user)
        return client.post(
            reverse("apply_voucher"),
            {"voucher_amount": str(amount)},
            HTTP_HX_REQUEST="true",
        )

    def test_active_holder_blocks_challenger(self, db, django_user_model):
        """B is told to wait while A is active."""
        user = django_user_model.objects.create_user(
            username="abandon_user_a",
            email="abandon-a@example.com",
            receive_newsletter=False, password="x", is_active=True,
        )
        self._build_cart(user, price="2000.00", wallet="1000.00")

        client_a = Client()
        resp = self._apply(client_a, user, 500)
        assert "voucherLockConflict" not in (resp.get("HX-Trigger") or "")

        client_b = Client()
        resp = self._apply(client_b, user, 500)
        assert "voucherLockConflict" in (resp.get("HX-Trigger") or "")

    def test_abandoned_holder_releases_silently(self, db, django_user_model):
        """B can recover A's lock after A goes silent."""
        from core.policies import ABANDONED_LOCK_MINUTES
        from datetime import timedelta as _td

        user = django_user_model.objects.create_user(
            username="abandon_user_b",
            email="abandon-b@example.com",
            receive_newsletter=False, password="x", is_active=True,
        )
        self._build_cart(user, price="2000.00", wallet="1000.00")

        client_a = Client()
        self._apply(client_a, user, 500)
        session_a_key = client_a.session.session_key

        # Backdate A's last_touched_at past the abandonment threshold.
        CustomerVoucher.objects.filter(
            owner=user, locked_by_session=session_a_key,
        ).update(
            last_touched_at=(
                timezone.now()
                - _td(minutes=ABANDONED_LOCK_MINUTES)
                - _td(minutes=1)
            ),
        )

        client_b = Client()
        resp = self._apply(client_b, user, 500)
        # Silent recovery — no conflict SWAL.
        assert "voucherLockConflict" not in (resp.get("HX-Trigger") or "")

        session_b_key = client_b.session.session_key
        a_held = CustomerVoucher.objects.filter(
            owner=user, locked_by_session=session_a_key, locked_amount__gt=0,
        ).exists()
        b_held = CustomerVoucher.objects.filter(
            owner=user, locked_by_session=session_b_key, locked_amount__gt=0,
        ).exists()
        assert not a_held
        assert b_held
        

class TestCartFinalizedBounce:
    """
    Once a cart is finalized by one session (checked out), any other
    session landing on it is bounced to a fresh cart with a SWAL.
    """

    def test_checkout_bounces_finalized_cart(
        self, client, instant_digital_chain,
    ):
        from carts.models import Cart
        from django.utils import timezone

        chain = instant_digital_chain(quantity=1)
        user = chain["user"]
        invoice = chain["invoice"]

        # Simulate a checkout finalized by *another* session.
        Cart.objects.filter(pk=invoice.cart.pk).update(
            finalized_at=timezone.now(),
            finalized_by_session="some-other-session",
        )

        client.force_login(user)
        url = reverse("checkout")
        response = client.get(url)

        # Must redirect to cart, not render the checkout page.
        assert response.status_code in (301, 302)
        assert response.url == reverse("cart")