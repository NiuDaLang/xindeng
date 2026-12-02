# accounts/tests/test_perk_min_spend_basis.py
"""
Commit 2 regression tests — Perk.min_spend_basis (P-9a, P-9b).

The constraint matrix:

    discount_type     min_spend_basis         allowed?
    ----------------  ----------------------  --------
    percentage        PARTICIPATING_LINES     yes
    percentage        CART_TOTAL              yes
    fixed_amount      PARTICIPATING_LINES     yes
    fixed_amount      CART_TOTAL              NO (P-9b)

Default for a fresh Perk is PARTICIPATING_LINES (P-9a).
The guards live in both Perk.clean() and Perk.save() so a write path
that bypasses full_clean() (fixtures, shell, data migrations) still
cannot create the forbidden combination.
"""
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.models import Perk
from core.policies import PERK_DEFAULT_MIN_SPEND_BASIS


def _base_kwargs(**overrides):
    """Minimal valid Perk kwargs. Overrides are merged on top."""
    kwargs = dict(
        code="TESTPERK",
        description="Test [lg] 測試",
        discount_type="percentage",
        discount_value=Decimal("20.00"),
        is_active=True,
        valid_from=timezone.now(),
        funding_source=Perk.FundingSource.PLATFORM,
        platform_funding_share_pct=Decimal("100.00"),
        enrolment_mode=Perk.EnrolmentMode.NONE,
    )
    kwargs.update(overrides)
    return kwargs


@pytest.mark.django_db
def test_default_min_spend_basis_is_participating():
    """A fresh Perk without min_spend_basis gets PARTICIPATING_LINES."""
    perk = Perk.objects.create(**_base_kwargs(code="DEFAULTCHECK"))
    assert perk.min_spend_basis == Perk.MinSpendBasis.PARTICIPATING_LINES
    assert perk.min_spend_basis == PERK_DEFAULT_MIN_SPEND_BASIS


@pytest.mark.django_db
def test_percentage_participating_is_valid():
    perk = Perk(**_base_kwargs(
        code="PCT_PART",
        discount_type="percentage",
        min_spend_basis=Perk.MinSpendBasis.PARTICIPATING_LINES,
    ))
    perk.full_clean()  # should not raise
    perk.save()        # should not raise


@pytest.mark.django_db
def test_percentage_cart_total_is_valid():
    """A percentage campaign marked 'on ALL' may gate on full cart total."""
    perk = Perk(**_base_kwargs(
        code="PCT_CART",
        discount_type="percentage",
        min_spend_basis=Perk.MinSpendBasis.CART_TOTAL,
    ))
    perk.full_clean()
    perk.save()


@pytest.mark.django_db
def test_fixed_amount_participating_is_valid():
    perk = Perk(**_base_kwargs(
        code="FIXED_PART",
        discount_type="fixed_amount",
        discount_value=Decimal("500.00"),
        min_spend_basis=Perk.MinSpendBasis.PARTICIPATING_LINES,
    ))
    perk.full_clean()
    perk.save()


@pytest.mark.django_db
def test_fixed_amount_cart_total_is_rejected_by_clean():
    """P-9b: CART_TOTAL is percentage-only."""
    perk = Perk(**_base_kwargs(
        code="FIXED_CART",
        discount_type="fixed_amount",
        discount_value=Decimal("500.00"),
        min_spend_basis=Perk.MinSpendBasis.CART_TOTAL,
    ))
    with pytest.raises(ValidationError) as exc_info:
        perk.full_clean()
    assert "min_spend_basis" in exc_info.value.message_dict


@pytest.mark.django_db
def test_fixed_amount_cart_total_is_rejected_by_save():
    """
    The save() guard catches write paths that bypass full_clean() —
    fixtures, shell writes, data migrations, and (in the admin)
    Model.save() if someone constructs the form to skip validation.
    """
    perk = Perk(**_base_kwargs(
        code="FIXED_CART_SAVE",
        discount_type="fixed_amount",
        discount_value=Decimal("500.00"),
        min_spend_basis=Perk.MinSpendBasis.CART_TOTAL,
    ))
    with pytest.raises(ValidationError) as exc_info:
        perk.save()
    assert "min_spend_basis" in exc_info.value.message_dict


@pytest.mark.django_db
def test_increment_usage_does_not_trip_min_spend_basis_guard():
    """
    Perk.increment_usage() calls perk.save(update_fields=['uses_count'])
    on a freshly-locked instance. The new save() guards must not reject
    that call on an otherwise-valid row — the min_spend_basis and
    discount_type on the row agree by definition if the row was ever
    valid, and the guard should be a no-op.
    """
    perk = Perk.objects.create(**_base_kwargs(
        code="INC_USAGE",
        discount_type="percentage",
        min_spend_basis=Perk.MinSpendBasis.CART_TOTAL,
        max_uses=5,
        uses_count=0,
    ))
    ok = perk.increment_usage()
    assert ok is True
    perk.refresh_from_db()
    assert perk.uses_count == 1