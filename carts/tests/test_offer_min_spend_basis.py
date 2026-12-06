# carts/tests/test_offer_min_spend_basis.py
"""
Commit 3 regression tests — P-9d Semantics A.

The invariant under test:
    discount_base = participating-lines subtotal, ALWAYS
    min_spend_gate = full cart subtotal IFF min_spend_basis=CART_TOTAL

So a CART_TOTAL campaign can be gated on "spend ¥2000" while still
discounting only the ¥100 eligible line — the platform funds what the
badge advertises, not what the badge incidentally sits next to.
"""
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from accounts.models import Perk
from carts.models import Cart, CartItem
from category.models import Category
from store.models import Product, ProductVariation


User = get_user_model()


def _perk(code, basis, min_spend="2000.00", dtype="percentage", value="20.00"):
    # Normalize legacy short names to the actual enum choice values.
    # Older tests pass "PARTICIPATING"; the model requires
    # "PARTICIPATING_LINES" (MinSpendBasis.PARTICIPATING_LINES).
    _basis_map = {
        "PARTICIPATING": Perk.MinSpendBasis.PARTICIPATING_LINES,
        "PARTICIPATING_LINES": Perk.MinSpendBasis.PARTICIPATING_LINES,
        "CART_TOTAL": Perk.MinSpendBasis.CART_TOTAL,
    }
    normalized_basis = _basis_map.get(basis, basis)

    return Perk.objects.create(
        code=code,
        description="Test [lg] 測試",
        discount_type=dtype,
        discount_value=Decimal(value),
        is_active=True,
        valid_from="2026-01-01T00:00:00Z",
        valid_to="2030-12-31T23:59:59Z",
        min_spending_requirement=Decimal(min_spend),
        funding_source=Perk.FundingSource.PLATFORM,
        platform_funding_share_pct=Decimal("100.00"),
        enrolment_mode=Perk.EnrolmentMode.NONE,
        min_spend_basis=normalized_basis,
    )


def _var(name, price, commission="5.00"):
    cat = Category.objects.create(
        category_name=f"Cat-{name}", slug=f"cat-{name.lower()}", product_format="physical",
    )
    p = Product.objects.create(
        product_name=name, slug=f"p-{name.lower()}", category=cat,
        is_physical=True, status="Published",
    )
    return ProductVariation.objects.create(
        product=p, price=Decimal(price), stock=10,
        platform_commission_pct=Decimal(commission), is_available=True,
    )


@pytest.fixture
def user(db):
    return User.objects.create_user(
        username="basis_user", password="pw",
        email="basis@example.test", is_active=True, receive_newsletter=False,
    )


def _mixed_cart(user):
    """¥100 participating (5% comm) + ¥1900 excluded (0% comm)."""
    part = _var("Eligible", "100.00", "5.00")
    excl = _var("Replica", "1900.00", "0.00")
    cart = Cart.objects.create(user=user, cart_id="mixed")
    CartItem.objects.create(cart=cart, product_variation=part, quantity=1, is_active=True)
    CartItem.objects.create(cart=cart, product_variation=excl, quantity=1, is_active=True)
    return cart, part, excl


def _attach_and_apply(client, code):
    s = client.session
    s["offer_applied"] = {"offer_code": code, "discount_amount": "0.00", "discount_amount_foreign": "0.00"}
    s.save()


@pytest.mark.django_db
def test_participating_lines_gate_fails_on_mixed_cart(client, user):
    _mixed_cart(user)
    _perk("PART_MIX", "PARTICIPATING")
    client.force_login(user)
    _attach_and_apply(client, "PART_MIX")
    r = client.post(reverse("apply_offer"), {"code": "PART_MIX"}, HTTP_HX_REQUEST="true")
    assert r.status_code == 200
    # min-spend gate uses ¥100 participating subtotal < ¥2000 → rejected
    trigger = r.headers.get("HX-Trigger", "")
    assert "Minimum Spend" in trigger or "\u672a\u9054" in trigger, (
        f"Expected min-spend rejection in HX-Trigger, got: {trigger!r}"
    )


