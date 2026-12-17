# orders/tests/test_voucher_deduction_lock_clear.py

from decimal import Decimal
from django.test import TestCase, RequestFactory
from django.utils import timezone
from django.contrib.sessions.middleware import SessionMiddleware

from accounts.models import Account, CustomerVoucher
from orders.utils import execute_atomic_voucher_deduction


class TestExecuteAtomicVoucherDeductionClearsAllFiveFields(TestCase):
    """
    Gotcha 136 regression: execute_atomic_voucher_deduction must clear
    ALL FIVE lock fields on every row it debits. The authoritative
    field is locked_amount — leaving it set makes
    get_cash_voucher_detailed_balance under-report available funds by
    the deducted amount, permanently (the row is skipped by
    _lock_vouchers_for_session's balance__gt=F('locked_amount') filter
    once balance == locked_amount).

    Also assert last_touched_at is cleared — the admin's lock_state
    gate reads locked_amount > 0, so a stale locked_amount would render
    🟢 ACTIVE / 🟡 ABANDONED on a paid voucher.
    """

    def setUp(self):
        self.user = Account.objects.create_user(
            username="lockclear", email="lockclear@example.com",
            receive_newsletter=False, password="x",
        )
        self.session_key = "test-session-lockclear"

    def _make_locked_voucher(self, balance, locked_amount):
        v = CustomerVoucher.objects.create(
            value=balance + locked_amount,
            balance=balance,
            locked_amount=locked_amount,
            purchaser_email=self.user.email,
            owner=self.user,
            is_claimed=True,
            is_used=False,
        )
        # Simulate the state _lock_vouchers_for_session leaves behind
        v.is_locked = True
        v.locked_at = timezone.now()
        v.locked_by_session = self.session_key
        v.last_touched_at = timezone.now()
        v.save(update_fields=[
            'is_locked', 'locked_at', 'locked_by_session',
            'locked_amount', 'last_touched_at',
        ])
        return v

    def test_deduction_clears_all_five_lock_fields(self):
        v = self._make_locked_voucher(balance=Decimal("100.00"), locked_amount=Decimal("50.00"))

        with self.captureOnCommitCallbacks(execute=True):
            changes = execute_atomic_voucher_deduction(
                self.user, self.session_key, Decimal("50.00"),
            )

        self.assertEqual(len(changes), 1)
        v.refresh_from_db()

        # Balance debited correctly
        self.assertEqual(v.balance, Decimal("50.00"))

        # All five lock fields cleared
        self.assertFalse(v.is_locked, "is_locked must be cleared")
        self.assertIsNone(v.locked_at, "locked_at must be cleared")
        self.assertIsNone(v.locked_by_session, "locked_by_session must be cleared")
        self.assertEqual(v.locked_amount, Decimal("0.00"),
                         "locked_amount must be cleared — gotcha 136")
        self.assertIsNone(v.last_touched_at, "last_touched_at must be cleared")

    def test_available_balance_reflects_post_deduction_state(self):
        """
        The end-to-end symptom: get_cash_voucher_detailed_balance must
        not under-report available funds after a deduction.
        """
        from carts.utils import get_cash_voucher_detailed_balance

        self._make_locked_voucher(balance=Decimal("100.00"), locked_amount=Decimal("50.00"))

        with self.captureOnCommitCallbacks(execute=True):
            execute_atomic_voucher_deduction(
                self.user, self.session_key, Decimal("50.00"),
            )

        rf = RequestFactory()
        request = rf.get("/")
        request.user = self.user
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()

        result = get_cash_voucher_detailed_balance(request)
        # total_wallet_funds = 50.00 (post-debit), locked_amount = 0.00
        # => true_available_balance == 50.00
        self.assertEqual(
            result["true_available_balance"], Decimal("50.00"),
            "available balance must not be understated by the deducted amount",
        )

    def test_deduction_spanning_two_rows_clears_both(self):
        """Multi-row drain: each touched row gets all five fields cleared."""
        v1 = self._make_locked_voucher(balance=Decimal("30.00"), locked_amount=Decimal("30.00"))
        v2 = self._make_locked_voucher(balance=Decimal("70.00"), locked_amount=Decimal("40.00"))

        with self.captureOnCommitCallbacks(execute=True):
            changes = execute_atomic_voucher_deduction(
                self.user, self.session_key, Decimal("60.00"),
            )

        v1.refresh_from_db()
        v2.refresh_from_db()
        self.assertEqual(v1.balance, Decimal("0.00"))
        self.assertEqual(v1.locked_amount, Decimal("0.00"))
        self.assertIsNone(v1.last_touched_at)
        self.assertEqual(v2.balance, Decimal("40.00"))
        self.assertEqual(v2.locked_amount, Decimal("0.00"))
        self.assertIsNone(v2.last_touched_at)