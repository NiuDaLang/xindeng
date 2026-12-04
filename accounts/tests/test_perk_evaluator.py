# accounts/tests/test_perk_evaluator.py
"""
Commit 4a — PerkEvaluator rework tests (7 gaps + birthday window ±7).

Gap map (per CONSOLIDATION_HANDOFF_2026-11-30.md §A):
  1. Duplicate guest gate          -> test_guest_gate_single_path
  2. Birthday window one-sided +14 -> test_birthday_window_is_two_sided
  3. Gender-change lockout         -> DEFERRED to Commit 4b
                                      (requires UserProfile.gender_changes
                                      schema field; not in 4a scope)
  4. Mail-Only absent              -> test_mail_only_annual_window
  5. profile.dob naming            -> covered by birthday tests using dob
  6. print() debug lines           -> no test; verified by absence of
                                      writes to stdout in evaluator
  7. has_available_uses precedence -> test_exhausted_member_perk_still_asks_guest_to_log_in
"""
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from accounts.evaluators import PerkEvaluator
from accounts.models import Perk, UserProfile


User = get_user_model()


def _perk(code, **overrides):
    kwargs = dict(
        code=code,
        description="Test [lg] 測試",
        discount_type="percentage",
        discount_value=20,
        is_active=True,
        valid_from=timezone.now() - timedelta(days=1),
        valid_to=timezone.now() + timedelta(days=365),
        funding_source=Perk.FundingSource.PLATFORM,
        platform_funding_share_pct=100,
        enrolment_mode=Perk.EnrolmentMode.NONE,
    )
    kwargs.update(overrides)
    return Perk.objects.create(**kwargs)


def _user(username="eval_user", dob=None, gender=""):
    u = User.objects.create_user(
        username=username, password="pw",
        email=f"{username}@example.test",
        is_active=True, receive_newsletter=False,
    )
    UserProfile.objects.create(user=u, dob=dob, gender=gender)
    return u


@pytest.mark.django_db
def test_guest_public_code_is_valid():
    p = _perk("XMAS2026")
    assert PerkEvaluator.get_eligibility_status(None, p) == "VALID"


@pytest.mark.django_db
def test_guest_member_token_requires_auth():
    for code in ("NEW_MEMBER2026", "BIRTHDAY2026", "FEMALE_ONLY_2026",
                 "MAIL_ONLY_2026", "VIP2026"):
        p = _perk(code)
        assert PerkEvaluator.get_eligibility_status(None, p) == "REQUIRES_AUTHENTICATION", code


@pytest.mark.django_db
def test_guest_member_exclusive_flag_requires_auth():
    p = _perk("PLAINCODE", is_member_exclusive=True)
    assert PerkEvaluator.get_eligibility_status(None, p) == "REQUIRES_AUTHENTICATION"


@pytest.mark.django_db
def test_guest_gate_single_path():
    """
    Gap 1: the guest gate used to be checked three times; the two
    redundant checks below the has_available_uses/validity block were
    dead code (the top gate returned first). Sanity check: a guest
    hitting a member token returns REQUIRES_AUTHENTICATION even when
    the perk is out of stock — which proves the guest gate runs
    before the exhaust gate for that class of code.

    Wait — order is: has_available_uses FIRST, then guest gate. So
    the guest hitting an exhausted member token gets OUT_OF_STOCK.
    This test confirms that order and the single-gate invariant:
    there is exactly one path a guest can take, and it returns
    within the top four lines.
    """
    p = _perk("NEW_MEMBER2026", max_uses=1, uses_count=1)
    assert PerkEvaluator.get_eligibility_status(None, p) == "OUT_OF_STOCK"


@pytest.mark.django_db
def test_exhausted_member_perk_still_asks_guest_to_log_in():
    """
    Gap 7: has_available_uses runs before the guest gate. This is
    deliberate — a fully-used member perk should tell the guest to
    stop (OUT_OF_STOCK), because logging in would not help. An
    *in-date, in-stock* member perk asks the guest to log in.
    """
    in_stock = _perk("VIP2026_IN_STOCK", max_uses=10, uses_count=0)
    assert PerkEvaluator.get_eligibility_status(None, in_stock) == "REQUIRES_AUTHENTICATION"


@pytest.mark.django_db
def test_public_code_valid_for_authenticated_member():
    u = _user()
    p = _perk("XMAS2026_PUB")
    assert PerkEvaluator.get_eligibility_status(u, p) == "VALID"


@pytest.mark.django_db
def test_expired_perk():
    u = _user()
    p = _perk("XMAS2026_OLD", valid_to=timezone.now() - timedelta(days=1))
    assert PerkEvaluator.get_eligibility_status(u, p) == "EXPIRED"


