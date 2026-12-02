# carts/tests/test_cart_badges.py
"""
Commit 1b regression tests — cart-line participation badge.

Covers:
  * no badge when no offer in session
  * positive badge (✓ CODE) on a participating line
  * negative badge + zero-commission reason
  * negative badge + on-artisan-sale reason
  * negative badge + not-enrolled reason
  * badge survives an HTMX quantity update (gotcha-116 guard)
  * badge absent after offer explicitly cleared

Not covered here (deliberate):
  * the campaign-modal label change (Commit 1a) — covered by existing
    creators/tests/test_campaign_enrolment_views.py renders
  * the semantics-A financial fix (Commit 3) — different concern

If a test here fails after a future refactor of
line_participates_in_platform_perk, read
_participation_exclusion_reason_en in carts/utils.py first: the two
functions must agree on gate order.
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


def _make_perk(code="BETA_SALE2026", enrolment_mode="NONE"):
    return Perk.objects.create(
        code=code,
        description="Test campaign [lg] 測試活動",
        discount_type="percentage",
        discount_value=Decimal("20.00"),
        is_active=True,
        valid_from="2026-01-01T00:00:00Z",
        valid_to="2030-12-31T23:59:59Z",
        min_spending_requirement=Decimal("0.00"),
        funding_source=Perk.FundingSource.PLATFORM,
        platform_funding_share_pct=Decimal("100.00"),
        enrolment_mode=enrolment_mode,
    )


def _make_variation(name, price, commission_pct, stock=10):
    cat = Category.objects.create(
        category_name=f"TestCat-{name}",
        slug=f"testcat-{name.lower().replace(' ', '-')}",
        product_format="physical",
    )
    product = Product.objects.create(
        product_name=name,
        slug=f"{name.lower().replace(' ', '-')}",
        category=cat,
        is_physical=True,
        status="Published",
    )
    return ProductVariation.objects.create(
        product=product,
        price=Decimal(price),
        stock=stock,
        platform_commission_pct=Decimal(commission_pct),
        is_available=True,
    )


@pytest.fixture
def user(db):
    return User.objects.create_user(
        username="badge_user",
        password="pw",
        email="badge_user@example.test",
        is_active=True,
        receive_newsletter=False,
    )


def _attach_offer(client, code):
    session = client.session
    session["offer_applied"] = {
        "offer_code": code,
        "discount_amount": "0.00",
        "discount_amount_foreign": "0.00",
    }
    session.save()


@pytest.mark.django_db
def test_no_badge_when_no_offer_in_session(client, user):
    v = _make_variation("Plain Painting", "580.00", "5.00")
    cart = Cart.objects.create(user=user, cart_id="no-offer-cart")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)

    client.force_login(user)
    response = client.get(reverse("cart"))
    assert response.status_code == 200
    assert b"Not eligible for" not in response.content
    assert b"Auto-applies" not in response.content


@pytest.mark.django_db
def test_positive_badge_on_participating_line(client, user):
    v = _make_variation("Eligible Painting", "580.00", "5.00")
    cart = Cart.objects.create(user=user, cart_id="positive-cart")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    perk = _make_perk()

    client.force_login(user)
    _attach_offer(client, perk.code)
    response = client.get(reverse("cart"))
    assert response.status_code == 200
    # UTF-8 bytes of the check glyph (U+2713)
    assert b"\xe2\x9c\x93 BETA_SALE2026" in response.content


@pytest.mark.django_db
def test_negative_badge_zero_commission(client, user):
    eligible = _make_variation("Eligible Painting", "580.00", "5.00")
    zero = _make_variation("Zero Comm Replica", "328.00", "0.00")
    cart = Cart.objects.create(user=user, cart_id="zero-cart")
    CartItem.objects.create(cart=cart, product_variation=eligible, quantity=1, is_active=True)
    CartItem.objects.create(cart=cart, product_variation=zero, quantity=1, is_active=True)
    perk = _make_perk()

    client.force_login(user)
    _attach_offer(client, perk.code)
    response = client.get(reverse("cart"))
    assert response.status_code == 200
    assert b"Not eligible for BETA_SALE2026" in response.content
    assert b"Zero commission" in response.content


@pytest.mark.django_db
def test_negative_badge_on_artisan_sale(client, user):
    on_sale = _make_variation("Sale Item", "100.00", "5.00")
    on_sale.original_price = Decimal("150.00")
    on_sale.save(update_fields=["original_price"])
    cart = Cart.objects.create(user=user, cart_id="sale-cart")
    CartItem.objects.create(cart=cart, product_variation=on_sale, quantity=1, is_active=True)
    perk = _make_perk()

    client.force_login(user)
    _attach_offer(client, perk.code)
    response = client.get(reverse("cart"))
    assert response.status_code == 200
    assert b"On artisan sale" in response.content


@pytest.mark.django_db
def test_negative_badge_not_enrolled(client, user):
    v = _make_variation("OptIn Painting", "580.00", "5.00")
    cart = Cart.objects.create(user=user, cart_id="optin-cart")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    perk = _make_perk(enrolment_mode="OPT_IN_BY_ARTISAN")

    client.force_login(user)
    _attach_offer(client, perk.code)
    response = client.get(reverse("cart"))
    assert response.status_code == 200
    assert b"Not enrolled in this campaign" in response.content


@pytest.mark.django_db
def test_quantity_update_does_not_corrupt_badge(client, user):
    """
    Gotcha-116 regression guard for the quantity-update path.

    update_cart_item_qty does NOT re-render cart_item_row.html — it
    OOB-swaps three specific span IDs (#subtotal_*, #plus_btn_*,
    #stock_alert_message_*) inside the existing row. The badge span
    has no id and is not among the OOB targets, so the correct
    invariant is: the OOB payload must not touch the badge.

    This test guards against a future change where someone adds the
    badge's row container to the OOB payload (which would silently
    wipe the badge, since cart_line_participation is not in this
    view's context). If someone does add such a target, this test
    fails and forces them to either (a) not do that, or (b) plumb
    cart_line_participation into update_cart_item_qty's context too
    and update this test.
    """
    participating = _make_variation("Eligible Painting", "580.00", "5.00")
    excluded = _make_variation("Zero Comm Replica", "328.00", "0.00")
    cart = Cart.objects.create(user=user, cart_id="qty-cart")
    p_item = CartItem.objects.create(cart=cart, product_variation=participating, quantity=1, is_active=True)
    CartItem.objects.create(cart=cart, product_variation=excluded, quantity=1, is_active=True)
    perk = _make_perk()

    client.force_login(user)
    _attach_offer(client, perk.code)

    # Sanity: initial GET renders the badge.
    initial = client.get(reverse("cart"))
    assert initial.status_code == 200
    assert b"\xe2\x9c\x93 BETA_SALE2026" in initial.content

    # Quantity update: verify the OOB payload targets only known spans
    # and never the badge-bearing container (the row's pricing flex).
    # The row markup uses no id on the pricing block that holds the
    # badge, so an OOB target of the form id="cart_item_..." (the outer
    # row id) would blow the badge away. Assert it is not present.
    response = client.post(
        reverse("update_cart_item_qty", args=[p_item.pk]),
        {"quantity": 2},
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200
    payload = response.content
    assert f'id="cart_item_{p_item.pk}"'.encode() not in payload, (
        "update_cart_item_qty must not OOB-replace the entire cart row; "
        "doing so would silently wipe the campaign badge. Add "
        "cart_line_participation to this view's context if you must swap the row."
    )

    # And the badge must still be visible on a fresh GET after the update,
    # which proves the offer wasn't lost by the mutation.
    after = client.get(reverse("cart"))
    assert after.status_code == 200
    assert b"\xe2\x9c\x93 BETA_SALE2026" in after.content
    assert b"Not eligible for BETA_SALE2026" in after.content


@pytest.mark.django_db
def test_offer_survives_cart_reload(client, user):
    """
    Directly exercises the Fix 3-A change: the cart view's fresh-landing
    block preserves a previously-applied offer across a reload. This is
    what surfaced the latent coupon-loss bug — before Fix 3-A the badge
    would vanish on every fresh GET.
    """
    v = _make_variation("Eligible Painting", "580.00", "5.00")
    cart = Cart.objects.create(user=user, cart_id="reload-cart")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    perk = _make_perk()

    client.force_login(user)
    _attach_offer(client, perk.code)

    # First GET: offer survives and badge renders.
    r1 = client.get(reverse("cart"))
    assert r1.status_code == 200
    assert b"\xe2\x9c\x93 BETA_SALE2026" in r1.content

    # Simulate the user navigating away and back (a fresh landing with no
    # HX-History-Restore-Request header — exactly what a bookmark or URL
    # reload produces).
    r2 = client.get(reverse("cart"))
    assert r2.status_code == 200
    assert b"\xe2\x9c\x93 BETA_SALE2026" in r2.content, (
        "The applied offer must survive a cart-page reload. If this fails, "
        "the fresh-landing block in carts/views.py::cart is clobbering "
        "offer_applied again — see Fix 3-A."
    )

    # And the session still has it (belt and braces).
    assert client.session.get("offer_applied", {}).get("offer_code") == "BETA_SALE2026"
    

@pytest.mark.django_db
def test_badge_absent_after_offer_cleared(client, user):
    v = _make_variation("Eligible Painting", "580.00", "5.00")
    cart = Cart.objects.create(user=user, cart_id="cleared-cart")
    CartItem.objects.create(cart=cart, product_variation=v, quantity=1, is_active=True)
    _make_perk()

    client.force_login(user)
    session = client.session
    session["offer_applied"] = {"offer_code": "", "discount_amount": "0.00", "discount_amount_foreign": "0.00"}
    session.save()
    response = client.get(reverse("cart"))
    assert response.status_code == 200
    assert b"BETA_SALE2026" not in response.content