@pytest.mark.django_db
def test_cart_total_gate_passes_on_mixed_cart_discount_is_participating_only(client, user):
    """
    The substantive fix. CART_TOTAL gate uses ¥2000 (passes); discount
    base is ¥100 participating, so 20% = ¥20, not ¥400.
    """
    _mixed_cart(user)
    _perk("CART_MIX", "CART_TOTAL")
    client.force_login(user)
    _attach_and_apply(client, "CART_MIX")
    r = client.post(reverse("apply_offer"), {"code": "CART_MIX"}, HTTP_HX_REQUEST="true")
    assert r.status_code == 200
    # Success payload contains the discount amount in an OOB span
    assert b"20.00" in r.content, (
        f"Expected ¥20.00 discount (20% of ¥100 participating), "
        f"got payload containing neither. If you see 400.00 in the "
        f"response, compute_perk_discount_base is not wired in."
    )
    assert b"400.00" not in r.content


@pytest.mark.django_db
def test_all_participating_cart_yields_full_discount(client, user):
    part = _var("Eligible2100", "2100.00", "5.00")
    cart = Cart.objects.create(user=user, cart_id="full")
    CartItem.objects.create(cart=cart, product_variation=part, quantity=1, is_active=True)
    _perk("FULL_PART", "PARTICIPATING")
    client.force_login(user)
    _attach_and_apply(client, "FULL_PART")
    r = client.post(reverse("apply_offer"), {"code": "FULL_PART"}, HTTP_HX_REQUEST="true")
    assert r.status_code == 200
    # 20% of ¥2100 = ¥420
    assert b"420.00" in r.content


@pytest.mark.django_db
def test_fixed_amount_capped_at_participating_subtotal(client, user):
    """¥500 fixed on ¥300 participating → capped at ¥300."""
    part = _var("Eligible300", "300.00", "5.00")
    excl = _var("Excluded1900", "1900.00", "0.00")
    cart = Cart.objects.create(user=user, cart_id="fixed")
    CartItem.objects.create(cart=cart, product_variation=part, quantity=1, is_active=True)
    CartItem.objects.create(cart=cart, product_variation=excl, quantity=1, is_active=True)
    _perk("FIXED300", "PARTICIPATING", min_spend="0.00", dtype="fixed_amount", value="500.00")
    client.force_login(user)
    _attach_and_apply(client, "FIXED300")
    r = client.post(reverse("apply_offer"), {"code": "FIXED300"}, HTTP_HX_REQUEST="true")
    assert r.status_code == 200
    assert b"300.00" in r.content
    assert b"500.00" not in r.content


@pytest.mark.django_db
def test_checkout_eligibility_uses_gate_figure(client, user):
    """evaluate_checkout_offer_eligibility must not reject a CART_TOTAL offer at checkout."""
    from orders.utils import evaluate_checkout_offer_eligibility
    _mixed_cart(user)
    _perk("CHECKOUT_CART", "CART_TOTAL")
    client.force_login(user)
    _attach_and_apply(client, "CHECKOUT_CART")
    # Build a request through the test client, then call the helper
    # against the resolved request object.
    request = client.get(reverse("cart")).wsgi_request
    request.session = client.session
    request.user = user
    from carts.models import Cart
    cart = Cart.objects.get(cart_id="mixed")
    ok, _title, _text = evaluate_checkout_offer_eligibility(request, cart)
    assert ok is True


@pytest.mark.django_db
def test_checkout_eligibility_rejects_participating_gate(client, user):
    from orders.utils import evaluate_checkout_offer_eligibility
    from django.test import RequestFactory
    _mixed_cart(user)
    _perk("CHECKOUT_PART", "PARTICIPATING")
    client.force_login(user)
    _attach_and_apply(client, "CHECKOUT_PART")

    # Defense-in-depth gate: with the offer still in session (no cart-page
    # reconciliation), checkout must refuse because the participating base
    # is below the min spend gate.
    request = RequestFactory().get("/carts/checkout/")
    request.session = client.session
    request.user = user

    cart = Cart.objects.get(cart_id="mixed")
    ok, title, _text = evaluate_checkout_offer_eligibility(request, cart)
    assert ok is False
    assert title and "Minimum" in title  # confirm it's the min-spend reason