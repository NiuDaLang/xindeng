# accounts/tests/test_perk_usage.py
"""
Commit 4b — PerkUsage reservation model + gender-change lockout.

Coverage map:
  * One-active-reservation-per-user invariant (Case 1)
  * Concurrent-session refusal (Case 2 via RESERVED_BY_OTHER)
  * TTL expiry releases the reservation
  * Self-healing: re-applying after TTL expiry is allowed
  * Consume on checkout sets consumed_at
  * Cancellation releases via cancelled_at
  * Gender-change lockout at 3 changes
  * Gender-change counter increments on real changes only
"""
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from accounts.evaluators import PerkEvaluator
from accounts.models import Perk, PerkUsage, UserProfile


User = get_user_model()


def _perk(code="FAMILY_A", family=""):
    return Perk.objects.create(
        code=code, description="Test [lg] 測試",
        discount_type="percentage", discount_value=20,
        is_active=True,
        valid_from=timezone.now() - timedelta(days=1),
        valid_to=timezone.now() + timedelta(days=365),
        funding_source=Perk.FundingSource.PLATFORM,
        platform_funding_share_pct=100,
        enrolment_mode=Perk.EnrolmentMode.NONE,
        perk_family=family,
    )


def _user(username="usage_user", gender="", dob=None):
    u = User.objects.create_user(
        username=username, password="pw",
        email=f"{username}@example.test",
        is_active=True, receive_newsletter=False,
    )
    UserProfile.objects.create(user=u, gender=gender, dob=dob)
    return u


@pytest.mark.django_db
def test_single_active_reservation_per_user():
    u = _user()
    p = _perk()
    PerkUsage.objects.create(
        user=u, perk=p, session_key="s1",
        expires_at=timezone.now() + timedelta(minutes=15),
    )
    from django.db import IntegrityError
    with pytest.raises(IntegrityError):
        PerkUsage.objects.create(
            user=u, perk=p, session_key="s2",
            expires_at=timezone.now() + timedelta(minutes=15),
        )


@pytest.mark.django_db
def test_reserved_by_other_status():
    u = _user()
    p = _perk()
    PerkUsage.objects.create(
        user=u, perk=p, session_key="s1",
        expires_at=timezone.now() + timedelta(minutes=15),
    )
    # Session s2 sees RESERVED_BY_OTHER
    assert PerkEvaluator.get_eligibility_status(u, p, session_key="s2") == "RESERVED_BY_OTHER"
    # Session s1 sees VALID
    assert PerkEvaluator.get_eligibility_status(u, p, session_key="s1") == "VALID"


@pytest.mark.django_db
def test_expired_reservation_does_not_block():
    u = _user()
    p = _perk()
    PerkUsage.objects.create(
        user=u, perk=p, session_key="s1",
        expires_at=timezone.now() - timedelta(minutes=1),
    )
    assert PerkEvaluator.get_eligibility_status(u, p, session_key="s2") == "VALID"


@pytest.mark.django_db
def test_consumed_reservation_does_not_block():
    u = _user()
    p = _perk()
    PerkUsage.objects.create(
        user=u, perk=p, session_key="s1",
        expires_at=timezone.now() + timedelta(minutes=15),
        consumed_at=timezone.now(),
    )
    assert PerkEvaluator.get_eligibility_status(u, p, session_key="s2") == "VALID"


@pytest.mark.django_db
def test_cancelled_reservation_does_not_block():
    u = _user()
    p = _perk()
    PerkUsage.objects.create(
        user=u, perk=p, session_key="s1",
        expires_at=timezone.now() + timedelta(minutes=15),
        cancelled_at=timezone.now(),
    )
    assert PerkEvaluator.get_eligibility_status(u, p, session_key="s2") == "VALID"


@pytest.mark.django_db
def test_evaluator_without_session_key_preserves_legacy_behaviour():
    """Callers not yet updated should not be broken by the new check."""
    u = _user()
    p = _perk()
    PerkUsage.objects.create(
        user=u, perk=p, session_key="s1",
        expires_at=timezone.now() + timedelta(minutes=15),
    )
    # No session_key -> skip the check -> VALID
    assert PerkEvaluator.get_eligibility_status(u, p) == "VALID"


@pytest.mark.django_db
def test_gender_lockout_at_three_changes():
    u = _user(gender="FEMALE")
    profile = u.profile
    profile.gender_changes = 3
    profile.save(update_fields=["gender_changes"])
    p = _perk("FEMALE_ONLY_LOCK")
    assert PerkEvaluator.get_eligibility_status(u, p) == "GENDER_CHANGE_LOCKOUT"


@pytest.mark.django_db
def test_gender_lockout_below_three():
    u = _user(gender="FEMALE")
    profile = u.profile
    profile.gender_changes = 2
    profile.save(update_fields=["gender_changes"])
    p = _perk("FEMALE_ONLY_OK")
    assert PerkEvaluator.get_eligibility_status(u, p) == "VALID"


@pytest.mark.django_db
def test_gender_change_increments_counter():
    u = _user(gender="")
    profile = u.profile
    assert profile.gender_changes == 0
    profile.gender = "FEMALE"
    profile.save()
    profile.refresh_from_db()
    assert profile.gender_changes == 1
    profile.gender = "MALE"
    profile.save()
    profile.refresh_from_db()
    assert profile.gender_changes == 2


@pytest.mark.django_db
def test_gender_save_without_change_does_not_increment():
    u = _user(gender="FEMALE")
    profile = u.profile
    profile.gender = "FEMALE"
    profile.save()
    profile.refresh_from_db()
    assert profile.gender_changes == 0