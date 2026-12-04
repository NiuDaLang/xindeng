# carts/tests/test_offer_cart_drift.py
"""
Commit 4b-final — Scenario 8 defense-in-depth.
The offer's discount amount in session must match the current cart's
participating-lines subtotal × discount rate. Any drift > ¥0.01 is
refused at checkout GET and place_order POST.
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


def _perk(code="DRIFT_TEST", value="20.00"):
    from django.utils import timezone
    from datetime import timedelta
    return Perk.objects.create(
        code=code, description="Test [lg] 測試",
        discount_type="percentage", discount_value=Decimal(value),
        is_active=True,
        valid_from=timezone.now() - timedelta(days=1),
        valid_to=timezone.now() + timedelta(days=365),
        funding_source=Perk.FundingSource.PLATFORM,
        platform_funding_share_pct=Decimal("100.00"),
        enrolment_mode=Perk.EnrolmentMode.NONE,
    )


def _var(name, price, commission="5.00"):
    cat = Category.objects.create(
        category_name=f"DCat-{name}", slug=f"dcat-{name.lower()}",
        product_format="physical",
    )
    p = Product.objects.create(
        product_name=name, slug=f"dp-{name.lower()}", category=cat,
        is_physical=True, status="Published",
    )
    return ProductVariation.objects.create(
        product=p, price=Decimal(price), stock=10,
        platform_commission_pct=Decimal(commission), is_available=True,
    )


@pytest.fixture
def user(db):
    return User.objects.create_user(
        username="drift", password="pw", email="drift@example.test",
        is_active=True, receive_newsletter=False,
    )


@pytest.mark.django_db
def test_checkout_refuses_stale_discount(client, user):
    v = _var("DriftA", "580.00")
    cart = Cart.objects.create(user=user, cart_id="drift-cart-1")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    _perk()
    client.force_login(user)
    session = client.session
    # Simulate a stale discount (was 20% of ¥580 = ¥116; pretend the cart
    # once had more items and the session still carries the old value).
    session["offer_applied"] = {
        "offer_code": "DRIFT_TEST", "discount_amount": "200.00",
        "discount_amount_foreign": "0.00",
    }
    session["shipping_data"] = {"method": "DEFAULT", "region": "digital",
                                 "destination_id": "", "shipping_cost": "0.00",
                                 "shipping_cost_foreign": "0.00"}
    session.save()
    response = client.get(reverse("checkout"))
    # Refused via redirect to cart
    assert response.status_code == 302
    assert response.url == reverse("cart")


@pytest.mark.django_db
def test_checkout_allows_matching_discount(client, user):
    v = _var("DriftB", "580.00")
    cart = Cart.objects.create(user=user, cart_id="drift-cart-2")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    _perk()
    client.force_login(user)
    session = client.session
    # Correct discount: 20% of ¥580 = ¥116
    session["offer_applied"] = {
        "offer_code": "DRIFT_TEST", "discount_amount": "116.00",
        "discount_amount_foreign": "0.00",
    }
    session["shipping_data"] = {"method": "DEFAULT", "region": "digital",
                                 "destination_id": "", "shipping_cost": "0.00",
                                 "shipping_cost_foreign": "0.00"}
    session.save()
    response = client.get(reverse("checkout"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_checkout_clears_session_on_refusal(client, user):
    v = _var("DriftC", "580.00")
    cart = Cart.objects.create(user=user, cart_id="drift-cart-3")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    _perk()
    client.force_login(user)
    session = client.session
    session["offer_applied"] = {
        "offer_code": "DRIFT_TEST", "discount_amount": "200.00",
        "discount_amount_foreign": "0.00",
    }
    session["shipping_data"] = {"method": "DEFAULT", "region": "digital",
                                 "destination_id": "", "shipping_cost": "0.00",
                                 "shipping_cost_foreign": "0.00"}
    session.save()
    client.get(reverse("checkout"))
    session2 = client.session
    assert not session2.get("offer_applied", {}).get("offer_code")