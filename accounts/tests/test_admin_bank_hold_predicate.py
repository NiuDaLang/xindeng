# accounts/tests/test_admin_bank_hold_predicate.py

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, RequestFactory
from django.utils import timezone

from accounts.models import Account, CustomerVoucher
from accounts.admin import CustomerVoucherAdmin
from carts.models import ProformaInvoice
from carts.utils import _bank_hold_q


class TestAdminBankHoldPredicateMatchesQ(TestCase):
    """
    Gotcha 135 regression: the admin's _owner_bank_hold Subquery and
    bank_hold_summary filter must match carts.utils._bank_hold_q
    exactly — including payment_method="BANK_TRANSFER". Without it, an
    un-settled PayPal invoice (transient between capture and the
    order_settled flip) would be counted in the admin but not the
    dashboard.

    We build a fixture with one bank-transfer hold and one un-settled
    PayPal invoice, then assert the Q and the admin Subquery return the
    same set (only the bank-transfer one).
    """

    def setUp(self):
        self.user = Account.objects.create_user(
            username="bankholdpred", email="bankholdpred@example.com",
            receive_newsletter=False, password="x", is_active=True,
        )
        self.voucher = CustomerVoucher.objects.create(
            value=Decimal("100.00"), balance=Decimal("50.00"),
            locked_amount=Decimal("0.00"),
            purchaser_email=self.user.email, owner=self.user,
            is_claimed=True,
        )
        now = timezone.now()
        # Bank-transfer hold — SHOULD be counted
        self.bank_hold = ProformaInvoice.objects.create(
            user=self.user,
            proforma_order_number="HK-BANKHOLD1",
            email=self.user.email,
            is_ordered=True,
            order_settled=False,
            payment_method="BANK_TRANSFER",
            inventory_hold_expiry=now + timedelta(hours=72),
            voucher_applied=Decimal("25.00"),
        )
        # Un-settled PayPal invoice — should NOT be counted
        self.paypal_unsettled = ProformaInvoice.objects.create(
            user=self.user,
            proforma_order_number="HK-PAYPALUNSETTLED1",
            email=self.user.email,
            is_ordered=True,
            order_settled=False,
            payment_method="PAYPAL",
            inventory_hold_expiry=now + timedelta(hours=72),
            voucher_applied=Decimal("25.00"),
        )
        # A settled bank hold — should NOT be counted
        self.settled_bank = ProformaInvoice.objects.create(
            user=self.user,
            proforma_order_number="HK-SETTLEDBANK1",
            email=self.user.email,
            is_ordered=True,
            order_settled=True,
            payment_method="BANK_TRANSFER",
            inventory_hold_expiry=now + timedelta(hours=72),
            voucher_applied=Decimal("25.00"),
        )

    def test_q_and_admin_subquery_return_same_set(self):
        # Q path
        q_set = set(
            ProformaInvoice.objects.filter(_bank_hold_q(self.user))
            .values_list("proforma_order_number", flat=True)
        )
        # Admin Subquery path (evaluate the annotation on the voucher)
        admin = CustomerVoucherAdmin(CustomerVoucher, None)
        qs = admin.get_queryset(RequestFactory().get("/"))
        voucher_row = qs.get(pk=self.voucher.pk)
        # _owner_bank_hold should equal the bank_hold's voucher_applied
        self.assertEqual(q_set, {"HK-BANKHOLD1"})
        self.assertEqual(voucher_row._owner_bank_hold, Decimal("25.00"),
                         "admin Subquery must count only BANK_TRANSFER holds")

    def test_admin_bank_hold_summary_excludes_paypal_and_settled(self):
        admin = CustomerVoucherAdmin(CustomerVoucher, None)
        html = admin.bank_hold_summary(self.voucher)
        html_str = str(html)
        self.assertIn("HK-BANKHOLD1", html_str)
        self.assertNotIn("HK-PAYPALUNSETTLED1", html_str)
        self.assertNotIn("HK-SETTLEDBANK1", html_str)