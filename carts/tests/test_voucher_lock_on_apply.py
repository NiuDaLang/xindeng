# carts/tests/test_voucher_lock_on_apply.py
"""
Commit 4b-final — Option A voucher lock at apply time.
apply_voucher must create CustomerVoucher.is_locked rows;
reset_voucher must release them; the balance badge must reflect
the effective (uncommitted) balance.
"""
from decimal import Decimal
import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from accounts.models import CustomerVoucher
from carts.models import Cart
from django.urls import reverse

User = get_user_model()


def _voucher(owner, amount="100.00"):
    from datetime import timedelta
    return CustomerVoucher.objects.create(
        value=Decimal(amount), balance=Decimal(amount),
        purchaser_email=owner.email,
        owner=owner, is_claimed=True, claimed_date=timezone.now(),
        expiry_date=timezone.now() + timedelta(days=365),
    )


@pytest.fixture
def user(db):
    return User.objects.create_user(
        username="voucher", password="pw", email="voucher@example.test",
        is_active=True, receive_newsletter=False,
    )


@pytest.mark.django_db
def test_apply_voucher_locks_rows(client, user):
    cart = Cart.objects.create(user=user, cart_id="v-cart-1")
    from carts.models import CartItem
    from category.models import Category
    from store.models import Product, ProductVariation
    cat = Category.objects.create(category_name="VTest", slug="vtest", product_format="physical")
    p = Product.objects.create(product_name="VProd", slug="vprod", category=cat, is_physical=True, status="Published")
    v = ProductVariation.objects.create(product=p, price=Decimal("500.00"), stock=10,
                                          platform_commission_pct=Decimal("5.00"), is_available=True)
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    v1 = _voucher(user, "60.00")
    v2 = _voucher(user, "60.00")

    client.force_login(user)
    session = client.session
    session["shipping_data"] = {"method": "DEFAULT", "region": "digital",
                                 "destination_id": "", "shipping_cost": "0.00",
                                 "shipping_cost_foreign": "0.00"}
    session.save()
    client.post(reverse("apply_voucher"), {"voucher_amount": "50.00"}, HTTP_HX_REQUEST="true")
    v1.refresh_from_db()
    v2.refresh_from_db()
    # 50 locked against first voucher (60 capacity)
    assert v1.is_locked is True
    assert v1.locked_by_session == session.session_key
    assert v2.is_locked is False


@pytest.mark.django_db
def test_reset_voucher_unlocks(client, user):
    cart = Cart.objects.create(user=user, cart_id="v-cart-2")
    from carts.models import CartItem
    from category.models import Category
    from store.models import Product, ProductVariation
    cat = Category.objects.create(category_name="VTest2", slug="vtest2", product_format="physical")
    p = Product.objects.create(product_name="VProd2", slug="vprod2", category=cat, is_physical=True, status="Published")
    v = ProductVariation.objects.create(product=p, price=Decimal("500.00"), stock=10,
                                          platform_commission_pct=Decimal("5.00"), is_available=True)
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    v1 = _voucher(user, "100.00")

    client.force_login(user)
    session = client.session
    session["shipping_data"] = {"method": "DEFAULT", "region": "digital",
                                 "destination_id": "", "shipping_cost": "0.00",
                                 "shipping_cost_foreign": "0.00"}
    session.save()
    client.post(reverse("apply_voucher"), {"voucher_amount": "50.00"}, HTTP_HX_REQUEST="true")
    v1.refresh_from_db()
    assert v1.is_locked is True

    client.post(reverse("reset_voucher"), HTTP_HX_REQUEST="true")
    v1.refresh_from_db()
    assert v1.is_locked is False
    assert v1.locked_by_session is None


@pytest.mark.django_db
def test_cart_back_navigation_clears_all_lock_fields(client, user):
    """
    Open issue 8 — CASE B (back-navigation self-heal) in carts/views.py
    must clear all five lock fields, not just the three legacy ones.

    Gotcha 133: assign before save(update_fields=...).
    Gotcha 136: clear locked_amount and last_touched_at too.

    Before the fix, the two new assertions (locked_amount, last_touched_at)
    fail: is_locked/locked_at/locked_by_session were cleared but
    locked_amount stayed at 50.00 — so get_cash_voucher_detailed_balance
    (which sums locked_amount) under-reported available balance after a
    browser back-navigation from checkout.
    """
    from carts.models import CartItem
    from category.models import Category
    from store.models import Product, ProductVariation

    cart = Cart.objects.create(user=user, cart_id="v-cart-bfcache")
    cat = Category.objects.create(
        category_name="BTest", slug="btest", product_format="physical",
    )
    p = Product.objects.create(
        product_name="BProd", slug="bprod", category=cat,
        is_physical=True, status="Published",
    )
    v = ProductVariation.objects.create(
        product=p, price=Decimal("500.00"), stock=10,
        platform_commission_pct=Decimal("5.00"), is_available=True,
    )
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    voucher = _voucher(user, "100.00")

    client.force_login(user)
    session = client.session
    session["shipping_data"] = {
        "method": "DEFAULT", "region": "digital",
        "destination_id": "", "shipping_cost": "0.00",
        "shipping_cost_foreign": "0.00",
    }
    session.save()
    client.post(reverse("apply_voucher"), {"voucher_amount": "50.00"},
                HTTP_HX_REQUEST="true")

    voucher.refresh_from_db()
    assert voucher.locked_amount == Decimal("50.00")
    assert voucher.last_touched_at is not None

    # Simulate browser back-navigation (HX-History-Restore-Request).
    client.get(reverse("cart"), HTTP_HX_HISTORY_RESTORE_REQUEST="true")

    voucher.refresh_from_db()
    assert voucher.is_locked is False
    assert voucher.locked_at is None
    assert voucher.locked_by_session is None
    assert voucher.locked_amount == Decimal("0.00"), (
        "CASE B must clear locked_amount. If only is_locked is cleared, "
        "get_cash_voucher_detailed_balance (which sums locked_amount) "
        "under-reports available balance — gotcha 136."
    )
    assert voucher.last_touched_at is None, (
        "CASE B must clear last_touched_at. If left stale, the admin "
        "lock_state column reads a stale timestamp — gotcha 136."
    )