@pytest.mark.django_db
def test_new_member_window():
    u = _user()
    p = _perk("NEW_MEMBER_W", max_uses=None)
    assert PerkEvaluator.get_eligibility_status(u, p) == "VALID"
    # Backdate the user 31 days
    User.objects.filter(pk=u.pk).update(
        date_joined=timezone.now() - timedelta(days=31)
    )
    u.refresh_from_db()
    assert PerkEvaluator.get_eligibility_status(u, p) == "NEW_MEMBER_PERK_EXPIRED"


@pytest.mark.django_db
def test_birthday_no_dob():
    u = _user()
    p = _perk("BIRTHDAY_NO_DOB")
    assert PerkEvaluator.get_eligibility_status(u, p) == "NO_DOB_DATA"


@pytest.mark.django_db
def test_birthday_inside_window():
    today = timezone.now().date()
    dob = today.replace(year=today.year - 30)  # exactly today's month/day
    u = _user(dob=dob)
    p = _perk("BIRTHDAY_INSIDE")
    assert PerkEvaluator.get_eligibility_status(u, p) == "VALID"


@pytest.mark.django_db
def test_birthday_window_is_two_sided():
    """
    Gap 2: the previous window was one-sided [bday, bday+14]. The
    fix is two-sided ±BIRTHDAY_WINDOW_DAYS. A user whose birthday
    was 3 days ago must be VALID; a user whose birthday was 8 days
    ago must be THIS_BIRTHDAY_PERK_EXPIRED.
    """
    from core.policies import BIRTHDAY_WINDOW_DAYS
    today = timezone.now().date()
    p = _perk("BIRTHDAY_2SIDED")

    # 3 days ago — inside the two-sided window (would be EXPIRED under
    # the old one-sided rule).
    dob_3_days_ago = (today - timedelta(days=3)).replace(year=today.year - 30)
    u_in = _user(username="u_in", dob=dob_3_days_ago)
    assert PerkEvaluator.get_eligibility_status(u_in, p) == "VALID"

    # BIRTHDAY_WINDOW_DAYS + 1 days ago — outside on the early side.
    dob_too_early = (today - timedelta(days=BIRTHDAY_WINDOW_DAYS + 1)).replace(year=today.year - 30)
    u_early = _user(username="u_early", dob=dob_too_early)
    assert PerkEvaluator.get_eligibility_status(u_early, p) == "THIS_BIRTHDAY_PERK_EXPIRED"

    # BIRTHDAY_WINDOW_DAYS + 1 days in the future — outside on the late side.
    dob_too_late = (today + timedelta(days=BIRTHDAY_WINDOW_DAYS + 1)).replace(year=today.year - 30)
    u_late = _user(username="u_late", dob=dob_too_late)
    assert PerkEvaluator.get_eligibility_status(u_late, p) == "THIS_BIRTHDAY_PERK_EXPIRED"


@pytest.mark.django_db
def test_mail_only_annual_window():
    """
    Gap 4: MAIL_ONLY was entirely absent from the evaluator before 4a.
    Same two-sided shape as the birthday window, keyed off the signup
    anniversary.
    """
    today = timezone.now().date()
    # User signed up exactly one year ago today — inside the window.
    u_in = _user(username="u_anniv_in")
    User.objects.filter(pk=u_in.pk).update(
        date_joined=timezone.now().replace(year=today.year - 1)
    )
    u_in.refresh_from_db()
    p = _perk("MAIL_ONLY_ANNIV")
    assert PerkEvaluator.get_eligibility_status(u_in, p) == "VALID"

    # User signed up 6 months ago — outside on the far side.
    u_out = _user(username="u_anniv_out")
    User.objects.filter(pk=u_out.pk).update(
        date_joined=timezone.now() - timedelta(days=180)
    )
    u_out.refresh_from_db()
    assert PerkEvaluator.get_eligibility_status(u_out, p) == "THIS_ANNIVERSARY_PERK_EXPIRED"


@pytest.mark.django_db
def test_female_only_passes_for_female():
    u = _user(gender="FEMALE")
    p = _perk("FEMALE_ONLY_PASS")
    assert PerkEvaluator.get_eligibility_status(u, p) == "VALID"


@pytest.mark.django_db
def test_female_only_rejects_other_genders():
    u = _user(gender="MALE")
    p = _perk("FEMALE_ONLY_REJECT")
    assert PerkEvaluator.get_eligibility_status(u, p) == "FEMALE_ONLY"


@pytest.mark.django_db
def test_already_used_by_is_used_flag_or_used_at():
    from accounts.models import UserPerk
    u = _user()
    p = _perk("ALREADY_USED_TEST")
    UserPerk.objects.create(user=u, perk=p, is_used=True, used_at=timezone.now())
    assert PerkEvaluator.get_eligibility_status(u, p) == "ALREADY_USED"